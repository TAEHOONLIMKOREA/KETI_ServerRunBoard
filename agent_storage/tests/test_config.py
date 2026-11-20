import threading
from pathlib import Path

import pytest

from runboard_storage_agent.config import AgentConfig, load_config, short_hostname


def test_defaults_without_file():
    cfg = load_config(None, env={}, overrides=None)
    assert cfg.collector == "system"
    assert (cfg.interval, cfg.timeout, cfg.smart, cfg.smart_interval) == (10.0, 5.0, True, 1800.0)
    assert (cfg.dir_usage_paths, cfg.dir_usage_interval, cfg.exclude_mounts) == ((), 21600.0, ())
    assert cfg.server_url is None and cfg.fake.degraded is False
    assert cfg.node_name == short_hostname() and "." not in cfg.node_name


def test_precedence_file_env_cli(tmp_path: Path):
    toml = tmp_path / "storage-agent.toml"
    toml.write_text(
        'server_url = "http://file"\ntoken = "file-token"\nnode_name = "from-file"\n'
        "interval = 20\nsmart = false\nsmart_interval = 1200\n"
        'dir_usage_paths = ["/data/*", "/srv/archive"]\nexclude_mounts = ["/mnt/*"]\n'
        "[fake]\ndegraded = true\n",
        encoding="utf-8",
    )
    env = {"RUNBOARD_SERVER": "http://env", "RUNBOARD_INTERVAL": "30", "RUNBOARD_NODE_NAME": ""}
    cfg = load_config(
        toml,
        env=env,
        overrides={"server_url": "http://cli", "token": None, "node_id": "cli-id"},
    )
    assert cfg.server_url == "http://cli", "CLI 가 환경변수와 파일을 이긴다"
    assert cfg.token == "file-token", "CLI 의 None 은 지정 안 함"
    assert cfg.interval == 30.0, "환경변수가 파일을 이긴다"
    assert cfg.node_name == "from-file", "빈 환경변수는 없는 것으로 본다"
    assert cfg.node_id == "cli-id"
    assert (cfg.smart, cfg.smart_interval) == (False, 1200.0)
    assert cfg.dir_usage_paths == ("/data/*", "/srv/archive")
    assert cfg.exclude_mounts == ("/mnt/*",)
    assert cfg.fake.degraded is True


def test_env_keys():
    env = {
        "RUNBOARD_TOKEN": "t",
        "RUNBOARD_NODE_NAME": "nas09",
        "RUNBOARD_NODE_ID": "abc-123",
        "RUNBOARD_TIMEOUT": "99",  # 스토리지 에이전트는 읽지 않는다
    }
    cfg = load_config(None, env=env)
    assert (cfg.token, cfg.node_name, cfg.node_id, cfg.timeout) == ("t", "nas09", "abc-123", 5.0)


def test_single_string_is_a_one_item_list():
    assert AgentConfig.from_dict({"dir_usage_paths": "/data"}).dir_usage_paths == ("/data",)


def test_missing_explicit_file_is_error(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nope.toml", env={})


@pytest.mark.parametrize(
    "data",
    [
        {"interval": 0},
        {"timeout": -1},
        {"smart_interval": 0},
        {"dir_usage_interval": 0},
        {"collector": "nvml"},
        {"node_name": "nas 01"},
        {"node_name": "n" * 65},
        {"node_id": "bad id"},
        {"dir_usage_paths": ["data/*"]},
        {"dir_usage_paths": [1, 2]},
        {"exclude_mounts": {"a": 1}},
        {"interval": "abc"},
        {"interval": float("nan")},
        {"timeout": float("inf")},
        {"smart_interval": float("-inf")},
        {"dir_usage_interval": "nan"},
        {"interval": True},
        {"smart_interval": [600]},
        {"timeout": 10**400},
        {"fake": True},
        {"fake": "degraded"},
        {"containers_interval": 0},
        {"docker_df_interval": "nan"},
        {"docker_socket": "docker.sock"},
    ],
)
def test_validation(data):
    with pytest.raises(ValueError):
        AgentConfig.from_dict({"node_name": "nas01", **data})


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_non_finite_numbers_from_file_and_env(tmp_path: Path, value):
    """TOML 은 nan·inf 를 숫자로 받는다. nan 이면 루프가 쉬지 않고, inf 면 첫 대기에서 죽는다."""
    toml = tmp_path / "storage-agent.toml"
    for key in ("interval", "timeout", "smart_interval", "dir_usage_interval"):
        toml.write_text(f"{key} = {value}\n", encoding="utf-8")
        with pytest.raises(ValueError) as exc:
            load_config(toml, env={})
        assert str(exc.value) == f"{key} 은 0 보다 큰 유한한 수여야 한다: {value}"
    with pytest.raises(ValueError) as exc:
        load_config(None, env={"RUNBOARD_INTERVAL": value})
    assert str(exc.value) == f"interval 은 0 보다 큰 유한한 수여야 한다: {value}"


def test_numbers_above_timeout_max_are_too_large(tmp_path: Path):
    """유한해도 threading.TIMEOUT_MAX 를 넘으면 Event.wait·socket 시간 제한에서 OverflowError 다."""
    toml = tmp_path / "storage-agent.toml"
    keys = ("interval", "timeout", "smart_interval", "dir_usage_interval")
    for key in keys:
        toml.write_text(f"{key} = 1e10\n", encoding="utf-8")
        with pytest.raises(ValueError) as exc:
            load_config(toml, env={})
        assert str(exc.value) == f"{key} 이 너무 크다: 10000000000.0"
    limit = threading.TIMEOUT_MAX
    cfg = AgentConfig.from_dict({"node_name": "nas01", **dict.fromkeys(keys, limit)})
    assert [getattr(cfg, key) for key in keys] == [limit] * 4, "TIMEOUT_MAX 까지는 된다"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("fake = true\n", "fake 는 [fake] 표여야 한다: True"),
        ("smart_interval = [600]\n", "smart_interval 는 숫자여야 한다: [600]"),
        ("interval = false\n", "interval 는 숫자여야 한다: False"),
    ],
)
def test_wrong_types_in_file_are_value_errors(tmp_path: Path, text, message):
    toml = tmp_path / "storage-agent.toml"
    toml.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_config(toml, env={})
    assert str(exc.value) == message


def test_container_keys(tmp_path: Path):
    path = tmp_path / "storage-agent.toml"
    path.write_text(
        'containers = false\ndocker_socket = "/run/user/1000/docker.sock"\n'
        "containers_interval = 15\ndocker_df_interval = 600\n",
        encoding="utf-8",
    )
    cfg = load_config(path, env={})
    assert (cfg.containers, cfg.docker_socket) == (False, "/run/user/1000/docker.sock")
    assert (cfg.containers_interval, cfg.docker_df_interval) == (15.0, 600.0)
    assert load_config(None, env={}).containers is True, "기본은 켬"
