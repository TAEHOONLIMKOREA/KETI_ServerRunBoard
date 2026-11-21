"""서버별 포트 현황 (P2-4): 표 만들기(ports.py), 소유자, GPU 노드의 스냅숏 보관, 노드 상세·개요, GET /api/v1/ports 와 권한.

GPU 보고는 가짜 GPU 노드(fake_report)에 포트를 얹고, 스토리지 보고는 storage_report 에 컨테이너·듣는 포트를 얹는다.
"""

import pytest
from fastapi.testclient import TestClient

from runboard_common.schemas import ContainerBrief, ListenPort, PortBinding, ReportError
from runboard_server.config import OwnerRules
from runboard_server.core.owner import OwnerResolver
from runboard_server.main import create_app
from runboard_server.ports import PortSnapshot, addr_key, port_count, port_rows, scope_of

T0 = 1_760_600_000.0
JOIN = "join-token"


def brief(name: str, state: str = "running", ports=(), **kw) -> ContainerBrief:
    return ContainerBrief(
        id=kw.pop("id", (name.encode().hex() * 64)[:64]),
        name=name,
        image=kw.pop("image", f"{name}:1"),
        state=state,
        ports=[
            PortBinding(host_ip=a, host_port=h, container_port=c, protocol=p)
            for a, h, c, p in ports
        ],
        **kw,
    )


def listen(address: str, port: int, protocol: str = "tcp", **kw) -> ListenPort:
    return ListenPort(address=address, port=port, protocol=protocol, **kw)


def snapshot(containers=None, ports=None, errors=()) -> PortSnapshot:
    return PortSnapshot(
        containers=None if containers is None else tuple(containers),
        listen=None if ports is None else tuple(ports),
        errors=tuple(errors),
        read_ts=T0,
    )


@pytest.fixture
def resolver(registry):
    return OwnerResolver(OwnerRules(), registry)


# ---------------------------------------------------------------------- 표 (순수 함수)


def test_scope_and_address_keys():
    assert [
        scope_of(a) for a in ("0.0.0.0", "::", "10.0.3.54", "127.0.0.1", "127.0.0.53", "::1")
    ] == [
        "external",
        "external",
        "external",
        "local",
        "local",
        "local",
    ]
    assert scope_of("::ffff:127.0.0.1") == "local", "IPv4 대응 주소의 루프백"
    assert addr_key("0.0.0.0") == addr_key("::") == "*"
    assert addr_key("127.0.0.1") == addr_key("::1") == "local"
    assert addr_key("10.0.3.54") == "10.0.3.54"


def test_rows_merge_docker_proxy_and_attribute_host_network(resolver):
    exporter = brief("dcgm-exporter", network_mode="host")
    snap = snapshot(
        [
            brief("web", ports=[("0.0.0.0", 8080, 80, "tcp"), ("::", 8080, 80, "tcp")]),
            brief("db", ports=[("127.0.0.1", 5432, 5432, "tcp")]),
            brief("old", "exited", ports=[("0.0.0.0", 8888, 8888, "tcp")]),
            exporter,
        ],
        [
            listen("0.0.0.0", 8080, uid=0, user="root", command="docker-proxy"),
            listen("::", 8080, uid=0, user="root", command="docker-proxy"),
            listen("127.0.0.1", 5432, uid=0, user="root"),
            listen("0.0.0.0", 22, uid=0, user="root", pid=1, command="sshd"),
            listen("::", 9400, uid=0, user="root", pid=7, container_id=exporter.id),
            listen("0.0.0.0", 8890, uid=1002, user="minsu"),
        ],
    )
    rows = port_rows(snap, resolver)
    summary = [(r.port, r.address, r.source, r.container_name, r.stopped) for r in rows]
    assert summary == [
        (22, "0.0.0.0", "host", None, False),
        (5432, "127.0.0.1", "container", "db", False),
        (8080, "0.0.0.0", "container", "web", False),
        (8080, "::", "container", "web", False),
        (8888, "0.0.0.0", "container", "old", True),
        (8890, "0.0.0.0", "host", None, False),
        (9400, "::", "container", "dcgm-exporter", False),
    ], "docker-proxy 가 듣는 포트는 컨테이너 줄 하나다"
    by_port = {r.port: r for r in rows}
    assert by_port[5432].scope == "local" and by_port[8080].scope == "external"
    assert (by_port[9400].container_port, by_port[9400].network_mode) == (9400, "host")
    assert (by_port[8890].owner, by_port[8890].owner_source) == ("minsu", "account")
    assert by_port[22].owner is None and by_port[22].command == "sshd", "root 는 소유자가 아니다"
    assert port_count(rows) == 4, "밖에 연 22·8080·8890·9400 (멈춘 8888 과 로컬 5432 는 빼고)"
    assert port_rows(None, resolver) == []
    assert (
        port_rows(
            snapshot(None, None, [ReportError(scope="node", item="docker", code="ERROR")]), resolver
        )
        == []
    )


def test_container_and_host_owners(resolver):
    snap = snapshot(
        [
            brief("a", ports=[("0.0.0.0", 1, 1, "tcp")], labels={"runboard.owner": "th"}),
            brief("b", ports=[("0.0.0.0", 2, 2, "tcp")], labels={"runboard.launcher": "jihye"}),
            brief("minsu_lab", ports=[("0.0.0.0", 3, 3, "tcp")]),
            brief("vllm-qwen", ports=[("0.0.0.0", 4, 4, "tcp")]),
            brief(
                "minsu_x",
                ports=[("0.0.0.0", 5, 5, "tcp")],
                labels={"runboard.launcher": "root"},
            ),
            brief("stranger_x", ports=[("0.0.0.0", 6, 6, "tcp")]),
        ],
        [listen("127.0.0.1", 11434, uid=998, user="ollama")],
    )
    owners = {r.port: (r.owner, r.owner_source, r.owner_display) for r in port_rows(snap, resolver)}
    assert owners[1] == ("taehoon", "label", "임태훈"), "소유자 라벨, 별칭은 대표 이름으로"
    assert owners[2] == ("jihye", "launcher", "jihye"), "만든 계정"
    assert owners[3] == ("minsu", "container_rule", "김민수"), "컨테이너명 규칙"
    assert owners[4] == (None, "none", None), "공용 서비스 vllm 은 담당자가 없다"
    assert owners[5] == (None, "none", None), "중계를 거친 컨테이너는 이름으로 짐작하지 않는다"
    assert owners[6] == (None, "none", None), "등록되지 않은 사용자"
    assert owners[11434] == ("taehoon", "service", "임태훈"), "ollama 서비스의 실행 계정 → 담당자"


# ---------------------------------------------------------------------- API


@pytest.fixture
def app(config, repo, authorize):
    config.auth.shared_token = JOIN

    class Clock:
        now = T0

    application = create_app(config, repo, start_scheduler=False)
    application.state.engine.clock = lambda: Clock.now
    application.state.clock = Clock
    authorize(application, "admin")
    return application


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def _post(client, path: str, report) -> None:
    r = client.post(
        path,
        content=report.model_dump_json(),
        headers={"Authorization": f"Bearer {JOIN}", "Content-Type": "application/json"},
    )
    assert r.status_code == 204, r.text


GPU_CONTAINERS = [
    brief("web", ports=[("0.0.0.0", 18080, 80, "tcp")], labels={"runboard.owner": "minsu"}),
    brief("old", "exited", ports=[("0.0.0.0", 8888, 8888, "tcp")]),
]
GPU_LISTEN = [
    listen("0.0.0.0", 18080, uid=0, user="root"),
    listen("0.0.0.0", 22, uid=0, user="root"),
    listen("127.0.0.53", 53, "udp", uid=101, user="systemd-resolve"),
]


def test_gpu_node_keeps_the_last_snapshot(client, app, fake_report):
    failure = ReportError(
        scope="node", item="docker", code="ERROR", message="Docker 를 읽지 못했다"
    )
    report = fake_report(now=T0, node="gpu01").model_copy(
        update={"containers": GPU_CONTAINERS, "listen_ports": GPU_LISTEN}
    )
    _post(client, "/api/v1/report", report)
    card = client.get("/api/v1/overview").json()["nodes"][0]
    assert (card["port_count"], card["ports"], card["ports_read_ts"]) == (2, None, T0), (
        "개요에는 수만. 밖에 연 22·18080"
    )
    detail = client.get("/api/v1/nodes/gpu01").json()
    assert [(p["port"], p["source"]) for p in detail["ports"]] == [
        (22, "host"),
        (53, "host"),
        (8888, "container"),
        (18080, "container"),
    ]
    web = next(p for p in detail["ports"] if p["port"] == 18080)
    assert (web["owner"], web["owner_source"], web["container_name"]) == (
        "minsu",
        "label",
        "web",
    ), "DB 에 등록 사용자가 없으면 라벨 값 그대로"

    app.state.clock.now = T0 + 1
    _post(client, "/api/v1/report", fake_report(now=T0 + 1, node="gpu01"))
    detail = client.get("/api/v1/nodes/gpu01").json()
    assert len(detail["ports"]) == 4 and detail["ports_read_ts"] == T0, (
        "새로 읽지 않은 보고는 지난 것을 둔다"
    )

    app.state.clock.now = T0 + 31
    later = fake_report(now=T0 + 31, node="gpu01")
    later = later.model_copy(
        update={"listen_ports": GPU_LISTEN[1:], "errors": [*later.errors, failure]}
    )
    _post(client, "/api/v1/report", later)
    detail = client.get("/api/v1/nodes/gpu01").json()
    assert [p["port"] for p in detail["ports"]] == [22, 53], (
        "Docker 를 못 읽은 스냅숏은 듣는 포트만"
    )
    assert [e["item"] for e in detail["ports_errors"]] == ["docker"]
    assert all(e["item"] != "docker" for e in detail["errors"]), (
        "포트 오류는 GPU 수집 오류가 아니다"
    )
    assert client.get("/api/v1/overview").json()["nodes"][0]["port_count"] == 1


def test_old_gpu_agents_have_no_ports(client, fake_report):
    _post(client, "/api/v1/report", fake_report(now=T0, node="gpu01"))
    card = client.get("/api/v1/overview").json()["nodes"][0]
    assert (card["port_count"], card["ports_read_ts"]) == (None, None)
    assert client.get("/api/v1/nodes/gpu01").json()["ports"] is None
    body = client.get("/api/v1/ports").json()
    assert [(n["key"], n["collected"], n["ports"]) for n in body["nodes"]] == [("gpu01", False, [])]


def test_storage_ports_and_the_ports_api(client, app, fake_report, storage_report):
    gpu = fake_report(now=T0, node="gpu01").model_copy(
        update={"containers": GPU_CONTAINERS, "listen_ports": GPU_LISTEN}
    )
    _post(client, "/api/v1/report", gpu)
    from runboard_common.storage import ContainerReport

    nas = storage_report(
        now=T0,
        node="nas01",
        containers=[
            ContainerReport(
                id="f" * 64,
                name="minio",
                image="minio/minio",
                state="running",
                ports=[PortBinding(host_ip="0.0.0.0", host_port=9000, container_port=9000)],
            )
        ],
        listen_ports=[listen("0.0.0.0", 9000, uid=0, user="root", command="docker-proxy")],
    )
    _post(client, "/api/v1/storage/report", nas)
    card = client.get("/api/v1/storage/overview").json()["nodes"][0]
    assert (card["port_count"], card["ports"]) == (1, None)
    detail = client.get("/api/v1/storage/nodes/nas01").json()
    assert [(p["port"], p["container_name"]) for p in detail["ports"]] == [(9000, "minio")]

    body = client.get("/api/v1/ports").json()
    assert body["generated_ts"] == T0
    assert [(n["kind"], n["key"], n["port_count"], n["collected"]) for n in body["nodes"]] == [
        ("gpu", "gpu01", 2, True),
        ("storage", "nas01", 1, True),
    ], "GPU 노드 다음에 스토리지 노드"


def test_ports_follow_the_server_permissions(client, app, authorize, share, fake_report):
    for name in ("gpu01", "gpu02"):
        report = fake_report(now=T0, node=name).model_copy(
            update={"containers": GPU_CONTAINERS, "listen_ports": GPU_LISTEN}
        )
        _post(client, "/api/v1/report", report)
    authorize(app, "user", id=7, login_id="minsu")
    assert client.get("/api/v1/ports").json()["nodes"] == [], "미배정 노드는 보이지 않는다"
    assert client.get("/api/v1/nodes/gpu01").status_code == 404
    share(app, "gpu", "gpu02", "view")
    nodes = client.get("/api/v1/ports").json()["nodes"]
    assert [n["key"] for n in nodes] == ["gpu02"], "보기 수준이면 포트도 보인다"
    assert len(client.get("/api/v1/nodes/gpu02").json()["ports"]) == 4
    authorize(app, "pending", id=8, login_id="new")
    assert client.get("/api/v1/ports").status_code == 403
