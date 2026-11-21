"""배포 스크립트(스토리지): start-storage-agent.sh 의 --dry-run 계획, 옛 sparse checkout 검사, 설정 파일 틀.

스크립트는 root 가 아닐 때 --dry-run 으로만 돌린다. PATH 앞에는 시스템을 바꾸는 명령의 가짜를 두어 불리면 남긴다.
"""

from __future__ import annotations

import os
import pwd
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from runboard_storage_agent.config import load_config

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "deploy" / "start-storage-agent.sh"
UNIT = REPO / "agent_storage" / "systemd" / "runboard-storage-agent.service"
CONFIG = Path("/etc/runboard/storage-agent.toml")
BASH = shutil.which("bash")
# 스크립트가 실제로 실행되면 바뀔 곳. --dry-run 전후로 그대로여야 한다 (디렉터리는 항목이 생기면 mtime 이 바뀐다)
WATCHED = (
    Path("/etc/runboard"),
    CONFIG,
    Path("/etc/systemd/system"),
    Path("/etc/systemd/system/runboard-storage-agent.service"),
    Path("/opt"),
    Path("/opt/runboard-storage"),
)
GUARDED = (
    "apt-get",
    "systemctl",
    "docker",
    "sudo",
    "install",
    "mkdir",
    "rm",
    "sed",
    "chmod",
    "chown",
    "cp",
    "mv",
    "ln",
    "tee",
    "mktemp",
    "pip",
    "pip3",
    "python3",
)
TOKEN = "tok-SECRET-1234"

pytestmark = [
    pytest.mark.skipif(
        BASH is None or sys.platform != "linux", reason="bash 와 GNU coreutils 가 있는 Linux 전용"
    ),
    pytest.mark.skipif(os.geteuid() == 0, reason="배포 스크립트는 root 가 아닐 때만 돌린다"),
]
fresh_node = pytest.mark.skipif(CONFIG.exists(), reason=f"이미 {CONFIG} 가 있는 호스트")


def _bin(tmp_path: Path) -> Path:
    """가짜 명령 디렉터리: GUARDED 는 불리면 guard.log 에 남기고 실패한다. python3.12 는 venv 모듈까지 있는 가짜."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in GUARDED:
        path = bin_dir / name
        path.write_text(
            f'#!/bin/sh\necho "{name} $*" >> "{tmp_path}/guard.log"\nexit 97\n', encoding="utf-8"
        )
        path.chmod(0o755)
    py = bin_dir / "python3.12"
    py.write_text(
        "#!/bin/sh\n"
        '[ "$1" = -c ] || exit 99\n'
        f'exec "{sys.executable}" -I -S -c "import sys, types; '
        "sys.version_info = (3, 12, 0, 'final', 0); "
        "sys.modules['venv'] = sys.modules['ensurepip'] = types.ModuleType('m'); "
        'exec(sys.argv[1])" "$2"\n',
        encoding="utf-8",
    )
    py.chmod(0o755)
    return bin_dir


def _smartctl(bin_dir: Path, version: str) -> None:
    path = bin_dir / "smartctl"
    path.write_text(
        "#!/bin/sh\n"
        '[ "$1" = --version ] || exit 99\n'
        f'echo "smartctl {version} 2020-12-30 r5155 [x86_64-linux-5.15.0] (local build)"\n'
        'echo "Copyright (C) 2002-20, Bruce Allen, Christian Franke, www.smartmontools.org"\n',
        encoding="utf-8",
    )
    path.chmod(0o755)


def _has_locale(name: str) -> bool:
    try:
        out = subprocess.run(["locale", "-a"], capture_output=True, encoding="utf-8", timeout=10)
    except OSError:
        return False
    return name in out.stdout.split()


def _run(script: Path, bin_dir: Path, *args: str, env: dict[str, str] | None = None):
    return subprocess.run(
        [BASH, str(script), *args],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", **(env or {})},
        cwd=bin_dir,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )


def _dry_run(tmp_path: Path, bin_dir: Path, *args: str):
    return _run(
        SCRIPT,
        bin_dir,
        "--dry-run",
        "--token",
        TOKEN,
        "--node",
        "nas07",
        "--prefix",
        str(tmp_path / "opt" / "runboard-storage"),
        "--python",
        str(bin_dir / "python3.12"),
        *args,
    )


def _state(paths) -> dict[Path, int | None]:
    return {p: p.stat().st_mtime_ns if p.exists() else None for p in paths}


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _section(stdout: str, step: str) -> list[str]:
    """[n/5] 줄부터 다음 [m/5] 줄 앞까지."""
    lines = stdout.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"[{step}/5]"))
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    return lines[start:end]


def test_dry_run_as_non_root_prints_the_plan_and_changes_nothing(tmp_path):
    bin_dir = _bin(tmp_path)
    prefix = tmp_path / "opt" / "runboard-storage"
    py = bin_dir / "python3.12"
    before, tree = _state(WATCHED), _tree(tmp_path)
    p = _dry_run(tmp_path, bin_dir)
    assert p.returncode == 0, p.stderr
    assert p.stderr == ""
    if shutil.which("smartctl", path="/usr/bin:/bin"):
        smart = _section(p.stdout, "2")[1:]  # 이 호스트의 smartctl 버전
    else:
        smart = [
            "      smartctl 이 없다",
            "      (dry-run) apt-get update",
            "      (dry-run) apt-get install --no-install-recommends smartmontools",
        ]
    if CONFIG.exists():
        config = "      기존 설정을 유지합니다 (바꾸려면 파일을 수정하고 systemctl restart runboard-storage-agent)"
    else:
        config = (
            "      (dry-run) 새로 쓴다 (root 만 읽는 600): server_url = http://keties.iptime.org:55400, "
            "node_name = nas07, smart = true, 새 node_id"
        )
    unit = "/etc/systemd/system/runboard-storage-agent.service"
    assert p.stdout.splitlines() == [
        "[1/5] Python",
        f"      {py} 3.12, venv 모듈 있음",
        "[2/5] smartmontools",
        *smart,
        f"[3/5] 설치: {prefix}/venv",
        f"      (dry-run) {py} -m venv {prefix}/venv",
        f"      (dry-run) {prefix}/venv/bin/pip install --quiet --upgrade pip",
        f"      (dry-run) {prefix}/venv/bin/pip install --quiet --upgrade {REPO}/common {REPO}/agent_storage (임시 사본에서)",
        f"[4/5] 설정: {CONFIG}",
        config,
        "[5/5] systemd",
        f"      (dry-run) install -m 644 {UNIT} {unit}",
        f"      (dry-run) sed -i s#/opt/runboard-storage/venv#{prefix}/venv#g {unit}",
        "      (dry-run) systemctl daemon-reload",
        "      (dry-run) systemctl enable runboard-storage-agent",
        "      (dry-run) systemctl restart runboard-storage-agent",
        "",
        "완료. 로그: journalctl -u runboard-storage-agent -f",
    ]
    assert TOKEN not in p.stdout
    assert not (tmp_path / "guard.log").exists(), "시스템을 바꾸는 명령은 부르지 않는다"
    assert not prefix.exists() and _tree(tmp_path) == tree
    assert _state(WATCHED) == before


def test_unit_matches_what_the_script_rewrites():
    """sed 가 바꾸는 venv 경로와 설정 파일 경로가 유닛과 맞아야 한다."""
    text = UNIT.read_text(encoding="utf-8")
    assert (
        f"ExecStart=/opt/runboard-storage/venv/bin/runboard-storage-agent run --config {CONFIG}"
        in text.splitlines()
    )
    assert 'PREFIX="/opt/runboard-storage"' in SCRIPT.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("smartctl", "args", "expected"),
    [
        (None, ("--no-smart",), ["      건너뜀 (--no-smart)"]),
        ("7.2", (), ["      smartctl 7.2"]),
        (
            "6.6",
            (),
            [
                "      smartctl 6.6",
                "      경고: smartctl 6.6 은 7.0 보다 낮아 SMART 를 읽지 못한다",
            ],
        ),
    ],
)
def test_dry_run_smartmontools_step(tmp_path, smartctl, args, expected):
    bin_dir = _bin(tmp_path)
    if smartctl:
        _smartctl(bin_dir, smartctl)
    p = _dry_run(tmp_path, bin_dir, *args)
    assert p.returncode == 0, p.stderr
    assert _section(p.stdout, "2") == ["[2/5] smartmontools", *expected]
    if not CONFIG.exists():
        smart = "false" if args else "true"
        assert f"smart = {smart}, 새 node_id" in _section(p.stdout, "4")[1]
    assert not (tmp_path / "guard.log").exists()


@fresh_node
@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("--token", ""), "중단: 처음 설치에는 --token 이 필요하다"),
        (
            ("--token", "t", "--node", "nas 07"),
            "중단: --node 는 영문·숫자·._- 로 64자까지다: nas 07",
        ),
        (("--token", "t", "--node", "nÄs"), "중단: --node 는 영문·숫자·._- 로 64자까지다: nÄs"),
        (
            ("--token", 't"x'),
            "중단: --token·--server 에 따옴표·역슬래시·제어 문자는 쓸 수 없다",
        ),
        (
            ("--token", "t", "--server", "http://x\\y"),
            "중단: --token·--server 에 따옴표·역슬래시·제어 문자는 쓸 수 없다",
        ),
    ],
)
def test_dry_run_rejects_values_the_config_cannot_hold(tmp_path, args, message):
    bin_dir = _bin(tmp_path)
    p = _run(SCRIPT, bin_dir, "--dry-run", *args)
    assert p.returncode == 1
    assert p.stderr.splitlines() == [message]
    assert "[1/5]" not in p.stdout


@fresh_node
@pytest.mark.skipif(not _has_locale("en_US.utf8"), reason="en_US.UTF-8 로캘이 없다")
def test_node_name_check_is_ascii_in_any_locale(tmp_path):
    """en_US.UTF-8 에서 bash 정규식의 A-Z 는 Ä 도 받는다. 에이전트는 거절하므로 스크립트도 거절해야 한다."""
    bin_dir = _bin(tmp_path)
    args = ("--dry-run", "--token", "t", "--node", "nÄs")
    p = _run(SCRIPT, bin_dir, *args, env={"LC_ALL": "en_US.UTF-8"})
    assert p.returncode == 1
    assert p.stderr.splitlines() == ["중단: --node 는 영문·숫자·._- 로 64자까지다: nÄs"]


def test_dry_run_rejects_a_relative_prefix(tmp_path):
    bin_dir = _bin(tmp_path)
    p = _run(SCRIPT, bin_dir, "--dry-run", "--token", "t", "--prefix", "opt/rb")
    assert p.returncode == 1
    assert p.stderr.splitlines() == ["중단: --prefix 는 절대 경로로 준다: opt/rb"]


@pytest.mark.parametrize(
    ("extra", "dirs"),
    [
        ((), "agent_storage common deploy"),
        (("agent_gpu",), "agent_gpu agent_storage common deploy"),
        (("agent",), "agent_gpu agent_storage common deploy"),  # agent_gpu 의 옛 이름
    ],
)
def test_sparse_checkout_without_agent_storage_stops_with_the_fix(tmp_path, extra, dirs):
    """GPU 노드 안내(sparse checkout)대로 받은 레포. git pull 을 해도 agent_storage 는 받지 않는다."""
    src = tmp_path / "repo"
    (src / ".git" / "info").mkdir(parents=True)
    (src / ".git" / "info" / "sparse-checkout").write_text(
        "/*\n!/*/\n/agent_gpu/\n/common/\n/deploy/\n"
    )
    for name in ("common", "deploy", *extra):
        (src / name).mkdir()
    for name in ("start-storage-agent.sh", "python-env.sh"):
        shutil.copy(REPO / "deploy" / name, src / "deploy" / name)
    bin_dir = _bin(tmp_path)
    p = _run(src / "deploy" / "start-storage-agent.sh", bin_dir, "--dry-run", "--token", "t")
    owner = pwd.getpwuid(src.stat().st_uid).pw_name
    assert p.returncode == 1
    assert p.stderr.splitlines() == [
        "중단: sparse checkout 에 agent_storage 가 없다. 레포 주인 계정으로 고친 뒤 다시 실행한다: "
        f"sudo -u {owner} git -C {src} sparse-checkout set {dirs}"
    ]
    assert p.stdout == ""
    assert not (tmp_path / "guard.log").exists()


@pytest.mark.parametrize("smart", ["true", "false"])
def test_config_template_is_what_the_agent_reads(tmp_path, smart):
    """처음 설치 때 쓰는 storage-agent.toml 틀을 그대로 펼쳐 에이전트의 load_config 로 읽는다."""
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.endswith("<<EOF")) + 1
    body = "\n".join(lines[start : lines.index("EOF", start)])
    render = (
        "SERVER=http://10.0.3.54:55400\n"
        f"TOKEN={TOKEN}\n"
        "NODE=nas07\n"
        f"SMART_VALUE={smart}\n"
        f"cat <<EOF\n{body}\nEOF\n"
    )
    out = subprocess.run(
        [BASH, "-c", render],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    ).stdout
    path = tmp_path / "storage-agent.toml"
    path.write_text(out, encoding="utf-8")
    cfg = load_config(path=path, env={})
    assert (cfg.server_url, cfg.token, cfg.node_name) == ("http://10.0.3.54:55400", TOKEN, "nas07")
    assert str(uuid.UUID(cfg.node_id)) == cfg.node_id
    assert cfg.smart is (smart == "true")
    assert (cfg.interval, cfg.timeout, cfg.collector) == (10.0, 5.0, "system")
    assert (cfg.smart_interval, cfg.dir_usage_interval) == (1800.0, 21600.0)
    assert cfg.dir_usage_paths == () and cfg.exclude_mounts == ()
    assert (cfg.containers, cfg.docker_socket) == (True, "/var/run/docker.sock")
    assert (cfg.containers_interval, cfg.docker_df_interval) == (30.0, 3600.0)
    assert (cfg.ports, cfg.ports_interval) == (True, 30.0)
