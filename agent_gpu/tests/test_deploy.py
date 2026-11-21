"""배포 스크립트(GPU): python-env.sh 의 Python 준비·임시 사본에서의 pip 설치와 옛 sparse checkout 검사.

python-env.sh 는 bash 로 source 하고 PATH 에는 가짜 python·apt-get·pip 만 둔다. 가짜 python 은 버전을 꾸민 채
python-env.sh 가 -c 로 묻는 코드를 실제 Python 으로 돌린다. 배포 스크립트는 root 가 아닐 때 --dry-run 으로만 돌린다.
"""

from __future__ import annotations

import os
import pwd
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
BASH = shutil.which("bash")
SPARSE_IF = 'if [[ ! -d "$SOURCE/agent_gpu" && -f "$SOURCE/.git/info/sparse-checkout" ]]; then'

pytestmark = pytest.mark.skipif(
    BASH is None or sys.platform != "linux", reason="bash 와 GNU coreutils 가 있는 Linux 전용"
)
not_root = pytest.mark.skipif(os.geteuid() == 0, reason="배포 스크립트는 root 가 아닐 때만 돌린다")


def _python(bin_dir: Path, name: str, version: str, *, venv: bool = True) -> None:
    """가짜 python. venv·ensurepip 은 bin_dir/venv-<버전> 이 있을 때만 import 된다 (가짜 apt-get 이 만든다)."""
    major, minor = version.split(".")
    path = bin_dir / name
    path.write_text(
        "#!/bin/sh\n"
        f'[ "$1" = -c ] || {{ echo "가짜 {name}: $*" >&2; exit 99; }}\n'
        f'if [ -e "{bin_dir}/venv-{version}" ]; then m=\'types.ModuleType("m")\'; else m=None; fi\n'
        f'exec "{sys.executable}" -I -S -c "import sys, types; '
        f"sys.version_info = ({major}, {minor}, 0, 'final', 0); "
        "sys.modules['venv'] = sys.modules['ensurepip'] = $m; "
        'exec(sys.argv[1])" "$2"\n',
        encoding="utf-8",
    )
    path.chmod(0o755)
    if venv:
        (bin_dir / f"venv-{version}").touch()


def _apt(bin_dir: Path, available: str = "") -> Path:
    """가짜 apt-get. 받은 인자를 apt.log 에 남기고, 시험 실행(-s)은 available 에 있는 패키지만 된다."""
    log = bin_dir / "apt.log"
    path = bin_dir / "apt-get"
    path.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{log}"\n'
        'case "$1 $2" in\n'
        '  "update -qq") exit 0 ;;\n'
        f'  "install -s") case " {available} " in *" $4 "*) exit 0 ;; esac; exit 100 ;;\n'
        '  "install -y")\n'
        '    for pkg in "$@"; do\n'
        f'      case "$pkg" in python*-venv) v="${{pkg#python}}"; : > "{bin_dir}/venv-${{v%-venv}}" ;; esac\n'
        "    done\n"
        "    exit 0 ;;\n"
        "esac\n"
        "exit 99\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return log


def _ensure_python(bin_dir: Path, *, python: str = "python3", dry: bool = False):
    """install-agent.sh 처럼 set -euo pipefail 로 python-env.sh 를 source 하고 ensure_python 을 부른다."""
    script = (
        "set -euo pipefail\n"
        'die() { echo "중단: $*" >&2; exit 1; }\n'
        f"PYTHON={python}\n" + ("DRY=1\n" if dry else "") + f'source "{DEPLOY / "python-env.sh"}"\n'
        'ensure_python "[1/5] Python"\n'
        'echo "PYTHON=$PYTHON"\n'
    )
    return subprocess.run(
        [BASH, "-c", script],
        env={"PATH": str(bin_dir)},
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )


def test_new_enough_python3_is_used_as_is(tmp_path):
    _python(tmp_path, "python3", "3.10")
    log = _apt(tmp_path)
    p = _ensure_python(tmp_path)
    assert p.returncode == 0, p.stderr
    assert p.stdout.splitlines() == [
        "[1/5] Python",
        "      python3 3.10, venv 모듈 있음",
        "PYTHON=python3",
    ]
    assert not log.exists(), "설치할 것이 없으면 apt-get 을 부르지 않는다"


def test_too_old_python3_is_replaced_by_python312(tmp_path):
    _python(tmp_path, "python3", "3.8")
    _python(tmp_path, "python3.12", "3.12", venv=False)
    log = _apt(tmp_path, available="python3.12 python3.11")
    p = _ensure_python(tmp_path)
    assert p.returncode == 0, p.stderr
    assert p.stdout.splitlines() == [
        "[1/5] Python",
        "      python3 은 3.8 라 3.10 이상이 아니다",
        "      apt-get update",
        "      apt-get install python3.12 python3.12-venv",
        "      python3.12 3.12, venv 모듈 있음",
        "PYTHON=python3.12",
    ]
    assert log.read_text().splitlines() == [
        "update -qq",
        "install -s -qq python3.12",
        "install -y -qq -o DPkg::Lock::Timeout=120 python3.12 python3.12-venv",
    ]


def test_missing_venv_module_installs_the_versioned_venv_package(tmp_path):
    _python(tmp_path, "python3", "3.11", venv=False)
    log = _apt(tmp_path)
    p = _ensure_python(tmp_path)
    assert p.returncode == 0, p.stderr
    assert p.stdout.splitlines() == [
        "[1/5] Python",
        "      python3 에 venv 모듈(ensurepip)이 없다",
        "      apt-get update",
        "      apt-get install python3.11-venv",
        "      python3 3.11, venv 모듈 있음",
        "PYTHON=python3",
    ]
    assert log.read_text().splitlines() == [
        "update -qq",
        "install -y -qq -o DPkg::Lock::Timeout=120 python3.11-venv",
    ]


def test_no_python_310_in_apt_stops_with_the_deadsnakes_hint(tmp_path):
    _python(tmp_path, "python3", "3.8")
    _apt(tmp_path)
    p = _ensure_python(tmp_path)
    assert p.returncode == 1
    assert p.stderr.startswith(
        "중단: apt 저장소에 Python 3.10 이상이 없다 (Ubuntu 20.04 등). deadsnakes PPA"
    )


def test_dry_run_prints_apt_get_instead_of_installing(tmp_path):
    _python(tmp_path, "python3", "3.11", venv=False)
    log = _apt(tmp_path)
    p = _ensure_python(tmp_path, dry=True)
    assert p.returncode == 0, p.stderr
    assert p.stdout.splitlines() == [
        "[1/5] Python",
        "      python3 에 venv 모듈(ensurepip)이 없다",
        "      (dry-run) apt-get update",
        "      (dry-run) apt-get install python3.11-venv",
        "PYTHON=python3",
    ], "설치하지 않았으니 'venv 모듈 있음' 이라고 하지 않는다"
    assert not log.exists()


def test_dry_run_still_picks_the_python_that_apt_would_install(tmp_path):
    _python(tmp_path, "python3", "3.8")
    log = _apt(tmp_path, available="python3.11")
    p = _ensure_python(tmp_path, dry=True)
    assert p.returncode == 0, p.stderr
    assert p.stdout.splitlines()[-2:] == [
        "      (dry-run) apt-get install python3.11 python3.11-venv",
        "PYTHON=python3.11",
    ]
    assert log.read_text().splitlines() == [
        "install -s -qq python3.12",
        "install -s -qq python3.11",
    ], "시험 실행(-s)만 한다"


def test_dry_run_with_python3_missing(tmp_path):
    log = _apt(tmp_path)
    p = _ensure_python(tmp_path, dry=True)
    assert p.returncode == 0, p.stderr
    assert p.stdout.splitlines()[-2:] == [
        "      (dry-run) apt-get install python3",
        "PYTHON=python3",
    ]
    assert not log.exists()


# ---------------------------------------------------------------------- pip 설치


def _pip(bin_dir: Path, status: int = 0) -> Path:
    """가짜 pip. 인자와 받은 패키지 디렉터리의 항목을 pip.log 에 남기고, 진짜 pip 처럼 그 안에서 빌드한다."""
    log = bin_dir / "pip.log"
    path = bin_dir / "pip"
    path.write_text(
        "#!/bin/sh\n"
        f'log="{log}"\n'
        'echo "$*" >> "$log"\n'
        'for arg in "$@"; do\n'
        '  case "$arg" in /*) echo "$arg:" $(ls -A "$arg") >> "$log"; mkdir "$arg/build" ;; esac\n'
        "done\n"
        f"exit {status}\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return log


def _checkout(root: Path) -> Path:
    """전에 root 로 설치한 레포: pip 이 남긴 build/(지운 모듈이 남아 있다)와 *.egg-info 가 있다."""
    src = root / "repo"
    for pkg, module in (("common", "runboard_common"), ("agent_gpu", "runboard_agent")):
        (src / pkg / module).mkdir(parents=True)
        (src / pkg / "pyproject.toml").touch()
        (src / pkg / module / "__init__.py").touch()
        (src / pkg / "build" / "lib" / module).mkdir(parents=True)
        (src / pkg / "build" / "lib" / module / "removed.py").touch()
        (src / pkg / f"{module}.egg-info").mkdir()
    return src


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _pip_install(tmp_path: Path, src: Path, *, dry: bool = False, or_else: str = ""):
    """install-agent.sh 처럼 set -euo pipefail 로 python-env.sh 를 source 하고 pip_install 을 부른다.

    or_else 를 주면 pip_install … || <or_else> 로 부른다. 그러면 함수 안에서는 set -e 가 꺼진다.
    """
    bin_dir, tmp = tmp_path / "bin", tmp_path / "tmp"
    script = (
        "set -euo pipefail\n"
        'die() { echo "중단: $*" >&2; exit 1; }\n'
        + ("DRY=1\n" if dry else "")
        + f'source "{DEPLOY / "python-env.sh"}"\n'
        f'pip_install "{bin_dir}/pip" "{src}/common" "{src}/agent_gpu"'
        + (f" || {or_else}" if or_else else "")
        + "\necho 끝\n"
    )
    return subprocess.run(
        [BASH, "-c", script],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "TMPDIR": str(tmp)},
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )


def test_pip_install_builds_in_a_clean_temporary_copy(tmp_path):
    """레포 안에서 빌드하면 root 소유 build/ 가 남고, 다음 설치가 build/lib 의 지운 모듈까지 다시 묶는다."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "tmp").mkdir()
    log = _pip(tmp_path / "bin")
    src = _checkout(tmp_path)
    before = _tree(src)
    p = _pip_install(tmp_path, src)
    assert p.returncode == 0, p.stderr
    assert p.stdout == "끝\n", "install-agent.sh 의 출력은 그대로다"
    args, *listings = log.read_text(encoding="utf-8").splitlines()
    install, common, agent = args.rsplit(" ", 2)
    assert install == "install --quiet --upgrade"
    copy = Path(common).parent
    assert (Path(common), Path(agent)) == (copy / "common", copy / "agent_gpu")
    assert copy.parent == tmp_path / "tmp", "mktemp 로 만든 사본"
    assert listings == [
        f"{common}: pyproject.toml runboard_common",
        f"{agent}: pyproject.toml runboard_agent",
    ], "사본에는 지난 빌드(build/·*.egg-info)가 없다"
    assert _tree(src) == before, "레포에는 아무것도 생기지 않는다"
    assert list((tmp_path / "tmp").iterdir()) == [], "사본은 지운다"


def test_pip_install_removes_the_copy_when_pip_fails(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "tmp").mkdir()
    _pip(tmp_path / "bin", status=1)
    p = _pip_install(tmp_path, _checkout(tmp_path))
    assert p.returncode == 1 and "끝" not in p.stdout, "set -e 로 멈춘다"
    assert list((tmp_path / "tmp").iterdir()) == []


@pytest.mark.parametrize("step", ["mktemp", "cp"])
def test_pip_install_stops_at_a_failed_step_even_without_set_e(tmp_path, step):
    """pip_install … || die … 로 부르면 함수 안에서 set -e 가 꺼진다. 그래도 실패한 단계에서 멈춘다.

    mktemp 가 실패한 채 계속하면 사본 경로가 비어 / 에 복사하고 /*/build 를 지운 뒤 /common 을 설치한다.
    """
    bin_dir, tmp = tmp_path / "bin", tmp_path / "tmp"
    bin_dir.mkdir()
    tmp.mkdir()
    log = bin_dir / "guard.log"
    # step 은 실패하고, 뒤 단계의 명령은 불리면 guard.log 에 남기기만 한다. 실제로는 / 를 건드리지 않는다
    later = {"mktemp": ["cp", "rm", "pip"], "cp": ["pip"]}[step]
    for name in [step, *later]:
        status = 1 if name == step else 97
        path = bin_dir / name
        path.write_text(
            f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit {status}\n', encoding="utf-8"
        )
        path.chmod(0o755)
    p = _pip_install(tmp_path, _checkout(tmp_path), or_else="echo failed")
    assert (p.returncode, p.stdout) == (0, "failed\n끝\n"), p.stderr
    called = [line.split()[0] for line in log.read_text(encoding="utf-8").splitlines()]
    assert called == [step], "실패한 단계 뒤의 명령(pip 도)은 부르지 않는다"
    assert list(tmp.iterdir()) == [], "사본은 지운다"


def test_pip_install_dry_run_prints_the_command(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "tmp").mkdir()
    log = _pip(tmp_path / "bin")
    src = _checkout(tmp_path)
    p = _pip_install(tmp_path, src, dry=True)
    assert p.returncode == 0, p.stderr
    assert p.stdout.splitlines() == [
        f"      (dry-run) {tmp_path}/bin/pip install --quiet --upgrade "
        f"{src}/common {src}/agent_gpu (임시 사본에서)",
        "끝",
    ]
    assert not log.exists() and list((tmp_path / "tmp").iterdir()) == []


def test_install_agent_installs_from_a_temporary_copy():
    lines = (DEPLOY / "install-agent.sh").read_text(encoding="utf-8").splitlines()
    assert 'pip_install "$PREFIX/venv/bin/pip" "$SOURCE/common" "$SOURCE/agent_gpu"' in lines
    assert not [line for line in lines if '--upgrade "$SOURCE/' in line], (
        "레포에서 바로 빌드하지 않는다"
    )


# ---------------------------------------------------------------------- 옛 sparse checkout


def _old_sparse_checkout(root: Path) -> Path:
    """agent 가 agent_gpu 로 바뀌기 전 목록(agent common deploy)으로 받은 레포를 git pull 한 모습."""
    src = root / "repo"
    (src / ".git" / "info").mkdir(parents=True)
    (src / ".git" / "info" / "sparse-checkout").write_text(
        "/*\n!/*/\n/agent/\n/common/\n/deploy/\n"
    )
    (src / "agent" / "build").mkdir(parents=True)  # 예전 pip 설치가 남긴 빌드 파일
    (src / "common").mkdir()
    (src / "deploy").mkdir()
    for name in ("start-agent.sh", "install-agent.sh", "python-env.sh"):
        shutil.copy(DEPLOY / name, src / "deploy" / name)
    return src


def _fix_message(src: Path) -> str:
    owner = pwd.getpwuid(src.stat().st_uid).pw_name
    return (
        "중단: sparse checkout 에 agent_gpu 가 없다 (agent 가 agent_gpu 로 바뀌었다). "
        "레포 주인 계정으로 고친 뒤 다시 실행한다: "
        f"sudo -u {owner} git -C {src} sparse-checkout set agent_gpu common deploy"
    )


def _guards(bin_dir: Path) -> Path:
    """시스템을 바꾸거나 Docker·systemd 에 닿는 명령의 가짜. 불리면 guard.log 에 남기고 실패한다."""
    log = bin_dir / "guard.log"
    for name in ("apt-get", "systemctl", "docker", "sudo", "useradd", "usermod", "install", "pip"):
        path = bin_dir / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit 97\n', encoding="utf-8")
        path.chmod(0o755)
    return log


@not_root
def test_start_agent_stops_before_step_1_on_an_old_sparse_checkout(tmp_path):
    src = _old_sparse_checkout(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = _guards(bin_dir)
    p = subprocess.run(
        [BASH, str(src / "deploy" / "start-agent.sh"), "--dry-run", "--token", "t"],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    assert p.returncode == 1
    assert p.stderr.splitlines() == [_fix_message(src)], (
        "ERR trap 의 되돌리기 안내 없이 고칠 명령만"
    )
    assert "[1/4]" not in p.stdout
    assert not log.exists(), "Docker·systemd 를 건드리기 전에 멈춘다"


def test_install_agent_checks_the_sparse_checkout_first(tmp_path):
    """install-agent.sh 는 --dry-run 이 없어 통째로 돌리지 않는다. 검사 블록만 떼어 돌리고 자리를 본다."""
    lines = (DEPLOY / "install-agent.sh").read_text(encoding="utf-8").splitlines()
    at = lines.index(SPARSE_IF)
    die = next(i for i, line in enumerate(lines) if line.startswith("die() "))
    assert die < at
    assert at < next(i for i, line in enumerate(lines) if "레포 경로가 아닙니다" in line)
    assert at < lines.index('source "$HERE/python-env.sh"'), "설치를 시작하기 전에"
    block = "\n".join(lines[at : lines.index("fi", at) + 1])
    src = _old_sparse_checkout(tmp_path)

    def check():
        script = f'set -euo pipefail\nSOURCE="{src}"\n{lines[die]}\n{block}\necho 통과\n'
        return subprocess.run(
            [BASH, "-c", script],
            env={"PATH": "/usr/bin:/bin"},
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )

    p = check()
    assert p.returncode == 1 and p.stderr.splitlines() == [_fix_message(src)]
    (src / "agent_gpu").mkdir()
    assert check().stdout == "통과\n", "sparse-checkout set agent_gpu … 로 고친 뒤"
    shutil.rmtree(src / "agent_gpu")
    (src / ".git" / "info" / "sparse-checkout").unlink()
    assert check().stdout == "통과\n", "sparse 가 아니면 다음 검사(레포 경로)가 맡는다"


def test_agent_toml_template_is_what_the_agent_reads(tmp_path):
    """처음 설치 때 쓰는 agent.toml 틀을 그대로 펼쳐 에이전트의 load_config 로 읽는다."""
    from runboard_agent.config import load_config

    lines = (DEPLOY / "install-agent.sh").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.endswith("agent.toml <<EOF")) + 1
    body = "\n".join(lines[start : lines.index("EOF", start)])
    render = f"SERVER=http://10.0.3.54:55400\nTOKEN=tok\nNODE=gpu07\ncat <<EOF\n{body}\nEOF\n"
    out = subprocess.run(
        [BASH, "-c", render],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    ).stdout
    path = tmp_path / "agent.toml"
    path.write_text(out, encoding="utf-8")
    cfg = load_config(path=path, env={})
    assert (cfg.server_url, cfg.token, cfg.node_name) == ("http://10.0.3.54:55400", "tok", "gpu07")
    assert (cfg.active_interval, cfg.idle_interval, cfg.collector) == (1.0, 30.0, "nvml")
    assert (cfg.ports, cfg.ports_interval) == (True, 30.0)
