import threading
from pathlib import Path

import pytest

from runboard_agent.config import AgentConfig, load_config


def test_defaults_without_file(tmp_path: Path):
    cfg = load_config(None, env={}, overrides=None)
    assert cfg.collector == "nvml"
    assert (cfg.active_interval, cfg.idle_interval, cfg.idle_grace) == (1.0, 30.0, 5.0)
    assert cfg.server_url is None


def test_precedence_file_env_cli(tmp_path: Path):
    toml = tmp_path / "agent.toml"
    toml.write_text(
        'server_url = "http://file"\ntoken = "file-token"\n'
        "active_interval = 2\nidle_interval = 40\n"
        "[fake]\ngpu_count = 2\nchurn = false\n",
        encoding="utf-8",
    )
    env = {"RUNBOARD_SERVER": "http://env", "RUNBOARD_ACTIVE_INTERVAL": "3"}
    cfg = load_config(
        toml,
        env=env,
        overrides={"server_url": "http://cli", "token": None, "fake": {"gpu_count": 4}},
    )
    assert cfg.server_url == "http://cli", "CLI 가 환경변수와 파일을 이긴다"
    assert cfg.token == "file-token", "CLI 의 None 은 지정 안 함"
    assert cfg.active_interval == 3.0, "환경변수가 파일을 이긴다"
    assert cfg.idle_interval == 40.0
    assert cfg.fake.gpu_count == 4
    assert cfg.fake.churn is False, "중첩 설정은 깊게 합쳐진다"


def test_legacy_interval_means_active_interval(tmp_path: Path):
    toml = tmp_path / "agent.toml"
    toml.write_text("interval = 7\n", encoding="utf-8")
    cfg = load_config(toml, env={})
    assert cfg.active_interval == 7.0 and cfg.idle_interval == 30.0
    assert load_config(None, env={"RUNBOARD_INTERVAL": "9"}).active_interval == 9.0
    both = AgentConfig.from_dict({"interval": 7, "active_interval": 2})
    assert both.active_interval == 2.0, "둘 다 있으면 새 이름"


def test_legacy_interval_keeps_its_layer_priority(tmp_path: Path):
    toml = tmp_path / "agent.toml"
    toml.write_text("active_interval = 2\n", encoding="utf-8")
    legacy = {"RUNBOARD_INTERVAL": "9"}
    both = {"RUNBOARD_ACTIVE_INTERVAL": "3", "RUNBOARD_INTERVAL": "9"}

    def active(env, overrides=None):
        return load_config(toml, env=env, overrides=overrides).active_interval

    assert active(legacy) == 9.0, "예전 이름이어도 환경변수가 파일을 이긴다"
    assert active(both) == 3.0, "같은 곳에 둘 다 있으면 새 이름"
    assert active(legacy, {"active_interval": 4}) == 4.0, "CLI 가 환경변수를 이긴다"
    assert active(both, {"interval": 5}) == 5.0, "CLI 의 예전 이름도 CLI 우선순위"
    toml.write_text("interval = 7\nactive_interval = 2\n", encoding="utf-8")
    assert active({}) == 2.0, "파일에 둘 다 있으면 새 이름"


def test_missing_explicit_file_is_error(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nope.toml", env={})


@pytest.mark.parametrize(
    "data",
    [
        {"active_interval": 0},
        {"idle_interval": 0},
        {"active_interval": 5, "idle_interval": 2},
        {"idle_grace": -1},
        {"collector": "magic"},
        {"fake": {"gpu_count": -1}},
        {"active_interval": float("nan")},
        {"idle_interval": float("inf")},
        {"timeout": "inf"},
        {"idle_grace": float("inf")},
        {"idle_grace": float("nan")},
        {"active_interval": [1]},
        {"timeout": True},
        {"idle_interval": 10**400},
        {"fake": True},
        {"fake": {"gpu_count": [8]}},
        {"fake": {"gpu_count": float("inf")}},
    ],
)
def test_validation(data):
    with pytest.raises(ValueError):
        AgentConfig.from_dict(data)


@pytest.mark.parametrize("value", ["nan", "inf"])
def test_non_finite_numbers_from_file_and_env(tmp_path: Path, value):
    """TOML 은 nan·inf 를 숫자로 받는다. nan 이면 루프가 쉬지 않고, inf 면 첫 대기에서 죽는다."""
    toml = tmp_path / "agent.toml"
    for key in ("active_interval", "idle_interval", "timeout", "interval", "idle_grace"):
        toml.write_text(f"{key} = {value}\n", encoding="utf-8")
        with pytest.raises(ValueError, match="유한한 수여야 한다"):
            load_config(toml, env={})
    for name in ("ACTIVE_INTERVAL", "IDLE_INTERVAL", "TIMEOUT", "INTERVAL", "IDLE_GRACE"):
        with pytest.raises(ValueError, match="유한한 수여야 한다"):
            load_config(None, env={f"RUNBOARD_{name}": value})


def test_numbers_above_timeout_max_are_too_large(tmp_path: Path):
    """유한해도 threading.TIMEOUT_MAX 를 넘으면 Event.wait·socket 시간 제한에서 OverflowError 다."""
    toml = tmp_path / "agent.toml"
    subjects = {
        "active_interval": "active_interval 이",
        "interval": "active_interval 이",  # 예전 이름
        "idle_interval": "idle_interval 이",
        "timeout": "timeout 이",
        "idle_grace": "idle_grace 가",
    }
    for key, subject in subjects.items():
        toml.write_text(f"{key} = 1e10\n", encoding="utf-8")
        with pytest.raises(ValueError) as exc:
            load_config(toml, env={})
        assert str(exc.value) == f"{subject} 너무 크다: 10000000000.0"
    keys = ("active_interval", "idle_interval", "timeout", "idle_grace")
    limit = threading.TIMEOUT_MAX
    cfg = AgentConfig.from_dict(dict.fromkeys(keys, limit))
    assert [getattr(cfg, key) for key in keys] == [limit] * 4, "TIMEOUT_MAX 까지는 된다"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("fake = true\n", "fake 는 [fake] 표여야 한다: True"),
        ("active_interval = [1]\n", "active_interval 는 숫자여야 한다: [1]"),
        ("[fake]\ngpu_count = [8]\n", "fake.gpu_count 는 숫자여야 한다: [8]"),
    ],
)
def test_wrong_types_in_file_are_value_errors(tmp_path: Path, text, message):
    toml = tmp_path / "agent.toml"
    toml.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_config(toml, env={})
    assert str(exc.value) == message


def test_node_id_from_env_and_file(tmp_path: Path):
    assert load_config(None, env={}).node_id is None
    assert load_config(None, env={"RUNBOARD_NODE_ID": "abc-123"}).node_id == "abc-123"
    toml = tmp_path / "agent.toml"
    toml.write_text("node_id = 'from-file'", encoding="utf-8")
    assert load_config(toml, env={}).node_id == "from-file"
