"""서버별 권한 (access.py): 그룹·구성원·그룹의 서버, 조회 API 의 범위, 처음 뜰 때의 '전체' 그룹, 관리 API 의 규칙,
승인할 때의 그룹, 노드 삭제, 내 정보, 사용자와 로그인 계정의 연결. 터미널의 권한 검사는 test_terminal 에 있다.

노드와 그룹은 이렇게 둔다 (app 픽스처).

    GPU 노드 fake01·fake02·fake03, 스토리지 노드 nas01·nas02
    '전체'  : fake02 보기, nas02 사용
    비전팀  : 구성원 alice. fake01 사용, nas01 보기
    음성팀  : 구성원 bob. fake02 사용
    fake03  : 미배정 (관리자만 본다)
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from runboard_server.access import (
    EVERYTHING,
    NOTHING,
    AccessControl,
    GroupEntry,
    GroupNode,
)
from runboard_server.accounts import Account, hash_password
from runboard_server.db.models import GroupNodeRow
from runboard_server.db.repo import Repository
from runboard_server.main import create_app

T0 = 1_760_600_000.0
NOW = T0 + 5


def make_account(repo, login_id: str, role: str = "user") -> Account:
    return repo.create_account(
        login_id=login_id,
        password_hash=hash_password("password1"),
        name=login_id.capitalize(),
        affiliation="KETI",
        email=None,
        role=role,
        created_ts=T0,
        approved_ts=None if role == "pending" else T0,
        approved_by=None,
    )


class World:
    """앱과 계정. as_(이름) 으로 그 계정으로 로그인한 것처럼 한다."""

    def __init__(self, app, client, repo, authorize) -> None:
        self.app = app
        self.client = client
        self.repo = repo
        self._authorize = authorize
        self.accounts: dict[str, Account] = {}

    def add(self, login_id: str, role: str = "user") -> Account:
        self.accounts[login_id] = make_account(self.repo, login_id, role)
        return self.accounts[login_id]

    def as_(self, login_id: str) -> TestClient:
        a = self.accounts[login_id]
        self._authorize(self.app, a.role, id=a.id, login_id=a.login_id, name=a.name)
        return self.client

    def group(self, name: str, members: list[str], nodes: list[tuple[str, str, str]]) -> int:
        c = self.as_("boss")
        r = c.post("/api/v1/admin/groups", json={"name": name})
        assert r.status_code == 201, r.text
        gid = r.json()["id"]
        ids = [self.accounts[m].id for m in members]
        assert (
            c.put(f"/api/v1/admin/groups/{gid}/members", json={"account_ids": ids}).status_code
            == 200
        )
        self.set_nodes(gid, nodes)
        return gid

    def set_nodes(self, gid: int, nodes: list[tuple[str, str, str]]) -> dict:
        body = {"nodes": [{"kind": k, "key": key, "level": lv} for k, key, lv in nodes]}
        r = self.as_("boss").put(f"/api/v1/admin/groups/{gid}/nodes", json=body)
        assert r.status_code == 200, r.text
        return r.json()

    def builtin(self) -> dict:
        groups = self.as_("boss").get("/api/v1/admin/groups").json()
        return next(g for g in groups if g["builtin"])


@pytest.fixture
def world(config, repo, fake_report, storage_report, authorize):
    app = create_app(config, repo, start_scheduler=False)
    app.state.engine.clock = lambda: NOW
    for node in ("fake01", "fake02", "fake03"):
        app.state.engine.ingest(fake_report(now=T0, node=node))
    for node in ("nas01", "nas02"):
        app.state.storage.ingest(storage_report(now=T0, node=node))
    with TestClient(app) as client:
        w = World(app, client, repo, authorize)
        w.add("boss", "admin")
        w.add("alice")
        w.add("bob")
        w.add("carol")
        w.add("dave", "pending")
        w.set_nodes(w.builtin()["id"], [("gpu", "fake02", "view"), ("storage", "nas02", "use")])
        w.group("비전팀", ["alice"], [("gpu", "fake01", "use"), ("storage", "nas01", "view")])
        w.group("음성팀", ["bob"], [("gpu", "fake02", "use")])
        yield w


# ---------------------------------------------------------------------- 사본 (순수)


def _account(role: str, account_id: int = 7) -> Account:
    return Account(
        id=account_id,
        login_id="x",
        name="x",
        affiliation="x",
        email=None,
        role=role,
        created_ts=T0,
        approved_ts=None,
        approved_by=None,
        last_login_ts=None,
    )


def test_scope_merges_levels_and_roles():
    access = AccessControl(
        [
            GroupEntry(
                id=2,
                name="b팀",
                created_ts=T0,
                member_ids=[7],
                nodes=[GroupNode(kind="gpu", key="n1", level="use")],
            ),
            GroupEntry(
                id=1,
                name="전체",
                builtin=True,
                created_ts=T0,
                nodes=[
                    GroupNode(kind="gpu", key="n1", level="view"),
                    GroupNode(kind="storage", key="n1", level="view"),
                ],
            ),
            GroupEntry(id=3, name="A팀", created_ts=T0, member_ids=[8]),
        ]
    )
    assert [g.name for g in access.groups] == ["전체", "A팀", "b팀"], "'전체' 먼저, 이름 순"
    mine = access.scope(_account("user", 7))
    assert (mine.level("gpu", "n1"), mine.level("storage", "n1")) == ("use", "view"), "높은 수준"
    assert not mine.sees("gpu", "n2") and not mine.uses("storage", "n1")
    other = access.scope(_account("user", 9))
    assert other.level("gpu", "n1") == "view", "그룹이 없으면 '전체' 그룹만"
    assert access.scope(_account("admin")) is EVERYTHING and EVERYTHING.uses("gpu", "anything")
    assert access.scope(_account("pending")) is NOTHING and not NOTHING.sees("gpu", "n1")
    assert [(g.name, g.level) for g in access.node_groups("gpu", "n1")] == [
        ("전체", "view"),
        ("b팀", "use"),
    ]
    assert access.node_groups("gpu", "n2") == []
    assert access.unassigned([("gpu", "n1"), ("gpu", "n2"), ("storage", "n1")]) == 1
    assert [g.id for g in access.groups_of(7)] == [2] and access.groups_of(1) == []


# ---------------------------------------------------------------------- 조회 범위


GPU_SEEN = {
    "boss": {"fake01": "use", "fake02": "use", "fake03": "use"},
    "alice": {"fake01": "use", "fake02": "view"},
    "bob": {"fake02": "use"},
    "carol": {"fake02": "view"},
}
STORAGE_SEEN = {
    "boss": {"nas01": "use", "nas02": "use"},
    "alice": {"nas01": "view", "nas02": "use"},
    "bob": {"nas02": "use"},
    "carol": {"nas02": "use"},
}


@pytest.mark.parametrize("who", ["boss", "alice", "bob", "carol"])
def test_dashboards_show_only_visible_nodes_and_count_only_them(world, who):
    c = world.as_(who)
    overview = c.get("/api/v1/overview").json()
    assert {n["key"]: n["access"] for n in overview["nodes"]} == GPU_SEEN[who]
    s = overview["summary"]
    nodes = overview["nodes"]
    assert (s["nodes"], s["gpus"], s["gpus_free"]) == (
        len(nodes),
        sum(n["gpu_count"] for n in nodes),
        sum(n["free_gpu_count"] for n in nodes),
    )
    workloads = c.get("/api/v1/workloads").json()["workloads"]
    assert {w["node"] for w in workloads} <= set(GPU_SEEN[who])
    assert s["workloads"] == len(workloads) > 0
    assert [n["key"] for n in c.get("/api/v1/nodes").json()] == list(GPU_SEEN[who])

    storage = c.get("/api/v1/storage/overview").json()
    assert {n["key"]: n["access"] for n in storage["nodes"]} == STORAGE_SEEN[who]
    assert storage["summary"]["nodes"] == len(STORAGE_SEEN[who])
    assert storage["summary"]["size_bytes"] == sum(n["size_bytes"] for n in storage["nodes"])

    users = c.get("/api/v1/users").json()["users"]
    assert sum(u["workloads"] for u in users) == len(workloads), "보이는 노드의 작업만 센다"
    assert {n for u in users for n in u["nodes"]} <= {n["display_name"] for n in nodes}


def _answer(c, path: str, key: str) -> tuple[int, str]:
    r = c.get(path)
    return r.status_code, r.json().get("detail", "").replace(key, "<key>")


def test_hidden_nodes_answer_exactly_like_missing_ones(world):
    boss = world.as_("boss")
    hidden_gpu = boss.get("/api/v1/nodes/fake01").json()["gpus"][0]["uuid"]
    hidden_workload = next(
        w["id"] for w in boss.get("/api/v1/workloads").json()["workloads"] if w["node"] == "fake01"
    )
    pairs = [
        ("/api/v1/nodes/{}", "fake01", "nope"),
        ("/api/v1/nodes/{}/history", "fake01", "nope"),
        ("/api/v1/gpus/{}/history", hidden_gpu, "GPU-nope"),
        ("/api/v1/workloads/{}", hidden_workload, "0" * 32),
        ("/api/v1/storage/nodes/{}", "nas01", "nope"),
        ("/api/v1/storage/nodes/{}/history", "nas01", "nope"),
        ("/api/v1/terminal/gpu/{}", "fake01", "nope"),
        ("/api/v1/terminal/storage/{}", "nas01", "nope"),
    ]
    c = world.as_("carol")
    for path, hidden, missing in pairs:
        got = _answer(c, path.format(hidden), hidden)
        assert got[0] == 404, path
        assert got == _answer(c, path.format(missing), missing), path
    assert c.get("/api/v1/workloads?node=fake01").json()["workloads"] == []

    alice = world.as_("alice")
    assert alice.get("/api/v1/nodes/fake01").status_code == 200
    assert alice.get(f"/api/v1/gpus/{hidden_gpu}/history").status_code == 200
    assert alice.get(f"/api/v1/workloads/{hidden_workload}").status_code == 200
    assert alice.get("/api/v1/nodes/fake03").status_code == 404, "미배정은 관리자만"
    assert world.as_("boss").get("/api/v1/nodes/fake03").json()["access"] == "use"


def test_pending_accounts_see_nothing(world):
    c = world.as_("dave")
    for path in ("/api/v1/overview", "/api/v1/storage/overview", "/api/v1/users"):
        assert c.get(path).status_code == 403


def test_user_view_counts_only_visible_workloads(world):
    boss = world.as_("boss")
    unknown_all = boss.get("/api/v1/users/_unknown").json()
    carol = world.as_("carol").get("/api/v1/users/_unknown").json()
    assert {w["node"] for w in carol["workloads"]} <= {"fake02"}
    assert carol["user"]["workloads"] == len(carol["workloads"]) < unknown_all["user"]["workloads"]


# ---------------------------------------------------------------------- 전환 ('전체' 그룹)


def test_first_start_puts_existing_nodes_in_the_builtin_group_once(
    config, repo, fake_report, storage_report, authorize
):
    """그룹이 하나도 없던 DB(이 기능 전의 DB)는 그때 있던 노드를 모두 '전체' 그룹에 넣어 화면이 전과 같다."""
    old = create_app(config, repo, start_scheduler=False)
    old.state.engine.ingest(fake_report(now=T0, node="fake01"))
    old.state.storage.ingest(storage_report(now=T0, node="nas01"))
    with repo.engine.begin() as conn:  # 이 기능 전의 DB: 그룹 표가 비어 있다
        conn.execute(text("TRUNCATE groups CASCADE"))

    app = create_app(config, Repository(repo.db_url), start_scheduler=False)
    user = make_account(repo, "user1")
    authorize(app, "user", id=user.id)
    with TestClient(app) as c:
        assert [n["key"] for n in c.get("/api/v1/overview").json()["nodes"]] == ["fake01"]
        assert [n["key"] for n in c.get("/api/v1/storage/overview").json()["nodes"]] == ["nas01"]
        assert c.get("/api/v1/nodes/fake01").json()["access"] == "use"
        app.state.engine.ingest(fake_report(now=T0 + 1, node="fake02"))
        assert c.get("/api/v1/nodes/fake02").status_code == 404, (
            "올린 뒤에 처음 보고한 노드는 미배정"
        )

    again = create_app(config, Repository(repo.db_url), start_scheduler=False)
    builtin = [g for g in again.state.access.groups if g.builtin]
    assert len(builtin) == 1 and [(n.kind, n.key) for n in builtin[0].nodes] == [
        ("gpu", "fake01"),
        ("storage", "nas01"),
    ], "다시 켜도 다시 넣지 않는다"


def test_fresh_db_starts_with_an_empty_builtin_group(config, repo):
    app = create_app(config, repo, start_scheduler=False)
    assert [(g.name, g.builtin, g.nodes) for g in app.state.access.groups] == [("전체", True, [])]


# ---------------------------------------------------------------------- 관리 API


def test_group_api_rules(world):
    c = world.as_("boss")
    builtin = world.builtin()
    vision = next(g for g in c.get("/api/v1/admin/groups").json() if g["name"] == "비전팀")
    assert vision["member_ids"] == [world.accounts["alice"].id]
    assert vision["nodes"] == [
        {"kind": "gpu", "key": "fake01", "level": "use"},
        {"kind": "storage", "key": "nas01", "level": "view"},
    ]
    assert [g["name"] for g in c.get("/api/v1/admin/groups").json()] == ["전체", "비전팀", "음성팀"]

    def detail(r) -> tuple[int, str]:
        body = r.json()["detail"]
        return r.status_code, body if isinstance(body, str) else body[0]["msg"]

    assert detail(c.post("/api/v1/admin/groups", json={"name": " 비전팀 "})) == (
        409,
        "같은 이름의 그룹이 이미 있다: 비전팀",
    )
    assert c.post("/api/v1/admin/groups", json={"name": "전체"}).status_code == 409
    assert c.post("/api/v1/admin/groups", json={"name": "  "}).status_code == 422
    assert c.post("/api/v1/admin/groups", json={"name": "탭\t팀"}).status_code == 422
    r = c.put(f"/api/v1/admin/groups/{builtin['id']}", json={"name": "모두", "note": "메모"})
    assert detail(r) == (409, "'전체' 그룹의 이름은 바꿀 수 없다")
    r = c.put(f"/api/v1/admin/groups/{builtin['id']}", json={"name": "전체", "note": " 메모 "})
    assert (r.status_code, r.json()["note"]) == (200, "메모")
    assert detail(c.delete(f"/api/v1/admin/groups/{builtin['id']}")) == (
        409,
        "'전체' 그룹은 지울 수 없다",
    )
    r = c.put(f"/api/v1/admin/groups/{builtin['id']}/members", json={"account_ids": [1]})
    assert r.status_code == 409
    gid = vision["id"]
    r = c.put(f"/api/v1/admin/groups/{gid}/members", json={"account_ids": [999]})
    assert detail(r) == (422, "없는 계정이다: 999")
    body = {"nodes": [{"kind": "gpu", "key": "nope", "level": "use"}]}
    assert detail(c.put(f"/api/v1/admin/groups/{gid}/nodes", json=body)) == (
        422,
        "노드가 없다: nope",
    )
    body = {"nodes": [{"kind": "storage", "key": "fake01", "level": "use"}]}
    assert c.put(f"/api/v1/admin/groups/{gid}/nodes", json=body).status_code == 422, "종류가 다르다"
    dup = {"nodes": [{"kind": "gpu", "key": "fake01"}, {"kind": "gpu", "key": "fake01"}]}
    assert c.put(f"/api/v1/admin/groups/{gid}/nodes", json=dup).status_code == 422
    bad = {"nodes": [{"kind": "gpu", "key": "fake01", "level": "admin"}]}
    assert c.put(f"/api/v1/admin/groups/{gid}/nodes", json=bad).status_code == 422
    assert c.put("/api/v1/admin/groups/999/nodes", json={"nodes": []}).status_code == 404
    assert c.delete("/api/v1/admin/groups/999").status_code == 404

    r = c.put(f"/api/v1/admin/groups/{gid}", json={"name": "비전·AI팀", "note": None})
    assert (r.status_code, r.json()["name"]) == (200, "비전·AI팀")
    nodes = {n["key"]: n["groups"] for n in c.get("/api/v1/admin/nodes").json()}
    assert nodes["fake01"] == [{"id": gid, "name": "비전·AI팀", "level": "use"}]
    assert [(g["name"], g["level"]) for g in nodes["fake02"]] == [
        ("전체", "view"),
        ("음성팀", "use"),
    ]
    assert nodes["fake03"] == [], "미배정"

    assert c.delete(f"/api/v1/admin/groups/{gid}").status_code == 204
    alice = world.as_("alice")
    assert [n["key"] for n in alice.get("/api/v1/overview").json()["nodes"]] == ["fake02"]
    assert alice.get("/api/v1/admin/groups").status_code == 403, "관리자만"


def test_approval_sets_groups_in_the_same_request(world):
    c = world.as_("boss")
    dave = world.accounts["dave"]
    groups = {g["name"]: g["id"] for g in c.get("/api/v1/admin/groups").json()}
    r = c.patch(
        f"/api/v1/admin/accounts/{dave.id}", json={"role": "user", "group_ids": [groups["음성팀"]]}
    )
    assert r.status_code == 200, r.text
    assert (r.json()["role"], r.json()["group_ids"]) == ("user", [groups["음성팀"]])
    listed = {a["login_id"]: a["group_ids"] for a in c.get("/api/v1/admin/accounts").json()}
    assert listed["dave"] == [groups["음성팀"]] and listed["carol"] == []

    world.accounts["dave"] = world.repo.account_by_id(dave.id)  # 역할이 바뀐 스냅숏
    assert [n["key"] for n in world.as_("dave").get("/api/v1/overview").json()["nodes"]] == [
        "fake02"
    ]

    c = world.as_("boss")
    url = f"/api/v1/admin/accounts/{dave.id}"
    assert c.patch(url, json={"group_ids": [groups["전체"]]}).status_code == 422, (
        "'전체' 는 따로 넣지 않는다"
    )
    assert c.patch(url, json={"group_ids": [999]}).status_code == 422
    assert c.patch(url, json={"group_ids": None}).status_code == 422
    r = c.patch(url, json={"group_ids": [groups["비전팀"], groups["음성팀"], groups["비전팀"]]})
    assert r.json()["group_ids"] == sorted([groups["비전팀"], groups["음성팀"]])
    assert c.patch(url, json={"group_ids": []}).json()["group_ids"] == []


def test_deleting_a_node_drops_its_assignments(world, fake_report):
    c = world.as_("boss")
    gid = next(g["id"] for g in c.get("/api/v1/admin/groups").json() if g["name"] == "비전팀")
    world.set_nodes(gid, [("gpu", "fake01", "use"), ("gpu", "fake03", "view")])
    world.app.state.engine.clock = lambda: NOW + 600  # 끊긴 노드만 지운다
    assert c.delete("/api/v1/admin/nodes/fake03?kind=gpu").status_code == 204
    with world.repo.orm() as db:
        assert db.get(GroupNodeRow, (gid, "gpu", "fake03")) is None
    world.app.state.engine.ingest(fake_report(now=NOW + 600, node="fake03"))
    node = next(n for n in c.get("/api/v1/admin/nodes").json() if n["key"] == "fake03")
    assert node["groups"] == [], "같은 식별자로 다시 등록되면 미배정"
    assert world.as_("alice").get("/api/v1/nodes/fake03").status_code == 404


def test_me_shows_my_groups_link_and_unassigned_count(world):
    me = world.as_("alice").get("/api/v1/auth/me").json()
    assert [g["name"] for g in me["groups"]] == ["비전팀"]
    assert (me["linked_user"], me["unassigned_count"], me["pending_count"]) == (None, None, None)
    boss = world.as_("boss").get("/api/v1/auth/me").json()
    assert (boss["unassigned_count"], boss["pending_count"]) == (1, 1), "fake03, dave"

    c = world.as_("boss")
    assert (
        c.post(
            "/api/v1/admin/users", json={"username": "alice_linux", "display_name": "앨리스"}
        ).status_code
        == 201
    )
    r = c.put(
        "/api/v1/admin/users/alice_linux/account", json={"account_id": world.accounts["alice"].id}
    )
    assert (r.status_code, r.json()["account_id"]) == (200, world.accounts["alice"].id)
    me = world.as_("alice").get("/api/v1/auth/me").json()
    assert me["linked_user"] == {"username": "alice_linux", "display_name": "앨리스"}


def test_user_account_link_rules(world):
    c = world.as_("boss")
    alice, bob = world.accounts["alice"].id, world.accounts["bob"].id
    for name in ("u1", "u2"):
        assert c.post("/api/v1/admin/users", json={"username": name}).status_code == 201
    assert c.put("/api/v1/admin/users/u1/account", json={"account_id": alice}).status_code == 200
    r = c.put("/api/v1/admin/users/u2/account", json={"account_id": alice})
    assert (r.status_code, r.json()["detail"]) == (409, "u1 사용자에 이미 연결된 계정이다")
    r = c.put("/api/v1/admin/users/u2/account", json={"account_id": 999})
    assert (r.status_code, r.json()["detail"]) == (422, "없는 계정이다: 999")
    assert c.put("/api/v1/admin/users/nope/account", json={"account_id": bob}).status_code == 404
    assert c.put("/api/v1/admin/users/u1/account", json={"account_id": alice}).status_code == 200, (
        "같은 연결"
    )
    r = c.put("/api/v1/admin/users/u1", json={"display_name": "유원", "aliases": []})
    assert r.json()["account_id"] == alice, "사용자를 고쳐도 연결은 그대로"
    r = c.post("/api/v1/admin/users", json={"username": "u3", "account_id": bob})
    assert r.json()["account_id"] is None, "만들 때 보낸 연결은 쓰지 않는다"
    assert c.put("/api/v1/admin/users/u2/account", json={"account_id": bob}).status_code == 200
    assert c.delete(f"/api/v1/admin/accounts/{bob}").status_code == 204
    users = {u["username"]: u["account_id"] for u in c.get("/api/v1/admin/users").json()}
    assert users == {"u1": alice, "u2": None, "u3": None}, "계정을 지우면 연결이 끊긴다"
    assert (
        c.put("/api/v1/admin/users/u1/account", json={"account_id": None}).json()["account_id"]
        is None
    )
    assert c.put("/api/v1/admin/users/u1/account", json={}).status_code == 200
