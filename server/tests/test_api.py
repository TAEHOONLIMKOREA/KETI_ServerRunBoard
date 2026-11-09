"""HTTP 경로 끝에서 끝까지: 인증 → ingest → overview/users/workloads, tick 으로 오프라인 전이, 빌드된 프론트 서빙."""

import pytest
from fastapi.testclient import TestClient

from runboard_agent.collector.fake import CHURN_ALIVE_S, CHURN_PERIOD_S
from runboard_common.schemas import GpuReport, NodeInfo, NodeReport, ProcessReport
from runboard_server.api.auth import verify_node_token
from runboard_server.core.engine import UNKNOWN_USER
from runboard_server.main import create_app

T0 = 1_760_600_000.0
BASE = float((int(T0) // CHURN_PERIOD_S) * CHURN_PERIOD_S)


@pytest.fixture
def app(config, registry, authorize):
    class Clock:
        now = BASE + 5

    application = create_app(config, start_scheduler=False, use_db=False, registry=registry)
    application.state.engine.clock = lambda: Clock.now
    application.state.clock = Clock
    authorize(application, "admin")  # 조회·관리 API 는 로그인이 필요하다
    return application


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def post(client, report, token="dev-token-fake01"):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/api/v1/report", content=report.model_dump_json(), headers=headers)


def test_auth(client, fake_report):
    report = fake_report(now=BASE + 5)
    assert post(client, report, token=None).status_code == 401
    assert post(client, report, token="wrong").status_code == 401
    assert post(client, report).status_code == 204
    gpu01 = fake_report(now=BASE + 5, node="gpu01")
    assert post(client, gpu01, token="dev-token-gpu01").status_code == 204, "sha256 토큰"
    assert post(client, gpu01, token="dev-token-fake01").status_code == 401, "다른 노드 토큰"


def test_non_ascii_token_is_401(client, app, fake_report):
    """Starlette 는 헤더 값을 latin-1 로 읽으므로 ASCII 가 아닌 토큰이 ASCII 가 아닌 문자열로 온다.

    문자열끼리 hmac.compare_digest 로 비교하면 TypeError 라 500 이었다.
    """
    auth = app.state.config.auth
    auth.shared_token = "join-token"
    for node in ("fake01", "gpu01", "other"):  # 평문 노드 토큰, sha256 노드 토큰, 등록 토큰
        assert verify_node_token(auth, node, "토큰") is False
    headers = {"Content-Type": "application/json", "Authorization": "Bearer 토큰".encode()}
    report = fake_report(now=BASE + 5).model_dump_json()
    assert client.post("/api/v1/report", content=report, headers=headers).status_code == 401


def test_invalid_report_is_422(client):
    r = client.post(
        "/api/v1/report",
        json={"node": {"name": "bad name"}},
        headers={"Authorization": "Bearer dev-token-fake01"},
    )
    assert r.status_code == 422


def test_nan_and_infinity_are_422(client, app, fake_report):
    """JSON 의 NaN·Infinity 는 스키마를 지나지만 받지 않는다 (스토리지 보고와 같다)."""
    text = fake_report(now=BASE + 5).model_dump_json()
    headers = {"Authorization": "Bearer dev-token-fake01", "Content-Type": "application/json"}
    for old, new in (
        (f'"measured_ts":{BASE + 5}', '"measured_ts":NaN'),
        ('"power_w":247.2', '"power_w":Infinity'),
    ):
        assert old in text
        r = client.post("/api/v1/report", content=text.replace(old, new), headers=headers)
        assert (r.status_code, r.json()["detail"]) == (422, "숫자 값에 NaN·Infinity 는 쓸 수 없다")
    assert client.get("/api/v1/overview").json()["nodes"] == [], "아무것도 받지 않았다"

    report = fake_report(now=BASE + 5)
    report.node.measured_ts = float("nan")
    app.state.engine.ingest(report, received_ts=BASE + 6)  # API 를 거치지 않아도
    node = app.state.engine.state.nodes["fake01"]
    assert (node.ts, node.clock_skew_flag) == (BASE + 6, True), (
        "비교가 안 되는 측정 시각은 시계 오차로 보고 수신 시각을 쓴다"
    )


def test_overview_reflects_types_owners_and_axes(client, fake_report):
    assert post(client, fake_report(now=BASE + 5)).status_code == 204
    body = client.get("/api/v1/overview").json()
    assert body["summary"] == {
        "nodes": 1,
        "nodes_offline": 0,
        "gpus": 8,
        "gpus_free": 1,
        "gpus_unknown_owner": 1,
        "workloads": 6,
    }
    node = body["nodes"][0]
    assert node["key"] == "fake01" and node["hostname"] == "fake01"
    assert node["display_name"] == "Server_1" and node["conn_status"] == "online"
    gpus = {g["index"]: g for g in node["gpus"]}

    ddp = gpus[0]["workloads"][0]
    assert ddp["type"] == "container" and ddp["owner"] == "taehoon"
    assert ddp["owner_display"] == "임태훈" and ddp["owner_source"] == "label"
    assert ddp["owner_slot"] == 0, "users 목록 순서가 색 번호"
    assert ddp["gpu_count"] == 2 and ddp["name"] == "seg-train"
    assert gpus[1]["workloads"][0]["workload_id"] == ddp["workload_id"], "GPU 0,1 은 같은 작업"

    assert gpus[2]["workloads"][0]["owner"] == "minsu"
    assert gpus[2]["activity"] == "low" and "낮은 활동" in gpus[2]["badges"]

    ollama = gpus[3]
    assert ollama["occupancy"] == "service" and ollama["color"] == "blue"
    assert ollama["workloads"][0]["type"] == "shared_service"
    assert ollama["workloads"][0]["util_sm"] is None, "수집 불가는 null"
    assert ollama["health"] == "collect_error" and "수집 오류" in ollama["badges"]

    jihye = gpus[5]
    assert len(jihye["workloads"]) == 1 and jihye["workloads"][0]["pids"] == [5100, 5101]
    assert jihye["color"] == "red"

    unknown = gpus[6]["workloads"][0]
    assert unknown["owner"] is None and unknown["owner_source"] == "none"
    assert unknown["owner_slot"] is None
    assert "미확인 소유자" in gpus[6]["badges"]

    assert gpus[7]["occupancy"] == "free" and gpus[7]["color"] == "green"
    assert gpus[7]["workloads"] == []


def test_users_and_workloads_endpoints(client, fake_report):
    post(client, fake_report(now=BASE + 5))
    users = {u["username"]: u for u in client.get("/api/v1/users").json()["users"]}
    assert users["taehoon"]["display_name"] == "임태훈"
    assert users["taehoon"]["workloads"] == 3, "DDP, churn(eval.py), ollama 담당"
    assert users["taehoon"]["gpus"] == 4
    assert users["jihye"]["gpus"] == 1 and users["jihye"]["workloads"] == 1
    assert users[None]["display_name"] == "미확인" and users[None]["workloads"] == 1
    assert users["minsu"]["registered"] is True
    assert users["minsu"]["color_slot"] == 1 and users[None]["color_slot"] is None

    detail = client.get(f"/api/v1/users/{UNKNOWN_USER}").json()
    assert [w["name"] for w in detail["workloads"]] == ["stoic_lovelace"]
    r = client.get("/api/v1/users/nobody")
    assert (r.status_code, r.json()["detail"]) == (404, "사용자가 없다: nobody")

    wls = client.get("/api/v1/workloads", params={"owner": "taehoon", "type": "container"}).json()
    assert [w["name"] for w in wls["workloads"]] == ["seg-train"]
    one = client.get(f"/api/v1/workloads/{wls['workloads'][0]['id']}").json()
    assert one["gpu_indexes"] == [0, 1] and len(one["sessions"]) == 2
    r = client.get("/api/v1/workloads/nope")
    assert (r.status_code, r.json()["detail"]) == (404, "작업이 없다: nope")
    assert client.get("/api/v1/nodes/fake01").json()["gpu_count"] == 8
    r = client.get("/api/v1/nodes/none")
    assert (r.status_code, r.json()["detail"]) == (404, "노드가 없다: none"), "웹이 그대로 보인다"
    assert client.get("/api/v1/healthz").json()["nodes"] == 1


def test_tick_marks_offline_and_return_resumes(client, app, fake_report):
    clock = app.state.clock
    engine = app.state.engine
    post(client, fake_report(now=BASE + 5))

    clock.now = BASE + 25
    engine.tick()
    node = client.get("/api/v1/overview").json()["nodes"][0]
    assert node["conn_status"] == "delayed" and "지연" in node["gpus"][0]["badges"]

    clock.now = BASE + 40
    engine.tick()
    body = client.get("/api/v1/overview").json()
    node = body["nodes"][0]
    assert body["summary"]["nodes_offline"] == 1
    assert node["conn_status"] == "offline"
    assert node["gpus"][0]["color"] == "gray"
    assert "미확인" in node["gpus"][0]["badges"] and "수집 불가" not in node["gpus"][0]["badges"]
    assert node["gpus"][0]["workloads"][0]["status"] == "unknown"

    clock.now = BASE + CHURN_PERIOD_S + 5
    post(client, fake_report(now=clock.now))
    node = client.get("/api/v1/overview").json()["nodes"][0]
    assert node["conn_status"] == "online"
    assert node["gpus"][0]["workloads"][0]["status"] == "active"


def test_gpu_shows_sessions_another_node_holds(client, app, fake_report):
    """식별자만 바뀐 같은 호스트(node_id 를 새로 줌). 프로세스 하나에 열린 세션은 하나라 옛 노드가 보고 중인
    동안 새 노드에는 세션이 없다. 그래도 같은 GPU 이므로 옛 노드의 작업을 보이고 빈 GPU 로 세지 않는다.

    새 노드가 이어받은 뒤의 옛 노드도 같다. 끊긴 옛 노드의 미확인 세션은 새 노드의 GPU 에 보이지 않는다.
    """
    clock = app.state.clock
    engine = app.state.engine

    def send(now: float, node_id: str | None = None) -> None:
        clock.now = now
        report = fake_report(now=now)
        report.node.node_id = node_id
        assert post(client, report).status_code == 204

    def view(key: str) -> dict:
        return client.get(f"/api/v1/nodes/{key}").json()

    def shown(node: dict) -> list[tuple[str, list[str]]]:
        return [(g["occupancy"], [w["workload_id"] for w in g["workloads"]]) for g in node["gpus"]]

    send(BASE + 5)
    send(BASE + 6, node_id="id-b")
    old, new = view("fake01"), view("id-b")
    assert engine.tracker.open_sessions("id-b") == [], "옛 노드가 아직 보고 중이다"
    assert shown(new) == shown(old) and new["free_gpu_count"] == old["free_gpu_count"] == 1

    clock.now = BASE + 40
    engine.tick()  # fake01 비활성화: 세션 미확인
    send(BASE + CHURN_ALIVE_S + 5, node_id="id-b")  # churn 은 끝났다. 나머지 7개를 이어받는다
    old, new = view("fake01"), view("id-b")
    assert old["conn_status"] == "offline" and len(engine.tracker.open_sessions("id-b")) == 7
    for i in (0, 1, 2, 3, 5, 6):  # 옛 노드도 지금 도는 작업을 보인다
        assert shown(old)[i] == shown(new)[i] and shown(new)[i][1]
    assert shown(new)[4] == ("free", []), "옛 노드의 미확인 churn 세션은 새 노드에 보이지 않는다"
    assert shown(old)[4][0] == "occupied" and "미확인" in old["gpus"][4]["badges"]
    assert (old["free_gpu_count"], new["free_gpu_count"]) == (1, 2)


def test_clock_skew_uses_received_time(client, app, fake_report):
    clock = app.state.clock
    clock.now = BASE + 5
    post(client, fake_report(now=BASE + 5 - 600))
    node = client.get("/api/v1/overview").json()["nodes"][0]
    assert node["clock_skew_flag"] is True and node["clock_skew_s"] == pytest.approx(600)
    assert node["conn_status"] == "online", "연결 판정은 수신 시각 기준"


def test_idle_node_declared_interval_extends_thresholds(client, app, fake_report):
    """유휴 노드는 30초마다 보고한다고 적어 보내므로, 그 주기만큼 지연·끊김 판정이 늦춰진다."""
    clock = app.state.clock
    engine = app.state.engine
    report = fake_report(now=BASE + 5)
    report.node.report_interval_s = 30.0
    assert post(client, report).status_code == 204
    assert client.get("/api/v1/nodes/fake01").json()["report_interval_s"] == 30.0

    def status_at(now: float) -> str:
        clock.now = now
        engine.tick()
        return client.get("/api/v1/nodes/fake01").json()["conn_status"]

    assert status_at(BASE + 40) == "online", "30초 주기 + 지연 15초 전"
    assert status_at(BASE + 55) == "delayed"
    assert status_at(BASE + 70) == "offline"


def test_nodes_join_with_shared_token_and_keep_sequential_names(client, app, fake_report):
    """등록 토큰으로 보고하면 미리 등록하지 않은 노드도 참여한다. 처음 본 순서대로 Server_n 을 받고,
    node_id 가 같으면 호스트명이 바뀌어도 같은 노드, node_id 가 없으면 호스트명이 식별자다."""
    app.state.config.auth.shared_token = "join-token"
    a = fake_report(now=BASE + 5, node="hostA")
    a.node.node_id = "id-A"
    b = fake_report(now=BASE + 5, node="hostB", gpu_count=2)
    b.node.node_id = "id-B"
    assert post(client, a, token="join-token").status_code == 204
    assert post(client, b, token="join-token").status_code == 204
    assert post(client, b, token="wrong").status_code == 401
    nodes = {n["key"]: n for n in client.get("/api/v1/overview").json()["nodes"]}
    assert nodes["id-A"]["display_name"] == "Server_1" and nodes["id-A"]["hostname"] == "hostA"
    assert nodes["id-B"]["display_name"] == "Server_2" and nodes["id-B"]["node_id"] == "id-B"

    renamed = fake_report(now=BASE + 6, node="hostA-renamed")
    renamed.node.node_id = "id-A"
    post(client, renamed, token="join-token")
    body = client.get("/api/v1/overview").json()
    assert body["summary"]["nodes"] == 2, "호스트명이 바뀌어도 같은 노드"
    assert client.get("/api/v1/nodes/id-A").json()["hostname"] == "hostA-renamed"

    post(client, fake_report(now=BASE + 6, node="hostC", gpu_count=1), token="join-token")
    assert client.get("/api/v1/nodes/hostC").json()["display_name"] == "Server_3"
    names = [n["display_name"] for n in client.get("/api/v1/overview").json()["nodes"]]
    assert names == ["Server_1", "Server_2", "Server_3"], "순번 순으로 나온다"
    wl = client.get("/api/v1/workloads", params={"node": "id-A"}).json()["workloads"]
    assert wl and wl[0]["node_display"] == "Server_1"
    gpu0 = client.get("/api/v1/nodes/id-A").json()["gpus"][0]
    assert gpu0["workloads"] and gpu0["occupancy"] == "occupied", (
        "node_id 로 등록된 노드도 GPU 행에 작업이 보인다"
    )


def test_admin_reads_registry_but_needs_db_to_write(client):
    users = client.get("/api/v1/admin/users").json()
    assert [u["username"] for u in users] == ["taehoon", "minsu", "jihye"]
    r = client.post("/api/v1/admin/users", json={"username": "newbie"})
    assert r.status_code == 503


def test_ignored_commands_do_not_occupy_a_gpu(client):
    """owner.ignore_commands(기본 Xorg)의 프로세스는 보고에서 빠진다. 그것만 있는 GPU 는 빈 GPU 다."""
    xorg = ProcessReport(
        pid=1558,
        type="G",
        mem_used_mb=4,
        exec_username="gdm",
        exec_uid=128,
        cmdline="/usr/lib/xorg/Xorg vt1 -displayfd 3 -auth /run/user/128/gdm/Xauthority",
    )
    train = ProcessReport(
        pid=4242,
        pgid=4242,
        mem_used_mb=20_000,
        util_sm=80,
        exec_username="minsu",
        exec_uid=1002,
        cmdline="python train.py --epochs 3",
    )

    def gpu(index: int, procs: list[ProcessReport]) -> GpuReport:
        used = sum(p.mem_used_mb or 0 for p in procs)
        return GpuReport(
            index=index,
            uuid=f"GPU-x{index}",
            name="RTX A6000",
            mem_total_mb=49_140,
            mem_used_mb=used,
            processes=procs,
        )

    report = NodeReport(
        node=NodeInfo(name="fake01", boot_id="boot-1", agent_version="test", measured_ts=BASE + 5),
        gpus=[gpu(0, [xorg]), gpu(1, [xorg, train])],
    )
    assert post(client, report).status_code == 204
    gpus = client.get("/api/v1/nodes").json()[0]["gpus"]
    assert (gpus[0]["occupancy"], gpus[0]["workloads"]) == ("free", [])
    assert gpus[1]["occupancy"] == "occupied"
    assert [w["name"] for w in gpus[1]["workloads"]] == ["train.py"]
    names = [w["name"] for w in client.get("/api/v1/workloads").json()["workloads"]]
    assert names == ["train.py"], "Xorg 는 작업이 되지 않는다"


def test_web_dist_serves_files_and_the_app_and_odd_paths_are_404(config, registry, tmp_path):
    """빌드된 프론트: 있는 파일은 그대로, 나머지 경로는 index.html (화면 라우팅). api/ 는 404.

    파일 이름이 될 수 없는 경로(NUL, 너무 긴 이름)는 500 이 아니라 404 이고 보안 헤더도 붙는다.
    """
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<p>app</p>")
    (dist / "robots.txt").write_text("User-agent: *")
    (tmp_path / "secret.txt").write_text("secret")
    config.server.web_dist = str(dist)
    app = create_app(config, start_scheduler=False, use_db=False, registry=registry)
    with TestClient(app) as c:
        assert c.get("/").text == c.get("/gpus/fake01").text == "<p>app</p>"
        assert c.get("/robots.txt").text == "User-agent: *"
        assert c.get("/..%2fsecret.txt").text == "<p>app</p>", "dist 밖의 파일은 내지 않는다"
        assert c.get("/api/v1/nope").status_code == 404
        for path in ("/%00", "/manual%00.html", "/" + "a" * 300):
            r = c.get(path)
            assert (r.status_code, r.headers["x-frame-options"]) == (404, "DENY"), path
