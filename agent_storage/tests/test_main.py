import json
import os
import signal
import subprocess
import sys
import threading

import pytest

from runboard_storage_agent import __version__
from runboard_storage_agent.config import AgentConfig, FakeOptions
from runboard_storage_agent.main import main, run_loop


def _json(capsys):
    return json.loads(capsys.readouterr().out)


@pytest.fixture(autouse=True)
def _keep_signal_handlers(monkeypatch):
    """main() 이 pytest 의 SIGINT 처리기를 바꾸지 않게 한다."""
    monkeypatch.setattr(signal, "signal", lambda *args: None)


def test_run_loop_once_prints_the_fake_report(capsys):
    cfg = AgentConfig(node_name="nas01", node_id="nas01-id", collector="fake", interval=15.0)
    assert run_loop(cfg, once=True, print_json=True, stop=threading.Event()) == 0
    out = _json(capsys)
    assert out["node"]["node_id"] == "nas01-id" and out["node"]["report_interval_s"] == 15.0
    assert {a["name"] for a in out["arrays"]} == {"md0", "tank"}


def test_cli_run_fake_once_print(capsys, monkeypatch):
    for key in ("RUNBOARD_SERVER", "RUNBOARD_TOKEN", "RUNBOARD_NODE_NAME", "RUNBOARD_NODE_ID"):
        monkeypatch.delenv(key, raising=False)
    code = main(
        [
            "run",
            "--fake",
            "--fake-degraded",
            "--once",
            "--print",
            "--node",
            "nas07",
            "--interval",
            "5",
        ]
    )
    assert code == 0
    out = _json(capsys)
    assert out["node"]["name"] == "nas07" and out["node"]["report_interval_s"] == 5.0
    assert out["arrays"][0]["state"] == "degraded", "--fake-degraded"


def test_cli_exit_codes(capsys, monkeypatch, tmp_path):
    for key in ("RUNBOARD_SERVER", "RUNBOARD_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    assert main(["version"]) == 0 and capsys.readouterr().out.strip() == __version__
    assert main(["run", "--fake", "--once"]) == 2, "--server 도 --print 도 없다"
    assert main(["run", "--fake", "--once", "--server", "http://x"]) == 2, "토큰이 없다"
    assert main(["run", "--fake", "--once", "--print", "--config", str(tmp_path / "no.toml")]) == 2
    assert main(["run", "--fake", "--once", "--print", "--node", "bad name"]) == 2


@pytest.mark.parametrize("value", ["nan", "inf"])
def test_cli_non_finite_interval_is_a_config_error(caplog, monkeypatch, value):
    monkeypatch.delenv("RUNBOARD_INTERVAL", raising=False)
    assert main(["run", "--fake", "--once", "--print", "--interval", value]) == 2
    assert f"설정 오류: interval 은 0 보다 큰 유한한 수여야 한다: {value}" in caplog.text


def test_cli_too_large_interval_is_a_config_error(caplog, monkeypatch):
    """유한해도 threading.TIMEOUT_MAX 를 넘으면 첫 대기(Event.wait)에서 OverflowError 로 죽는다."""
    monkeypatch.delenv("RUNBOARD_INTERVAL", raising=False)
    assert main(["run", "--fake", "--once", "--print", "--interval", "1e10"]) == 2
    assert "설정 오류: interval 이 너무 크다: 10000000000.0" in caplog.text


@pytest.mark.skipif(os.geteuid() == 0, reason="root 는 권한과 상관없이 읽는다")
def test_unreadable_config_is_a_config_error(caplog, tmp_path):
    """설정 파일은 root 만 읽는다(600). 일반 계정으로 돌려 보면 traceback 이 아니라 설정 오류로 끝나야 한다."""
    path = tmp_path / "storage-agent.toml"
    path.write_text('node_name = "nas01"\n', encoding="utf-8")
    path.chmod(0)
    assert main(["run", "--once", "--print", "--config", str(path)]) == 2
    assert "설정 오류: " in caplog.text and str(path) in caplog.text


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("fake = true\n", "fake 는 [fake] 표여야 한다: True"),
        ("smart_interval = [600]\n", "smart_interval 는 숫자여야 한다: [600]"),
    ],
)
def test_wrongly_typed_config_is_a_config_error(caplog, tmp_path, text, message):
    path = tmp_path / "storage-agent.toml"
    path.write_text(text, encoding="utf-8")
    assert main(["run", "--fake", "--once", "--print", "--config", str(path)]) == 2
    assert f"설정 오류: {message}" in caplog.text


def test_once_send_failure_exits_1(monkeypatch):
    cfg = AgentConfig(
        node_name="nas01",
        collector="fake",
        server_url="http://127.0.0.1:9",  # 닫힌 포트
        token="t",
        timeout=0.5,
        fake=FakeOptions(),
    )
    assert run_loop(cfg, once=True, print_json=False, stop=threading.Event()) == 1


def test_package_does_not_import_the_gpu_agent():
    """스토리지 서버에는 runboard_agent 가 없다. 막아 둔 채로 import 하고 CLI 를 돌려 본다."""
    code = (
        "import sys\n"
        "sys.modules['runboard_agent'] = None\n"
        "import runboard_storage_agent.main, runboard_storage_agent.collector.system\n"
        "import runboard_storage_agent.collector.fake\n"
        "from runboard_storage_agent.main import main\n"
        "sys.exit(main(['run', '--fake', '--once', '--print', '--node', 'nas01']))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["node"]["name"] == "nas01"
    loaded = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, runboard_storage_agent.main, runboard_storage_agent.collector.system;"
            "print(sorted(m for m in sys.modules if m.startswith(('runboard_agent', 'pynvml', 'docker'))))",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert loaded.stdout.strip() == "[]"
