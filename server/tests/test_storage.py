"""스토리지 노드 끝에서 끝까지: 보고 수신(토큰·스키마 상한) → 상태·판정 → overview·상세, 이름(Storage_n, GPU 와도
겹치지 않게), 재시작 복원(last_report), 연결 판정, 5분 버킷 저장, 24시간·7일 이력.

보고는 storage_report(가짜 NAS)로 만든다. 판정 규칙 자체는 test_storage_detector 에서 본다.
"""

import asyncio
import contextlib
import json
import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from runboard_common.schemas import ReportError
from runboard_common.storage import MAX_ARRAY_DEVICES, MAX_ITEMS, DiskReport, VolumeReport
from runboard_server.core.engine import Engine
from runboard_server.db.models import StorageCapacitySampleRow, StorageIoSampleRow, StorageNodeRow
from runboard_server.db.repo import Repository
from runboard_server.main import _ticker, create_app
from runboard_server.storage.engine import StorageEngine

H0 = 1_760_598_000  # 정각. 5분·1시간 경계
DAY = 86400
GB = 10**9
JOIN_TOKEN = "join-token"
OVERVIEW = "/api/v1/storage/overview"
# 가짜 NAS 한 대의 용량 행 합계: / 950 GB, /boot 1.5 GB, /srv/archive 24 TB, ZFS 풀 tank 15 TB
SIZE = int((950 + 1.5 + 24_000 + 15_000) * GB)
USED = int((400 + 0.5 + 22_080 + 11_000) * GB)
FREE = (550 + 1 + 1_920 + 4_000) * GB


@pytest.fixture
def app(config, repo, authorize):
    config.auth.shared_token = JOIN_TOKEN

    class Clock:
        now = H0 + 5

    application = create_app(config, repo, start_scheduler=False)
    application.state.engine.clock = lambda: Clock.now  # 스토리지 엔진도 이 시계를 따른다
    application.state.clock = Clock
    authorize(application, "admin")  # 조회는 이용자 이상, 이름 변경·공지는 관리자
    return application


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def post(client, body, token: str | None = JOIN_TOKEN):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    content = body if isinstance(body, str) else body.model_dump_json()
    return client.post("/api/v1/storage/report", content=content, headers=headers)


@pytest.fixture
def send(client, app, storage_report):
    """now 로 시계를 옮기고 그 시각의 스토리지 보고를 보낸다. kw 는 storage_report 로 넘긴다."""

    def _send(now: float, node: str = "nas01", **kw) -> None:
        app.state.clock.now = now
        r = post(client, storage_report(now=now, node=node, **kw))
        assert r.status_code == 204, r.text

    return _send


@pytest.fixture
def send_gpu(client, app, fake_report):
    def _send(now: float, node: str = "fake01") -> None:
        app.state.clock.now = now
        r = client.post(
            "/api/v1/report",
            content=fake_report(now=now, node=node).model_dump_json(),
            headers={"Authorization": f"Bearer {JOIN_TOKEN}", "Content-Type": "application/json"},
        )
        assert r.status_code == 204

    return _send


def root_used(used_gb: int) -> list[VolumeReport]:
    """/ 하나 (950 GB 중 used_gb). 이력 테스트가 버킷마다 값을 바꿔 본다."""
    return [
        VolumeReport(
            mount="/",
            device="/dev/sda1",
            fstype="ext4",
            total_bytes=1000 * GB,
            used_bytes=used_gb * GB,
            free_bytes=(950 - used_gb) * GB,
        )
    ]


def reading(read_bps: float | None) -> list[DiskReport]:
    """노드 읽기 속도가 read_bps 인 디스크 하나 (쓰기는 늘 1)."""
    return [DiskReport(name="sda", read_bps=read_bps, write_bps=1.0)]


def nodes(client) -> list[dict]:
    return client.get(OVERVIEW).json()["nodes"]


# ---------------------------------------------------------------------- 보고 수신


def test_report_needs_an_agent_token(client, storage_report):
    body = storage_report(now=H0 + 5)
    assert post(client, body, token=None).status_code == 401
    assert post(client, body, token="wrong").status_code == 401
    assert nodes(client) == []
    assert post(client, body).status_code == 204, "등록 토큰"
    own = storage_report(now=H0 + 5, node="fake01")
    assert post(client, own, token="dev-token-fake01").status_code == 204, (
        "노드별 토큰도 GPU 와 같다"
    )
    other = storage_report(now=H0 + 5, node="nas02")
    assert post(client, other, token="dev-token-fake01").status_code == 401, "다른 노드의 토큰"
    assert [n["key"] for n in nodes(client)] == ["nas01", "fake01"]


def test_reports_over_the_schema_caps_are_422(client, storage_report):
    base = storage_report(now=H0 + 5).model_dump(mode="json")

    def body(**changes) -> str:
        return json.dumps({**base, **changes})

    volume = base["volumes"][0]
    volumes = [dict(volume, mount=f"/v{i}") for i in range(MAX_ITEMS["volumes"] + 1)]
    r = post(client, body(volumes=volumes))
    assert r.status_code == 422 and r.json()["detail"][0]["loc"][-1] == "volumes"
    array = dict(base["arrays"][0], devices=[f"sd{i}" for i in range(MAX_ARRAY_DEVICES + 1)])
    assert post(client, body(arrays=[array])).status_code == 422
    error = {"scope": "node", "item": "smart", "code": "ERROR"}
    assert post(client, body(errors=[error] * (MAX_ITEMS["errors"] + 1))).status_code == 422
    node = dict(base["node"], agent_version="v" * 33)
    assert post(client, body(node=node)).status_code == 422

    text = storage_report(now=H0 + 5).model_dump_json()
    for old, new in (
        ('"uptime_s":864000.0', '"uptime_s":Infinity'),
        ('"measured_ts":1760598005.0', '"measured_ts":NaN'),
    ):
        assert old in text
        r = post(client, text.replace(old, new))
        assert (r.status_code, r.json()["detail"]) == (
            422,
            "숫자 값에 NaN·Infinity 는 쓸 수 없다",
        ), "스키마는 지나지만 받지 않는다 (마지막 보고를 쓰는 DB 의 JSON 열이 NaN 을 받지 않는다)"
    assert nodes(client) == [], "아무것도 받지 않았다"


def test_long_error_strings_are_clipped(client, send):
    long = ReportError(scope="disk:" + "a" * 300, item="smart", code="ERROR", message="x" * 500)
    send(H0 + 5, errors=[long])
    err = client.get("/api/v1/storage/nodes/nas01").json()["errors"][0]
    assert (len(err["scope"]), err["code"], len(err["message"])) == (200, "ERROR", 200)


# ---------------------------------------------------------------------- 조회


def test_overview_summary_detail_and_notices(client, send):
    send(H0 + 5)
    send(H0 + 6, node="nas02", node_id="id-nas02", degraded=True)
    r = client.post("/api/v1/admin/notices", json={"text": "11/7(금) 18시까지 NAS 점검"})
    assert r.status_code == 201
    body = client.get(OVERVIEW).json()
    assert body["generated_ts"] == H0 + 6
    assert body["summary"] == {
        "nodes": 2,
        "nodes_offline": 0,
        "nodes_warn": 1,
        "nodes_crit": 1,
        "size_bytes": 2 * SIZE,
        "used_bytes": 2 * USED,
        "free_bytes": 2 * FREE,
    }
    assert body["notices"] == client.get("/api/v1/overview").json()["notices"]
    assert [n["text"] for n in body["notices"]] == ["11/7(금) 18시까지 NAS 점검"], (
        "GPU 와 같은 공지"
    )

    nas01, nas02 = body["nodes"]
    assert client.get("/api/v1/storage/nodes/nas01").json() == nas01
    head = {
        "kind": "storage",
        "key": "nas01",
        "display_name": "Storage_1",
        "hostname": "nas01",
        "node_id": None,
        "ip": "10.0.5.21",
        "conn_status": "online",
        "last_received_ts": H0 + 5,
        "last_measured_ts": H0 + 5,
        "age_s": 1.0,
        "report_interval_s": 10.0,
        "clock_skew_s": 0.0,
        "clock_skew_flag": False,
        "boot_id": "boot-nas01",
        "agent_version": "0.1.0",
        "os": "Ubuntu 22.04.4 LTS",
        "kernel": "5.15.0-122-generic",
        "uptime_s": 864_000.0,
        "cpu_percent": 7.5,
        "load_1m": 0.42,
        "mem_used_mb": 12_000,
        "mem_total_mb": 64_000,
    }
    assert {k: nas01[k] for k in head} == head
    assert (nas01["size_bytes"], nas01["used_bytes"], nas01["free_bytes"]) == (SIZE, USED, FREE)
    assert nas01["used_pct"] == pytest.approx(USED / SIZE * 100)
    assert (nas01["read_bps"], nas01["write_bps"], nas01["rx_bps"], nas01["tx_bps"]) == (
        72e6,
        36e6,
        186e6,
        97e6,
    ), "디스크·NIC 의 합"
    assert (nas01["health"], nas01["badges"]) == ("warn", ["용량 주의"])
    assert [(c["id"], c["health"]) for c in nas01["capacity"]] == [
        ("/", "ok"),
        ("/boot", "ok"),
        ("/srv/archive", "warn"),
        ("zfs:tank", "ok"),
    ]
    assert nas01["capacity"][3] == {
        "id": "zfs:tank",
        "label": "tank",
        "kind": "zfs_pool",
        "device": "tank",
        "fstype": "zfs",
        "used_bytes": 11_000 * GB,
        "free_bytes": 4_000 * GB,
        "size_bytes": 15_000 * GB,
        "used_pct": pytest.approx(11_000 / 15_000 * 100),
        "inodes_pct": None,
        "readonly": False,
        "health": "ok",
    }
    root = nas01["volumes"][0]
    assert (root["mount"], root["total_bytes"], root["inodes_pct"], root["health"]) == (
        "/",
        1000 * GB,
        10.0,
        "ok",
    )
    assert root["used_pct"] == pytest.approx(400 / 950 * 100), "df 처럼 used/(used+free)"
    assert [v["mount"] for v in nas01["volumes"]] == [
        "/",
        "/boot",
        "/srv/archive",
        "/tank",
        "/tank/data",
        "/tank/backup",
    ], "볼륨 표에는 ZFS 데이터셋도 보고 순서대로 나온다"
    assert {d["health"] for d in nas01["disks"]} == {"ok"} and len(nas01["disks"]) == 8
    assert [(a["name"], a["level"], a["health"]) for a in nas01["arrays"]] == [
        ("md0", "raid6", "ok"),
        ("tank", "raidz2", "ok"),
    ], "어레이의 level 은 RAID 수준 그대로, 건강은 health"
    assert [n["name"] for n in nas01["nets"]] == ["eno1", "enp65s0f0"]
    assert nas01["dirs"][1] == {
        "path": "/tank/data/datasets",
        "used_bytes": None,
        "measured_ts": None,
        "error": "du: 시간 초과",
    }

    assert (nas02["key"], nas02["display_name"], nas02["node_id"]) == (
        "id-nas02",
        "Storage_2",
        "id-nas02",
    ), "node_id 가 있으면 그것이 식별자"
    assert (nas02["health"], nas02["badges"]) == (
        "crit",
        ["용량 주의", "어레이 이상", "동기화 중", "디스크 고장", "디스크 주의"],
    )
    md0 = nas02["arrays"][0]
    assert (md0["state"], md0["failed_devices"], md0["sync_action"], md0["health"]) == (
        "degraded",
        ["sdc1"],
        "recovery",
        "crit",
    )
    assert next(d for d in nas02["disks"] if d["name"] == "sdc")["health"] == "crit"
    assert client.get("/api/v1/storage/nodes/nope").status_code == 404


def test_storage_routes_need_a_user_but_reports_do_not(
    config, repo, storage_report, authorize, share
):
    application = create_app(config, repo, start_scheduler=False)
    paths = (OVERVIEW, "/api/v1/storage/nodes/fake01", "/api/v1/storage/nodes/fake01/history")
    with TestClient(application) as c:
        body = storage_report(now=H0 + 5, node="fake01")
        assert post(c, body, token="dev-token-fake01").status_code == 204, "보고는 토큰만 본다"
        assert [c.get(p).status_code for p in paths] == [401, 401, 401]
        authorize(application, "pending")
        assert [c.get(p).status_code for p in paths] == [403, 403, 403]
        authorize(application, "user")
        assert [c.get(p).status_code for p in paths] == [200, 404, 404], "미배정 노드는 안 보인다"
        share(application, "storage", "fake01", "view")
        assert [c.get(p).status_code for p in paths] == [200, 200, 200]


def test_clock_skew_uses_received_time(client, app, send, storage_report):
    app.state.clock.now = H0 + 600
    assert post(client, storage_report(now=H0)).status_code == 204
    node = client.get("/api/v1/storage/nodes/nas01").json()
    assert node["clock_skew_flag"] is True and node["clock_skew_s"] == pytest.approx(600)
    assert node["conn_status"] == "online", "연결 판정은 수신 시각 기준"


# ---------------------------------------------------------------------- 이름


def test_names_do_not_collide_across_kinds(client, repo, send, send_gpu):
    """처음 붙는 이름(Server_n·Storage_n)과 이름 변경 모두 다른 종류의 화면 이름·식별자·호스트명을 피한다."""
    admin = "/api/v1/admin/nodes"
    send_gpu(H0 + 5)  # GPU fake01 → Server_1
    assert client.patch(f"{admin}/fake01", json={"display_name": "Storage_1"}).status_code == 200
    send(H0 + 6)  # 스토리지 순번 1 이지만 Storage_1 은 GPU 노드가 쓴다
    send(H0 + 7, node="nas02")
    assert {n["key"]: n["display_name"] for n in nodes(client)} == {
        "nas01": "Storage_2",
        "nas02": "Storage_3",
    }, "순번은 종류마다 따로"

    r = client.patch(f"{admin}/nas02", json={"display_name": "Server_2"})
    assert r.status_code == 200 and r.json()["kind"] == "storage"
    send_gpu(H0 + 8, node="fake02")  # GPU 순번 2 지만 Server_2 는 스토리지 노드가 쓴다
    send(H0 + 9, node="Server_4")  # 호스트명이 Server_4 인 스토리지 노드 → Storage_3 (비었다)
    send_gpu(H0 + 10, node="fake03")  # Server_3 은 fake02, Server_4 는 스토리지 노드의 호스트명
    gpu = {n["key"]: n["display_name"] for n in client.get("/api/v1/overview").json()["nodes"]}
    assert gpu == {"fake01": "Storage_1", "fake02": "Server_3", "fake03": "Server_5"}
    assert {n["key"]: n["display_name"] for n in nodes(client)}["Server_4"] == "Storage_3"

    conflicts = [
        ("nas01", "fake01", "fake01"),  # GPU 노드의 식별자·호스트명
        ("nas01", "Storage_1", "fake01"),  # GPU 노드의 화면 이름
        ("fake01", "nas02", "nas02"),  # 스토리지 노드의 식별자·호스트명
        ("fake02", "Storage_2", "nas01"),  # 스토리지 노드의 화면 이름
        ("nas01", "nas02", "nas02"),  # 같은 종류
    ]
    for key, name, owner in conflicts:
        r = client.patch(f"{admin}/{key}", json={"display_name": name})
        assert (r.status_code, r.json()["detail"]) == (
            409,
            f"다른 노드({owner})가 이미 쓰는 이름이다: {name}",
        ), (key, name)
    r = client.patch(f"{admin}/nas01", json={"display_name": "nas01"})
    assert r.status_code == 200 and r.json()["display_name"] == "nas01", "자기 호스트명은 된다"
    with repo.orm() as db:
        assert db.get(StorageNodeRow, "nas01").display_name == "nas01"


# ---------------------------------------------------------------------- 복원·연결


def test_restart_restores_nodes_offline_with_their_last_values(
    client, config, repo, send, authorize, share, caplog
):
    send(H0 + 5)
    send(H0 + 6, node="nas02", degraded=True)
    share(client.app, "storage", "nas01")
    share(client.app, "storage", "nas02")
    assert (
        client.patch("/api/v1/admin/nodes/nas02", json={"display_name": "백업-NAS"}).status_code
        == 200
    )
    before = client.get("/api/v1/storage/nodes/nas02").json()

    fresh_app = create_app(config, Repository(repo.db_url), start_scheduler=False)
    fresh_app.state.engine.clock = lambda: H0 + 3600
    authorize(fresh_app, "user")
    with TestClient(fresh_app) as fresh:
        restored = fresh.get(OVERVIEW).json()["nodes"]
        assert [(n["key"], n["display_name"], n["conn_status"]) for n in restored] == [
            ("nas01", "Storage_1", "offline"),
            ("nas02", "백업-NAS", "offline"),
        ], "재시작하면 비활성화로 시작한다"
        after = restored[1]
        kept = [k for k in before if k not in ("conn_status", "age_s")]
        assert {k: after[k] for k in kept} == {k: before[k] for k in kept}, (
            "마지막 보고(볼륨·디스크·어레이·NIC·디렉터리, 판정)를 그대로 보인다"
        )
        assert fresh.get(OVERVIEW).json()["summary"]["nodes_offline"] == 2

    with repo.orm() as db:
        db.get(StorageNodeRow, "nas01").last_report = {"node": {"name": "bad name"}}
        db.commit()
    again = create_app(config, Repository(repo.db_url), start_scheduler=False)
    authorize(again, "user")
    with caplog.at_level(logging.WARNING), TestClient(again) as fresh:
        node = fresh.get("/api/v1/storage/nodes/nas01").json()
        assert (node["display_name"], node["hostname"], node["ip"], node["volumes"]) == (
            "Storage_1",
            "nas01",
            "10.0.5.21",
            [],
        ), "읽을 수 없는 마지막 보고는 버리고 노드 행의 열로 이름·순번을 지킨다"
    assert "마지막 보고를 읽을 수 없다" in caplog.text


def test_new_report_after_restart_keeps_name_and_sequence(config, repo, storage_report):
    first = create_app(config, repo, start_scheduler=False)
    first.state.storage.ingest(storage_report(now=H0 + 5), received_ts=H0 + 5)
    fresh = create_app(config, Repository(repo.db_url), start_scheduler=False)
    storage = fresh.state.storage
    try:
        storage.restore()
        storage.ingest(storage_report(now=H0 + 50), received_ts=H0 + 50)
        storage.ingest(storage_report(now=H0 + 50, node="nas02"), received_ts=H0 + 50)
        assert [(n.key, n.seq, n.display_name) for n in storage.nodes.values()] == [
            ("nas01", 1, "Storage_1"),
            ("nas02", 2, "Storage_2"),
        ], "복원된 노드는 이름을 그대로 쓰고 새 노드는 다음 순번"
    finally:
        fresh.state.repo.close()


def test_conn_status_follows_the_declared_interval(client, app, repo, send):
    """에이전트가 10초 주기를 적어 보내므로 25초 뒤 지연, 40초 뒤 비활성화. 바뀌면 노드 행에도 쓴다."""
    send(H0 + 5)
    storage = app.state.storage

    def status_at(now: float) -> str:
        app.state.clock.now = now
        storage.tick()
        return client.get("/api/v1/storage/nodes/nas01").json()["conn_status"]

    assert status_at(H0 + 30) == "online"
    assert status_at(H0 + 31) == "delayed"
    assert status_at(H0 + 46) == "offline"
    with repo.orm() as db:
        assert db.get(StorageNodeRow, "nas01").conn_status == "offline"
    assert client.get(OVERVIEW).json()["summary"]["nodes_offline"] == 1
    send(H0 + 50)
    assert client.get("/api/v1/storage/nodes/nas01").json()["conn_status"] == "online"
    with repo.orm() as db:
        assert db.get(StorageNodeRow, "nas01").conn_status == "online"


def test_node_row_is_written_first_on_info_change_and_every_persist_interval(
    app, repo, storage_report
):
    storage = app.state.storage
    writes: list[float] = []
    original = repo.upsert_storage_node

    def spy(node):
        writes.append(node.received_ts)
        original(node)

    repo.upsert_storage_node = spy
    for now, ip in ((5, "10.0.5.21"), (15, "10.0.5.21"), (25, "10.0.5.99"), (45, "10.0.5.99")):
        storage.ingest(storage_report(now=H0 + now, ip=ip), received_ts=H0 + now)
    storage.ingest(storage_report(now=H0 + 55, ip="10.0.5.99"), received_ts=H0 + 55)
    assert writes == [H0 + 5, H0 + 25, H0 + 55], (
        "처음, IP 가 바뀌었을 때, 그 뒤 persist_interval(30초)이 지났을 때"
    )
    with repo.orm() as db:
        row = db.get(StorageNodeRow, "nas01")
        assert (row.ip, row.last_received_ts) == ("10.0.5.99", H0 + 55)
        assert row.last_report["node"]["measured_ts"] == H0 + 55
    storage.ingest(storage_report(now=H0 + 56, ip="nas.local"), received_ts=H0 + 56)
    with repo.orm() as db:
        assert db.get(StorageNodeRow, "nas01").ip is None, "IP 주소가 아닌 값은 열에 두지 않는다"


# ---------------------------------------------------------------------- 5분 버킷


def io_rows(repo) -> list[tuple]:
    with repo.orm() as db:
        rows = db.query(StorageIoSampleRow).order_by(StorageIoSampleRow.bucket_ts).all()
        return [(r.bucket_ts, r.read_bps, r.write_bps, r.samples) for r in rows]


def cap_rows(repo) -> dict[tuple[int, str], tuple[int, int]]:
    with repo.orm() as db:
        return {
            (r.bucket_ts, r.cap_id): (r.used_bytes, r.free_bytes)
            for r in db.query(StorageCapacitySampleRow).all()
        }


def test_bucket_is_written_when_the_next_bucket_starts(client, repo, send):
    send(H0 + 5, volumes=root_used(400), disks=reading(100.0))
    send(H0 + 105, volumes=root_used(410), disks=reading(None))
    send(H0 + 205, volumes=root_used(420), disks=reading(300.0))
    assert io_rows(repo) == [] and cap_rows(repo) == {}, "열린 버킷은 아직 쓰지 않는다"
    send(H0 + 305, volumes=root_used(430), disks=reading(500.0))
    assert io_rows(repo) == [(H0, 200.0, 1.0, 3)], "보고 셋의 평균. 값이 null 인 보고는 뺀다"
    assert cap_rows(repo) == {
        (H0, "/"): (420 * GB, 530 * GB),
        (H0, "zfs:tank"): (11_000 * GB, 4_000 * GB),  # 마운트된 데이터셋이 없어도 어레이의 용량
    }, "용량은 버킷 안 마지막 값"
    with repo.orm() as db:
        io = db.get(StorageIoSampleRow, ("nas01", H0))
        assert (io.rx_bps, io.tx_bps) == (186e6, 97e6)


def test_closed_bucket_is_written_by_tick_and_kept_until_written(app, repo, send, monkeypatch):
    send(H0 + 5)
    storage = app.state.storage
    storage.tick(now=H0 + 359)
    assert io_rows(repo) == [], "버킷이 끝나고 clock_skew_max_s(60초)가 지나야 닫힌다"

    def db_down(*args, **kwargs):
        raise OperationalError("INSERT", {}, ConnectionError("server closed the connection"))

    monkeypatch.setattr(repo, "write_storage_bucket", db_down)
    with pytest.raises(OperationalError):
        storage.tick(now=H0 + 360)
    assert storage.nodes["nas01"].bucket.ts == H0, "쓰지 못한 버킷은 비우지 않는다"
    monkeypatch.undo()
    storage.tick(now=H0 + 370)
    assert io_rows(repo) == [(H0, 72e6, 36e6, 1)]
    assert set(cap_rows(repo)) == {(H0, "/"), (H0, "/boot"), (H0, "/srv/archive"), (H0, "zfs:tank")}
    assert storage.nodes["nas01"].bucket is None


def test_failed_bucket_write_in_a_report_is_retried(app, repo, storage_report, monkeypatch):
    storage = app.state.storage
    storage.ingest(storage_report(now=H0 + 5), received_ts=H0 + 5)

    def db_down(*args, **kwargs):
        raise OperationalError("INSERT", {}, ConnectionError("server closed the connection"))

    monkeypatch.setattr(repo, "write_storage_bucket", db_down)
    with pytest.raises(OperationalError):  # 보고는 500 이다
        storage.ingest(storage_report(now=H0 + 305), received_ts=H0 + 305)
    bucket = storage.nodes["nas01"].bucket
    assert (bucket.ts, bucket.samples) == (H0, 1), "앞 버킷을 지키고 이 보고는 넣지 않는다"
    assert storage.nodes["nas01"].received_ts == H0 + 305, "최신 상태는 바뀐다"
    monkeypatch.undo()
    storage.ingest(storage_report(now=H0 + 315), received_ts=H0 + 315)
    assert io_rows(repo) == [(H0, 72e6, 36e6, 1)]
    assert (storage.nodes["nas01"].bucket.ts, storage.nodes["nas01"].bucket.samples) == (
        H0 + 300,
        1,
    )


def test_report_from_an_earlier_bucket_joins_the_open_bucket(app, repo, storage_report):
    """에이전트 시계가 조금 뒤로 가도(오차 기준 안) 이미 쓴 버킷을 덮어쓰지 않는다."""
    storage = app.state.storage
    for now in (H0 + 5, H0 + 305):
        storage.ingest(storage_report(now=now), received_ts=now)
    storage.ingest(storage_report(now=H0 + 290), received_ts=H0 + 310)
    bucket = storage.nodes["nas01"].bucket
    assert (bucket.ts, bucket.samples) == (H0 + 300, 2)
    assert [(ts, samples) for ts, _, _, samples in io_rows(repo)] == [(H0, 1)]


def test_bucket_upsert_overwrites_and_drops_rows_the_db_refuses(repo, caplog):
    rates = {"read_bps": 1.0, "write_bps": None, "rx_bps": None, "tx_bps": None}
    repo.write_storage_bucket("nas01", H0, {"/": (1, 2), "/data": (3, 4)}, rates, 2)
    rates = {"read_bps": 7.0, "write_bps": 8.0, "rx_bps": None, "tx_bps": None}
    repo.write_storage_bucket("nas01", H0, {"/": (5, 6)}, rates, 4)
    assert cap_rows(repo) == {(H0, "/"): (5, 6), (H0, "/data"): (3, 4)}, (
        "있는 행은 덮어쓰고 이번에 없는 행은 그대로 둔다"
    )
    assert io_rows(repo) == [(H0, 7.0, 8.0, 4)]

    with caplog.at_level(logging.WARNING):
        repo.write_storage_bucket("nas01", H0 + 300, {"/": (2**63, 0)}, rates, 1)
        repo.write_storage_bucket("nas01", H0 + 600, {"/a\x00b": (1, 1)}, rates, 1)
    assert "쓰지 못해 버린다" in caplog.text, "값 탓인 실패는 다시 해도 같으므로 버린다"
    assert [ts for ts, *_ in io_rows(repo)] == [H0], "한 트랜잭션이라 버킷째 버린다"


def test_without_db_reports_and_overview_work_but_history_is_503(
    config, registry, storage_report, authorize, share
):
    config.auth.shared_token = JOIN_TOKEN
    application = create_app(config, start_scheduler=False, use_db=False, registry=registry)
    authorize(application, "user")
    with TestClient(application) as c:
        assert post(c, storage_report(now=H0 + 5)).status_code == 204
        application.state.storage.tick()
        assert c.get(OVERVIEW).json()["nodes"] == [], "DB 가 없으면 그룹도 없다"
        share(application, "storage", "nas01")
        assert [n["key"] for n in c.get(OVERVIEW).json()["nodes"]] == ["nas01"]
        r = c.get("/api/v1/storage/nodes/nas01/history")
        assert (r.status_code, r.json()["detail"]) == (503, "DB 없이 실행 중이라 이력이 없다")


# ---------------------------------------------------------------------- 이력


def test_history_24h_and_7d_on_a_fixed_grid(client, app, send):
    pool = VolumeReport(
        mount="/tank/data",
        device="tank/data",
        fstype="zfs",
        total_bytes=9_000 * GB,
        used_bytes=5_000 * GB,
        free_bytes=4_000 * GB,
    )
    send(H0 + 5, volumes=[*root_used(400), pool], disks=reading(100.0))
    send(H0 + 105, volumes=[*root_used(410), pool], disks=reading(None))
    send(H0 + 205, volumes=[*root_used(420), pool], disks=reading(300.0))
    # H0+300 버킷에는 보고가 없다
    send(H0 + 605, volumes=[*root_used(450), pool], disks=reading(500.0))
    app.state.clock.now = H0 + 960
    app.state.storage.tick()  # H0+600 버킷은 H0+960 에 닫힌다

    body = client.get("/api/v1/storage/nodes/nas01/history").json()
    end = H0 + 900
    assert (body["key"], body["display_name"], body["range"], body["step_s"]) == (
        "nas01",
        "Storage_1",
        "24h",
        300,
    )
    assert (body["from_ts"], body["to_ts"]) == (end - DAY, end)
    assert [(c["id"], c["label"]) for c in body["capacity"]] == [("/", "/"), ("zfs:tank", "tank")]
    root = body["capacity"][0]["points"]
    assert [p["ts"] for p in root] == list(range(end - DAY, end, 300)), "288점 고정 격자"
    assert root[-3] == {
        "ts": H0,
        "used_bytes": 420 * GB,
        "free_bytes": 530 * GB,
        "size_bytes": 950 * GB,
        "used_pct": pytest.approx(420 / 950 * 100),
    }
    assert root[-2] == {
        "ts": H0 + 300,
        "used_bytes": None,
        "free_bytes": None,
        "size_bytes": None,
        "used_pct": None,
    }, "보고가 없던 칸은 null"
    assert root[-1]["used_bytes"] == 450 * GB and root[-4]["used_bytes"] is None
    tank = body["capacity"][1]["points"][-1]
    assert (tank["used_bytes"], tank["size_bytes"]) == (11_000 * GB, 15_000 * GB), "풀 용량"
    io = body["io"]
    assert [p["ts"] for p in io] == list(range(end - DAY, end, 300))
    assert io[-3] == {
        "ts": H0,
        "read_bps": 200.0,
        "write_bps": 1.0,
        "rx_bps": 186e6,
        "tx_bps": 97e6,
    }
    assert set(io[-2].values()) == {H0 + 300, None}
    assert io[-1]["read_bps"] == 500.0

    app.state.clock.now = H0 + 3660
    body = client.get("/api/v1/storage/nodes/nas01/history", params={"range": "7d"}).json()
    end = H0 + 3600
    assert (body["range"], body["step_s"], body["from_ts"], body["to_ts"]) == (
        "7d",
        3600,
        end - 7 * DAY,
        end,
    )
    root = body["capacity"][0]["points"]
    assert [p["ts"] for p in root] == list(range(end - 7 * DAY, end, 3600)), "168점 고정 격자"
    assert (root[-1]["ts"], root[-1]["used_bytes"]) == (H0, 450 * GB), "그 1시간의 마지막 버킷 값"
    assert root[-2]["used_bytes"] is None
    hour = body["io"][-1]
    assert hour["read_bps"] == pytest.approx((200.0 * 3 + 500.0) / 4), "버킷 보고 수로 가중한 평균"
    assert hour["write_bps"] == 1.0


def test_history_rejects_unknown_nodes_and_ranges(client, send):
    send(H0 + 5)
    assert client.get("/api/v1/storage/nodes/nope/history").status_code == 404
    r = client.get("/api/v1/storage/nodes/nas01/history", params={"range": "30d"})
    assert r.status_code == 422
    body = client.get("/api/v1/storage/nodes/nas01/history").json()
    assert body["capacity"] == [], "샘플이 하나도 없는 용량 행은 내지 않는다"
    assert len(body["io"]) == 288 and {p["read_bps"] for p in body["io"]} == {None}


# ---------------------------------------------------------------------- 시작·tick


def test_lifespan_restores_gpu_then_storage(config, repo, monkeypatch):
    order: list[str] = []
    monkeypatch.setattr(Engine, "restore", lambda self: order.append("gpu"))
    monkeypatch.setattr(StorageEngine, "restore", lambda self: order.append("storage"))
    with TestClient(create_app(config, repo, start_scheduler=False)):
        assert order == ["gpu", "storage"]


def test_open_buckets_are_written_at_shutdown(config, repo, storage_report, monkeypatch, caplog):
    """다시 켜면 열린 버킷 없이 시작하므로 끌 때 쓴다. DB 가 멈췄으면 로그만 남기고 끝까지 끈다."""
    application = create_app(config, repo, start_scheduler=False)
    with TestClient(application):
        application.state.storage.ingest(storage_report(now=H0 + 5), received_ts=H0 + 5)
        assert io_rows(repo) == []
    assert io_rows(repo) == [(H0, 72e6, 36e6, 1)], "아직 닫히지 않은 버킷도 쓴다"

    def db_down(*args, **kwargs):
        raise OperationalError("INSERT", {}, ConnectionError("server closed the connection"))

    again = create_app(config, repo, start_scheduler=False)
    closed: list[bool] = []
    monkeypatch.setattr(repo, "write_storage_bucket", db_down)
    monkeypatch.setattr(repo, "close", lambda: closed.append(True))
    with caplog.at_level(logging.ERROR), TestClient(again):
        again.state.storage.ingest(storage_report(now=H0 + 305), received_ts=H0 + 305)
    assert "종료 때 스토리지 버킷 저장 실패" in caplog.text
    assert closed == [True], "DB 연결을 닫고 끝난다"


def test_ticker_runs_each_tick_on_its_own(caplog):
    """GPU tick 이 실패해도 스토리지 tick 은 돈다. 스토리지 tick 은 GPU tick 안이 아니라 그 다음에 따로 돈다."""
    calls: list[str] = []

    class Gpu:
        def tick(self) -> None:
            calls.append("gpu")
            raise RuntimeError("DB 가 잠깐 끊겼다")

    class Storage:
        def tick(self) -> None:
            calls.append("storage")
            if len(calls) == 2:
                raise RuntimeError("DB 가 잠깐 끊겼다")

    async def scenario() -> None:
        task = asyncio.create_task(_ticker(Gpu(), Storage(), 0.0))
        for _ in range(500):
            if len(calls) >= 4:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    with caplog.at_level(logging.ERROR):
        asyncio.run(scenario())
    assert calls[:4] == ["gpu", "storage", "gpu", "storage"]
    messages = [r.getMessage() for r in caplog.records]
    assert "tick 실패" in messages and "스토리지 tick 실패" in messages
