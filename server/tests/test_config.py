"""서버 설정: runboard.yaml 과 DB 접속 정보 settings.ini."""

from pathlib import Path

import pytest
from sqlalchemy import make_url

from runboard_server.config import ServerConfig, load_db_url, load_server_config

SETTINGS = """\
[postgres_db]
host = db.internal
port = 6543
dbname = runboard
user = rb
password = p@ss:w/rd%
"""


def _write(tmp_path: Path, text: str = SETTINGS) -> Path:
    path = tmp_path / "settings.ini"
    path.write_text(text, encoding="utf-8")
    return path


def test_settings_ini_builds_postgres_url(tmp_path: Path):
    url = make_url(load_db_url(_write(tmp_path)))
    assert url.drivername == "postgresql+psycopg"
    assert (url.host, url.port, url.database, url.username) == (
        "db.internal",
        6543,
        "runboard",
        "rb",
    )
    assert url.password == "p@ss:w/rd%", "특수문자는 URL 이 이스케이프하고 % 는 보간하지 않는다"


def test_db_url_precedence(tmp_path: Path):
    yaml_file = tmp_path / "runboard.yaml"
    yaml_file.write_text("server:\n  db_url: postgresql://yaml-host/rb\n", encoding="utf-8")
    env = {"RUNBOARD_SETTINGS": str(_write(tmp_path))}
    cfg = load_server_config(yaml_file, env=env)
    assert make_url(cfg.server.db_url).host == "db.internal", "settings.ini 가 YAML 을 이긴다"
    env["RUNBOARD_DB_URL"] = "postgresql+psycopg://env-host/rb"
    assert load_server_config(yaml_file, env=env).server.db_url == env["RUNBOARD_DB_URL"], (
        "환경변수가 가장 세다"
    )


def test_without_settings_ini(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # 레포 루트의 실제 settings.ini 를 읽지 않게
    with pytest.raises(FileNotFoundError, match=r"\[postgres_db\] 에 host, port, dbname"):
        load_server_config(None, env={})
    yaml_file = tmp_path / "runboard.yaml"
    yaml_file.write_text("server:\n  db_url: postgresql://yaml-host/rb\n", encoding="utf-8")
    cfg = load_server_config(yaml_file, env={})
    assert cfg.server.db_url == "postgresql://yaml-host/rb", "YAML 의 db_url 도 읽는다"
    with pytest.raises(FileNotFoundError, match=r"missing\.ini"):
        load_server_config(yaml_file, env={"RUNBOARD_SETTINGS": "missing.ini"})


def test_only_postgres_is_accepted(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="PostgreSQL 만"):
        load_server_config(None, env={"RUNBOARD_DB_URL": "sqlite:///data/runboard.db"})
    with pytest.raises(ValueError, match="읽을 수 없다"):
        load_server_config(None, env={"RUNBOARD_DB_URL": "not a url"})


def test_registry_sections_in_yaml_are_rejected(tmp_path: Path):
    """사용자·서비스는 DB 로 옮겼다. 예전 YAML 을 그대로 쓰면 조용히 무시하지 않고 알린다."""
    yaml_file = tmp_path / "runboard.yaml"
    yaml_file.write_text("users:\n  - username: a\nservices: []\n", encoding="utf-8")
    env = {"RUNBOARD_SETTINGS": str(_write(tmp_path))}
    with pytest.raises(ValueError, match=r"users, services 는 이제 DB 에서 관리한다"):
        load_server_config(yaml_file, env=env)


def test_missing_settings_are_named(tmp_path: Path):
    with pytest.raises(ValueError, match="dbname, user, password"):
        load_db_url(_write(tmp_path, "[postgres_db]\nhost = h\nport = 5432\n"))
    with pytest.raises(ValueError, match=r"\[postgres_db\] 섹션이 없다"):
        load_db_url(_write(tmp_path, SETTINGS.replace("[postgres_db]", "[database]")))


def test_retention_from_yaml_and_env(tmp_path: Path):
    env = {"RUNBOARD_SETTINGS": str(_write(tmp_path))}
    retention = load_server_config(None, env=env).server.retention
    assert (retention.raw_days, retention.agg_days, retention.sessions_days) == (7, 90, 365)

    yaml_file = tmp_path / "runboard.yaml"
    yaml_file.write_text("server:\n  retention:\n    raw_days: 3\n", encoding="utf-8")
    env["RUNBOARD_RETENTION_AGG_DAYS"] = "30.5"
    retention = load_server_config(yaml_file, env=env).server.retention
    assert (retention.raw_days, retention.agg_days, retention.sessions_days) == (3, 30.5, 365), (
        "환경변수가 YAML 을 덮어쓴다"
    )
    env["RUNBOARD_RETENTION_SESSIONS_DAYS"] = "0"
    with pytest.raises(ValueError, match="sessions_days"):
        load_server_config(yaml_file, env=env)  # 0 이면 끝난 세션이 전부 지워진다
    env["RUNBOARD_RETENTION_SESSIONS_DAYS"] = "inf"
    with pytest.raises(ValueError, match="finite"):
        load_server_config(yaml_file, env=env)  # 무한이면 기한을 계산하지 못해 tick 마다 실패한다


@pytest.mark.parametrize("value", [".inf", "36501"])
def test_retention_must_be_finite_and_bounded(tmp_path: Path, value: str):
    """'계속 보존' 으로 .inf 를 적거나 아주 큰 값을 적으면 기한이 bucket_ts(BIGINT) 범위를 넘는다."""
    yaml_file = tmp_path / "runboard.yaml"
    yaml_file.write_text(f"server:\n  retention:\n    agg_days: {value}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="agg_days"):
        load_server_config(yaml_file, env={"RUNBOARD_SETTINGS": str(_write(tmp_path))})
    yaml_file.write_text("server:\n  retention:\n    agg_days: 36500\n", encoding="utf-8")
    cfg = load_server_config(yaml_file, env={"RUNBOARD_SETTINGS": str(_write(tmp_path))})
    assert cfg.server.retention.agg_days == 36500, "100년까지는 받는다"


def test_example_yaml_loads(tmp_path: Path):
    example = Path(__file__).resolve().parents[2] / "deploy" / "runboard.example.yaml"
    cfg = load_server_config(example, env={"RUNBOARD_SETTINGS": str(_write(tmp_path))})
    assert cfg.server.retention.raw_days == 7 and cfg.server.retention.agg_days == 90
    assert (cfg.auth.session_days, cfg.auth.session_max_days) == (14, 30)
    assert cfg.storage == ServerConfig().storage, "예시는 기본값을 그대로 적는다"
    assert cfg.terminal == ServerConfig().terminal, "예시는 기본값을 그대로 적는다"


def test_terminal_section(tmp_path: Path):
    env = {"RUNBOARD_SETTINGS": str(_write(tmp_path))}
    term = load_server_config(None, env=env).terminal
    assert (term.enabled, term.connect_timeout_s, term.max_per_account, term.max_total) == (
        True,
        10,
        4,
        32,
    )
    assert term.allowed_networks == ["10.0.0.0/8", "192.168.0.0/16"], (
        "Docker 브리지(172.16/12)는 뺀다"
    )
    assert term.allowed_clients == [
        "127.0.0.0/8",
        "10.0.0.0/8",
        "192.168.0.0/16",
        "::1/128",
        "fc00::/7",
    ], (
        "Docker 브리지(172.16/12)는 뺀다. 컨테이너의 서버는 외부 접속을 브리지 게이트웨이 주소로 볼 수 있다"
    )
    yaml_file = tmp_path / "runboard.yaml"
    yaml_file.write_text(
        "terminal:\n  allowed_networks: [10.0.3.54/16, '172.17.0.0/16']\n"
        "  allowed_clients: ['0.0.0.0/0', '::/0']\n  connect_timeout_s: 30\n",
        encoding="utf-8",
    )
    term = load_server_config(yaml_file, env=env).terminal
    assert term.allowed_networks == ["10.0.0.0/16", "172.17.0.0/16"], "호스트 비트는 지운다"
    assert term.allowed_clients == ["0.0.0.0/0", "::/0"] and term.connect_timeout_s == 30
    for body, field in (
        ("allowed_networks: [lab]", "allowed_networks"),  # 이름은 받지 않는다
        ("allowed_clients: ['10.0.0.0/33']", "allowed_clients"),
        ("connect_timeout_s: 0", "connect_timeout_s"),
        ("connect_timeout_s: 121", "connect_timeout_s"),
        ("max_per_account: 0", "max_per_account"),
        ("max_total: 0", "max_total"),
    ):
        yaml_file.write_text(f"terminal:\n  {body}\n", encoding="utf-8")
        with pytest.raises(ValueError, match=field):
            load_server_config(yaml_file, env=env)


def test_storage_thresholds_are_validated(tmp_path: Path):
    env = {"RUNBOARD_SETTINGS": str(_write(tmp_path))}
    st = load_server_config(None, env=env).storage
    assert (st.display_name_prefix, st.usage_warn_pct, st.usage_crit_pct) == ("Storage_", 85, 95)
    assert (st.disk_temp_warn_c, st.ssd_temp_warn_c) == (55, 70)
    yaml_file = tmp_path / "runboard.yaml"
    yaml_file.write_text(
        "storage:\n  display_name_prefix: NAS-\n  usage_warn_pct: 70\n  usage_crit_pct: 80\n",
        encoding="utf-8",
    )
    st = load_server_config(yaml_file, env=env).storage
    assert (st.display_name_prefix, st.usage_warn_pct, st.usage_crit_pct) == ("NAS-", 70, 80)
    for body, field in (
        ("usage_warn_pct: 95\n  usage_crit_pct: 90", "usage_warn_pct"),  # 주의가 위험보다 높다
        ("usage_warn_pct: 95", "usage_warn_pct"),  # 위험 기본값 95 와 같다
        ("usage_crit_pct: 101", "usage_crit_pct"),
        ("usage_warn_pct: 0", "usage_warn_pct"),
    ):
        yaml_file.write_text(f"storage:\n  {body}\n", encoding="utf-8")
        with pytest.raises(ValueError, match=field):
            load_server_config(yaml_file, env=env)


def test_auth_session_validation(tmp_path: Path):
    env = {"RUNBOARD_SETTINGS": str(_write(tmp_path))}
    assert load_server_config(None, env=env).auth.session_days == 14
    yaml_file = tmp_path / "runboard.yaml"
    yaml_file.write_text("auth:\n  session_days: 7\n  session_max_days: 60\n", encoding="utf-8")
    cfg = load_server_config(yaml_file, env=env)
    assert (cfg.auth.session_days, cfg.auth.session_max_days) == (7, 60)
    yaml_file.write_text("auth:\n  session_days: 40\n  session_max_days: 30\n", encoding="utf-8")
    with pytest.raises(ValueError, match="session_max_days"):
        load_server_config(yaml_file, env=env)  # 절대 만료가 슬라이딩보다 짧으면 안 된다
    yaml_file.write_text("auth:\n  session_days: 0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="session_days"):
        load_server_config(yaml_file, env=env)


def test_owner_ignore_commands(tmp_path: Path):
    """보고에서 빼는 실행 파일명 목록. 기본은 데스크톱 화면 서버 Xorg 하나, 빈 목록이면 모두 센다."""
    assert ServerConfig().owner.ignore_commands == ["Xorg"]
    yaml_file = tmp_path / "runboard.yaml"
    env = {"RUNBOARD_SETTINGS": str(_write(tmp_path))}
    yaml_file.write_text("owner:\n  ignore_commands: [Xorg, gnome-shell]\n", encoding="utf-8")
    assert load_server_config(yaml_file, env=env).owner.ignore_commands == ["Xorg", "gnome-shell"]
    yaml_file.write_text("owner:\n  ignore_commands: []\n", encoding="utf-8")
    assert load_server_config(yaml_file, env=env).owner.ignore_commands == []
