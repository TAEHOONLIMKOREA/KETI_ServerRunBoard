import json
import os
import threading

import pytest

from runboard_agent.config import AgentConfig, FakeOptions
from runboard_agent.main import main, run_loop


def _cfg(gpu_count: int) -> AgentConfig:
    return AgentConfig(collector="fake", fake=FakeOptions(gpu_count=gpu_count))


def test_run_loop_once_declares_active_interval(capsys):
    assert run_loop(_cfg(8), once=True, print_json=True, stop=threading.Event()) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["node"]["report_interval_s"] == 1.0, "fake 노드는 프로세스가 있어 동작 중"


def test_run_loop_once_idle_node_declares_idle_interval(capsys):
    assert run_loop(_cfg(0), once=True, print_json=True, stop=threading.Event()) == 0
    assert json.loads(capsys.readouterr().out)["node"]["report_interval_s"] == 30.0


def test_run_loop_sends_configured_node_id(capsys):
    cfg = AgentConfig(collector="fake", node_id="node-uuid-1", fake=FakeOptions(gpu_count=1))
    assert run_loop(cfg, once=True, print_json=True, stop=threading.Event()) == 0
    assert json.loads(capsys.readouterr().out)["node"]["node_id"] == "node-uuid-1"


@pytest.fixture
def no_env(monkeypatch):
    for key in ("SERVER", "TOKEN", "INTERVAL", "ACTIVE_INTERVAL", "IDLE_INTERVAL", "IDLE_GRACE"):
        monkeypatch.delenv(f"RUNBOARD_{key}", raising=False)


@pytest.mark.parametrize(
    "args",
    [("--active-interval", "nan"), ("--idle-interval", "inf"), ("--idle-grace", "nan")],
)
def test_cli_non_finite_interval_is_a_config_error(caplog, no_env, args):
    assert main(["run", "--fake", "--once", "--print", *args]) == 2
    assert "설정 오류: " in caplog.text and "유한한 수여야 한다" in caplog.text


def test_cli_too_large_interval_is_a_config_error(caplog, no_env):
    """유한해도 threading.TIMEOUT_MAX 를 넘으면 첫 대기(Event.wait)에서 OverflowError 로 죽는다."""
    args = ["--active-interval", "1e10", "--idle-interval", "1e10"]
    assert main(["run", "--fake", "--once", "--print", *args]) == 2
    assert "설정 오류: active_interval 이 너무 크다: 10000000000.0" in caplog.text


@pytest.mark.skipif(os.geteuid() == 0, reason="root 는 권한과 상관없이 읽는다")
def test_unreadable_config_is_a_config_error(caplog, no_env, tmp_path):
    path = tmp_path / "agent.toml"
    path.write_text("active_interval = 1\n", encoding="utf-8")
    path.chmod(0)
    assert main(["run", "--fake", "--once", "--print", "--config", str(path)]) == 2
    assert "설정 오류: " in caplog.text and str(path) in caplog.text


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("fake = true\n", "fake 는 [fake] 표여야 한다: True"),
        ("idle_interval = [30]\n", "idle_interval 는 숫자여야 한다: [30]"),
    ],
)
def test_wrongly_typed_config_is_a_config_error(caplog, no_env, tmp_path, text, message):
    path = tmp_path / "agent.toml"
    path.write_text(text, encoding="utf-8")
    assert main(["run", "--fake", "--once", "--print", "--config", str(path)]) == 2
    assert f"설정 오류: {message}" in caplog.text
