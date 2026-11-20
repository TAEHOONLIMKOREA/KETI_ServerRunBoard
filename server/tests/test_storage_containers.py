"""스토리지 노드의 컨테이너 현황 (P2-1): 판정(뱃지·재시작 반복·감시 대상), 개요의 요약과 상세의 목록, 볼륨별 컨테이너,
감시 대상 관리 API 와 DB, 옛 에이전트(containers 없음)와 Docker 를 읽지 못한 보고.
"""

import json

import pytest
from fastapi.testclient import TestClient

from runboard_common.schemas import MAX_CONTAINERS, MAX_PORTS, PortBinding, ReportError
from runboard_common.storage import ContainerMount, ContainerReport, DockerInfo
from runboard_server.db.models import StorageWatchedContainerRow
from runboard_server.main import create_app
from runboard_server.storage.detector import (
    RESTART_WINDOW_S,
    container_flags,
    flags_level,
    restart_increase,
    track_restarts,
    watched_down,
)

H0 = 1_760_598_000
JOIN_TOKEN = "join-token"
OVERVIEW = "/api/v1/storage/overview"
NODE = "/api/v1/storage/nodes/nas01"
WATCH = "/api/v1/admin/nodes/nas01/watched-containers"


def ctr(name: str, state: str = "running", **kw) -> ContainerReport:
    return ContainerReport(
        id=kw.pop("id", (name.encode().hex() * 64)[:64]),
        name=name,
        image=kw.pop("image", f"{name}:latest"),
        state=state,
        **kw,
    )


def containers(**changes) -> list[ContainerReport]:
    """minio(감시 후보, /tank/data 마운트), db(로컬 포트, 볼륨), backup(멈춤, / 아래 경로). changes 로 줄을 바꾼다."""
    rows = {
        "minio": ctr(
            "minio",
            health="healthy",
            compose_project="minio",
            compose_service="minio",
            ports=[PortBinding(host_ip="0.0.0.0", host_port=9000, container_port=9000)],
            mounts=[ContainerMount(type="bind", source="/tank/data/minio", destination="/data")],
            cpu_pct=12.5,
            mem_used_bytes=1_000_000,
            restart_count=0,
        ),
        "db": ctr(
            "db",
            image="postgres:16",
            ports=[PortBinding(host_ip="127.0.0.1", host_port=5432, container_port=5432)],
            mounts=[
                ContainerMount(
                    type="volume",
                    name="db",
                    source="/var/lib/docker/volumes/db/_data",
                    destination="/var/lib/postgresql/data",
                )
            ],
            restart_count=0,
        ),
        "backup": ctr(
            "backup",
            state="exited",
            exit_code=0,
            labels={"runboard.launcher": "jihye"},
            mounts=[
                ContainerMount(
                    type="bind", source="/srv/archive", destination="/src", readonly=True
                ),
                ContainerMount(type="tmpfs", destination="/tmp"),
            ],
            restart_count=0,
        ),
    }
    for name, fields in changes.items():
        rows[name] = rows[name].model_copy(update=fields)
    return list(rows.values())


# ---------------------------------------------------------------------- 판정 (순수 함수)


def test_container_flags_and_levels():
    assert container_flags(ctr("a"), watched=True, increase=0) == []
    assert container_flags(ctr("a", "exited"), watched=False, increase=0) == [], (
        "감시 대상이 아니면 멈춤만으로는 뱃지가 없다"
    )
    flags = container_flags(
        ctr("a", "restarting", health="unhealthy", oom_killed=True), watched=True, increase=0
    )
    assert flags == ["컨테이너 중지", "재시작 반복", "컨테이너 이상", "메모리 부족 종료"]
    assert flags_level(flags) == "crit" and flags_level(["컨테이너 이상"]) == "warn"
    assert flags_level([]) == "ok"
    assert container_flags(ctr("a"), watched=False, increase=3) == ["재시작 반복"]


def test_restart_window_keeps_the_count_at_the_start():
    c = ctr("a", restart_count=5)
    h = track_restarts({}, [c], 0.0)
    h = track_restarts(h, [c.model_copy(update={"restart_count": 6})], 100.0)
    h = track_restarts(h, [c.model_copy(update={"restart_count": 8})], 500.0)
    assert restart_increase(h[c.id]) == 3
    h = track_restarts(h, [c.model_copy(update={"restart_count": 8})], 650.0)
    assert h[c.id][0] == (0.0, 5), "구간 시작(50초)에는 아직 5 였다"
    assert restart_increase(h[c.id]) == 3
    h = track_restarts(h, [c.model_copy(update={"restart_count": 8})], 700.0)
    assert h[c.id][0] == (100.0, 6), "구간 시작 직전의 값 하나만 남긴다"
    assert restart_increase(h[c.id]) == 2
    h = track_restarts(h, [c.model_copy(update={"restart_count": 8})], 500.0 + RESTART_WINDOW_S)
    assert restart_increase(h[c.id]) == 0, "10분 동안 늘지 않았다"
    h = track_restarts(h, [c.model_copy(update={"restart_count": 0})], 1200.0)
    assert h[c.id] == [(1200.0, 0)], "줄면 처음부터 센다"
    assert track_restarts(h, [], 1300.0) == {}, "사라진 컨테이너는 지운다"


def test_watched_down(storage_report):
    report = storage_report(containers=containers())
    assert watched_down(report, {"minio", "backup", "gone"}) == ["backup", "gone"]
    old = storage_report()
    assert watched_down(old, {"minio"}) == [], "수집하지 않는 보고는 확인할 것이 없다"
    failed = storage_report(
        errors=[ReportError(scope="node", item="docker", code="ERROR", message="시간 초과")]
    )
    assert watched_down(failed, {"minio"}) == ["minio"], "Docker 를 읽지 못하면 확인 못 함"


# ---------------------------------------------------------------------- API


@pytest.fixture
def app(config, repo, authorize):
    config.auth.shared_token = JOIN_TOKEN

    class Clock:
        now = H0 + 5

    application = create_app(config, repo, start_scheduler=False)
    application.state.engine.clock = lambda: Clock.now
    application.state.clock = Clock
    authorize(application, "admin")
    return application


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def send(client, app, storage_report):
    def _send(now: float, node: str = "nas01", **kw):
        app.state.clock.now = now
        r = client.post(
            "/api/v1/storage/report",
            content=storage_report(now=now, node=node, **kw).model_dump_json(),
            headers={"Authorization": f"Bearer {JOIN_TOKEN}", "Content-Type": "application/json"},
        )
        assert r.status_code == 204, r.text

    return _send


def test_overview_has_the_summary_and_detail_the_rows(client, send):
    docker = DockerInfo(version="27.3.1", api_version="1.47", images_bytes=10)
    send(H0 + 5, containers=containers(), docker=docker)
    card = client.get(OVERVIEW).json()["nodes"][0]
    assert card["container_summary"] == {
        "total": 3,
        "running": 2,
        "stopped": 1,
        "watched": 0,
        "watched_down": 0,
        "flagged": 0,
    }
    assert card["containers"] is None, "개요에는 목록을 싣지 않는다"
    assert card["docker"]["version"] == "27.3.1"
    assert card["badges"] == ["용량 주의"], "감시 대상이 아니면 멈춘 backup 에 뱃지가 없다"

    detail = client.get(NODE).json()
    rows = {c["name"]: c for c in detail["containers"]}
    assert list(rows) == ["minio", "db", "backup"], "보고 순서"
    assert rows["backup"]["launcher"] == "jihye" and rows["minio"]["launcher"] is None
    assert (rows["minio"]["watched"], rows["minio"]["flags"], rows["minio"]["level"]) == (
        False,
        [],
        "ok",
    )
    assert rows["minio"]["ports"][0]["host_port"] == 9000 and rows["minio"]["cpu_pct"] == 12.5
    mounted = {v["mount"]: v["containers"] for v in detail["volumes"]}
    assert mounted["/tank/data"] == ["minio"], "가장 긴 마운트 위치에 붙인다"
    assert mounted["/srv/archive"] == ["backup"]
    assert mounted["/"] == ["db"], "Docker 볼륨은 /var/lib/docker 가 든 볼륨"
    assert detail["watched_missing"] == []


def test_watch_targets_raise_badges_and_survive_a_restart(client, app, repo, send, config):
    send(H0 + 5, containers=containers())
    r = client.put(WATCH, json={"names": ["minio", "/backup", "gone", "minio"]})
    assert r.status_code == 200, r.text
    assert r.json() == {"names": ["backup", "gone", "minio"]}, "앞의 / 를 떼고 한 번씩, 이름 순"
    card = client.get(OVERVIEW).json()["nodes"][0]
    assert card["badges"] == ["용량 주의", "컨테이너 중지"]
    assert card["health"] == "crit"
    assert card["container_summary"]["watched"] == 3
    assert card["container_summary"]["watched_down"] == 2, "멈춘 backup 과 없는 gone"
    detail = client.get(NODE).json()
    rows = {c["name"]: c for c in detail["containers"]}
    assert rows["backup"]["flags"] == ["컨테이너 중지"] and rows["backup"]["level"] == "crit"
    assert rows["minio"]["watched"] is True and rows["minio"]["flags"] == []
    assert detail["watched_missing"] == ["gone"]

    with repo.orm() as db:
        rows_in_db = {
            (r.node_key, r.name, r.added_by) for r in db.query(StorageWatchedContainerRow)
        }
    assert rows_in_db == {
        ("nas01", "backup", "admin"),
        ("nas01", "gone", "admin"),
        ("nas01", "minio", "admin"),
    }
    # 다시 띄우면 DB 에서 읽는다
    again = create_app(config, repo, start_scheduler=False)
    again.dependency_overrides = app.dependency_overrides
    with TestClient(again) as c2:
        assert again.state.storage.watched_of("nas01") == {"backup", "gone", "minio"}
        assert c2.get(OVERVIEW).json()["nodes"][0]["badges"][-1] == "컨테이너 중지"

    assert client.put(WATCH, json={"names": ["minio"]}).json() == {"names": ["minio"]}
    assert client.get(OVERVIEW).json()["nodes"][0]["health"] == "warn"
    assert client.put(WATCH, json={"names": []}).json() == {"names": []}
    assert app.state.storage.watched_of("nas01") == frozenset()


def test_watch_api_rules(client, app, authorize, send, send_gpu_like):
    send(H0 + 5, containers=containers())
    assert (
        client.put("/api/v1/admin/nodes/nope/watched-containers", json={"names": []}).status_code
        == 404
    )
    send_gpu_like("gpu01")
    r = client.put("/api/v1/admin/nodes/gpu01/watched-containers", json={"names": ["x"]})
    assert r.status_code == 404, "GPU 노드에는 감시 대상이 없다"
    for bad in ([""], ["a\nb"], ["x" * 129], ["n"] * 257):
        assert client.put(WATCH, json={"names": bad}).status_code == 422, bad
    authorize(app, "user")
    assert client.put(WATCH, json={"names": ["minio"]}).status_code == 403


@pytest.fixture
def send_gpu_like(client, app, fake_report):
    def _send(node: str) -> None:
        r = client.post(
            "/api/v1/report",
            content=fake_report(now=app.state.clock.now, node=node).model_dump_json(),
            headers={"Authorization": f"Bearer {JOIN_TOKEN}", "Content-Type": "application/json"},
        )
        assert r.status_code == 204

    return _send


def test_deleting_the_node_drops_its_watch_targets(client, app, repo, send):
    send(H0 + 5, containers=containers())
    client.put(WATCH, json={"names": ["minio"]})
    app.state.clock.now = H0 + 5 + 3600  # 끊김
    assert client.delete("/api/v1/admin/nodes/nas01?kind=storage").status_code == 204
    with repo.orm() as db:
        assert db.query(StorageWatchedContainerRow).count() == 0
    assert app.state.storage.watched_of("nas01") == frozenset()
    send(H0 + 4000, containers=containers(minio={"state": "exited"}))
    assert client.get(OVERVIEW).json()["nodes"][0]["badges"] == ["용량 주의"], (
        "다시 등록된 노드는 감시 대상을 이어받지 않는다"
    )


def test_restart_loop_badge_comes_and_goes(client, send):
    send(H0, containers=containers(db={"restart_count": 0}))
    send(H0 + 60, containers=containers(db={"restart_count": 2}))
    assert client.get(OVERVIEW).json()["nodes"][0]["badges"] == ["용량 주의"]
    send(H0 + 120, containers=containers(db={"restart_count": 3}))
    card = client.get(OVERVIEW).json()["nodes"][0]
    assert card["badges"] == ["용량 주의", "재시작 반복"]
    assert card["container_summary"]["flagged"] == 1
    row = next(c for c in client.get(NODE).json()["containers"] if c["name"] == "db")
    assert (row["restarts_recent"], row["level"]) == (3, "warn")
    send(H0 + 120 + RESTART_WINDOW_S + 10, containers=containers(db={"restart_count": 3}))
    assert client.get(OVERVIEW).json()["nodes"][0]["badges"] == ["용량 주의"]
    send(H0 + 1000, containers=containers(db={"state": "restarting", "oom_killed": True}))
    assert client.get(OVERVIEW).json()["nodes"][0]["badges"] == [
        "용량 주의",
        "재시작 반복",
        "메모리 부족 종료",
    ]


def test_old_agents_and_docker_failures(client, send, storage_report):
    send(H0 + 5)  # 옛 에이전트: containers 가 없다
    card = client.get(OVERVIEW).json()["nodes"][0]
    assert (card["container_summary"], card["containers"], card["docker"]) == (None, None, None)
    client.put(WATCH, json={"names": ["minio"]})
    assert client.get(OVERVIEW).json()["nodes"][0]["badges"] == ["용량 주의"], (
        "수집하지 않는 보고로는 멈췄다고 하지 않는다"
    )
    failure = ReportError(scope="node", item="docker", code="ERROR", message="Docker /x: 시간 초과")
    send(H0 + 15, errors=[failure])
    card = client.get(OVERVIEW).json()["nodes"][0]
    assert card["badges"] == ["용량 주의", "컨테이너 중지", "수집 오류"]
    assert client.get(NODE).json()["watched_missing"] == ["minio"]
    raw = json.loads(storage_report(now=H0 + 25).model_dump_json())
    del raw["containers"], raw["docker"]  # 필드를 모르는 에이전트
    r = client.post(
        "/api/v1/storage/report",
        content=json.dumps(raw),
        headers={"Authorization": f"Bearer {JOIN_TOKEN}", "Content-Type": "application/json"},
    )
    assert r.status_code == 204


def test_container_caps_are_422(client, storage_report):
    def post(report) -> int:
        return client.post(
            "/api/v1/storage/report",
            content=report,
            headers={"Authorization": f"Bearer {JOIN_TOKEN}", "Content-Type": "application/json"},
        ).status_code

    base = json.loads(storage_report(now=H0).model_dump_json())
    many = [
        {"id": f"{i:064x}", "name": f"c{i}", "image": "x", "state": "running"}
        for i in range(MAX_CONTAINERS + 1)
    ]
    assert post(json.dumps({**base, "containers": many})) == 422
    port = {"host_ip": "0.0.0.0", "host_port": 1, "container_port": 1, "protocol": "tcp"}
    fat = [{**c, "ports": [port] * 200} for c in many[:11]]
    assert sum(len(c["ports"]) for c in fat) > MAX_PORTS
    assert post(json.dumps({**base, "containers": fat})) == 422
    assert post(json.dumps({**base, "containers": many[:3]})) == 204
