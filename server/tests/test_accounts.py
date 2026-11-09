"""로그인·계정: 해싱, 세션(슬라이딩·절대 만료, 10개 제한), 조회 캐시, 속도 제한(시계 주입),
마지막 관리자 규칙(동시 강등 포함), 역할 문(401/403/422), 본문 크기 413, 보안 헤더, agent-token.

throttle 상태·캐시는 AccountService 인스턴스에 있고 시계는 주입한다. 앱마다 새 서비스라 테스트끼리 안 샌다.
"""

import json
import logging
import threading
import time

import pytest
from fastapi.testclient import TestClient

from runboard_server import accounts
from runboard_server.accounts import (
    AccountService,
    BadCredentials,
    SignupClosed,
    Throttled,
    WrongPassword,
    check_affiliation,
    check_email,
    check_login_id,
    check_name,
    check_password,
    hash_password,
    token_hash,
    verify_password,
)
from runboard_server.db.models import AuthSessionRow
from runboard_server.errors import Conflict
from runboard_server.main import create_app

T0 = 1_760_600_000.0
DAY = 86400.0


# ---------------------------------------------------------------------- 해싱·검증


def test_hash_roundtrip_and_format():
    h = hash_password("hunter2secret")
    assert h.startswith("scrypt$16384$8$1$")
    assert verify_password("hunter2secret", h)
    assert not verify_password("wrongpassword", h)
    assert not verify_password("x", "망가진해시")  # 형식이 깨져도 예외 없이 False
    assert not verify_password("hunter2\ud800", h)  # 짝 없는 서로게이트도 예외 없이 False


def test_two_hashes_differ_by_salt():
    assert hash_password("samepassword") != hash_password("samepassword")


def test_login_id_rules():
    assert check_login_id("  ABc_1  ") == "abc_1"
    for bad in ("ab", "_abc", "a b", "a!b", "x" * 33):
        with pytest.raises(ValueError):
            check_login_id(bad)


def test_password_rules():
    assert check_password("longenough") == "longenough"
    with pytest.raises(ValueError):
        check_password("short")
    with pytest.raises(ValueError):
        check_password("x" * 129)
    with pytest.raises(ValueError, match="아이디와 같다"):
        check_password("sameaslogin", "sameaslogin")
    with pytest.raises(ValueError, match="쓸 수 없는 글자"):
        check_password("password\ud800")


def test_text_fields_refuse_control_characters():
    """NUL 은 PostgreSQL 이 받지 않아 500 이 된다. 이름·소속·이메일에는 제어 문자(registry.check_chars: U+0000~U+001F,
    U+007F~U+009F)를 받지 않는다.
    """
    for check, what in ((check_name, "이름"), (check_affiliation, "소속")):
        for bad in ("a\x00b", "a\tb", "a\x1fb", "a\x7fb", "a\x9fb"):
            with pytest.raises(ValueError, match=f"{what}에 제어 문자"):
                check(bad)
        assert check(" 김 연구원\n") == "김 연구원", "앞뒤 공백·줄바꿈은 지운다"
    for bad in ("a\x00@keti.re.kr", "a@keti\t.re.kr", "a\x85b@keti.re.kr"):
        with pytest.raises(ValueError, match="이메일에 제어 문자"):
            check_email(bad)
    assert check_email(" a@keti.re.kr\n") == "a@keti.re.kr"
    for check, what in ((check_name, "이름"), (check_affiliation, "소속"), (check_email, "이메일")):
        with pytest.raises(ValueError, match=f"{what}에 쓸 수 없는 글자"):
            check("a\ud800@b")


# ---------------------------------------------------------------------- 서비스 픽스처


@pytest.fixture
def clock():
    return [T0]


@pytest.fixture
def service(repo, clock):
    return AccountService(repo, clock=lambda: clock[0], session_days=14, session_max_days=30)


def _mk(repo, login_id, role="user", password="password1"):
    return repo.create_account(
        login_id=login_id,
        password_hash=hash_password(password),
        name="이름",
        affiliation="KETI",
        email=None,
        role=role,
        created_ts=T0,
        approved_ts=(None if role == "pending" else T0),
        approved_by=None,
    )


# ---------------------------------------------------------------------- 가입·로그인·조회


def test_signup_login_lookup_logout(service):
    acc, token = service.signup(
        login_id="alice",
        password="password1",
        name="앨리스",
        affiliation="KETI",
        email=None,
        ip="10.0.0.5",
        user_agent="t",
    )
    assert acc.role == "pending" and acc.id and acc.last_login_ts == T0
    assert service.lookup(token).login_id == "alice"

    _, token2 = service.login(login_id="alice", password="password1", ip="10.0.0.5", user_agent="t")
    assert service.lookup(token2).id == acc.id

    with pytest.raises(BadCredentials, match="맞지 않다"):
        service.login(login_id="alice", password="wrongpass", ip="10.0.0.5", user_agent="t")
    with pytest.raises(BadCredentials, match="맞지 않다"):  # 모르는 아이디도 같은 오류
        service.login(login_id="ghost", password="whatever1", ip="10.0.0.5", user_agent="t")

    service.logout(token2)
    assert service.lookup(token2) is None


def test_login_id_outside_the_rule_never_reaches_the_db(service, repo, monkeypatch):
    """아이디 규칙에 맞지 않는 아이디(NUL 은 PostgreSQL 이 받지 않는다)는 DB 에 묻지 않고 모르는 아이디처럼
    답한다: 더미 해시 대조(같은 시간), 같은 401, 실패로 센다 (그런 아이디는 모두 한 키로).
    """
    asked, dummies = [], []
    real = repo.credentials_by_login_id
    monkeypatch.setattr(repo, "credentials_by_login_id", lambda lid: asked.append(lid) or real(lid))
    monkeypatch.setattr(accounts, "_verify_dummy", dummies.append)
    for odd in ("ab\x00c", "a\x01bc", "ab", "x" * 33, "a b"):
        with pytest.raises(BadCredentials, match="아이디 또는 비밀번호가 맞지 않다"):
            service.login(login_id=odd, password="password1", ip="10.0.0.9", user_agent=None)
    assert asked == [], "DB 에 묻지 않는다"
    assert len(dummies) == 5, "모르는 아이디처럼 더미 해시를 대조한다"
    with pytest.raises(Throttled):  # 다섯 아이디가 한 키라 5번째에 그 IP 의 쌍이 잠겼다
        service.login(login_id="y" * 200, password="x", ip="10.0.0.9", user_agent=None)
    with pytest.raises(BadCredentials):  # 규칙에 맞는 아이디는 따로 센다
        service.login(login_id="ghost", password="password1", ip="10.0.0.9", user_agent=None)
    assert asked == ["ghost"]


def test_odd_login_ids_share_one_throttle_key(service, monkeypatch):
    """규칙에 맞지 않는 아이디는 어느 계정과도 맞지 않는데 아무 글자로나 만들 수 있다. 아이디마다 키를 두면 긴 키가
    제한 표마다 10000개까지 쌓이므로 모두 한 키(_OTHER_ID)로 센다. 그 키가 잠겨도 규칙에 맞는 아이디는 그대로다.
    """
    monkeypatch.setattr(accounts, "_verify_dummy", lambda pw: None)  # scrypt 생략
    for i in range(100):  # 여러 IP 에서 100번 실패하면 그 키가 잠긴다
        with pytest.raises(BadCredentials):
            service.login(
                login_id=f"{i} " + "x" * 250, password="x", ip=f"10.2.0.{i}", user_agent=None
            )
    assert {lid for lid, _ in service._pairs} == {accounts._OTHER_ID}
    assert set(service._id_locks) == {accounts._OTHER_ID}
    with pytest.raises(Throttled):
        service.login(login_id="a b", password="x", ip="10.9.9.9", user_agent=None)
    with pytest.raises(BadCredentials):
        service.login(login_id="ghost", password="x", ip="10.9.9.9", user_agent=None)
    assert set(service._id_fails) == {"ghost"}


def test_lookup_cache_and_invalidation(service, clock):
    acc, token = service.signup(
        login_id="chg",
        password="password1",
        name="n",
        affiliation="a",
        email=None,
        ip="10.0.0.5",
        user_agent=None,
    )
    assert service.lookup(token).role == "pending"
    service.admin_patch(acc.id, {"role": "user"}, actor_login="adm")
    assert service.lookup(token).role == "user", "역할 변경이 캐시를 비워 바로 보인다"


# ---------------------------------------------------------------------- 만료·세션 수 제한


def test_absolute_expiry_cap(service, clock):
    _, token = service.signup(
        login_id="cap",
        password="password1",
        name="n",
        affiliation="a",
        email=None,
        ip="10.0.0.5",
        user_agent=None,
    )
    for d in (10, 20, 29):  # 14일 안쪽으로 계속 쓰면 슬라이딩은 이어지지만 절대 만료는 못 넘는다
        clock[0] = T0 + d * DAY
        assert service.lookup(token) is not None
    clock[0] = T0 + 30 * DAY + 1
    assert service.lookup(token) is None


def test_sliding_expiry(service, clock):
    _, token = service.signup(
        login_id="slide",
        password="password1",
        name="n",
        affiliation="a",
        email=None,
        ip="10.0.0.5",
        user_agent=None,
    )
    clock[0] = T0 + 15 * DAY  # 14일 넘게 안 쓰면 끝난다
    assert service.lookup(token) is None


def test_session_cap_keeps_newest_ten(service, repo, clock):
    _mk(repo, "cappy", "user")
    tokens = []
    for i in range(12):
        clock[0] = T0 + i
        _, token = service.login(
            login_id="cappy", password="password1", ip="10.0.0.5", user_agent=None
        )
        tokens.append(token)
    clock[0] = T0 + 1000
    kept = [i for i, t in enumerate(tokens) if service.lookup(t) is not None]
    assert kept == list(range(2, 12)), "오래된 2개를 지우고 최신 10개만 남는다"


# ---------------------------------------------------------------------- 속도 제한 (시계 주입)


def test_pair_lock_after_five_failures(service, repo, clock):
    _mk(repo, "bob", "user")
    for _ in range(5):
        with pytest.raises(BadCredentials):
            service.login(login_id="bob", password="wrongpass", ip="10.0.0.9", user_agent=None)
    with pytest.raises(Throttled):  # 맞는 비밀번호여도 잠겨 있다
        service.login(login_id="bob", password="password1", ip="10.0.0.9", user_agent=None)
    # 다른 IP 는 잠기지 않는다 (잠금은 아이디+IP 쌍)
    assert service.login(login_id="bob", password="password1", ip="10.0.0.10", user_agent=None)[1]
    clock[0] += 301  # 5분 뒤 풀린다
    assert service.login(login_id="bob", password="password1", ip="10.0.0.9", user_agent=None)[1]


def test_per_ip_throttle(service, monkeypatch):
    monkeypatch.setattr(accounts, "_verify_dummy", lambda pw: None)  # scrypt 생략
    for i in range(100):  # 한 IP 에서 100번 실패하면 429
        with pytest.raises(BadCredentials):
            service.login(login_id=f"ghost{i}", password="x", ip="10.0.0.20", user_agent=None)
    with pytest.raises(Throttled):
        service.login(login_id="anyone", password="x", ip="10.0.0.20", user_agent=None)


def test_per_id_throttle_across_ips(service, monkeypatch):
    monkeypatch.setattr(accounts, "_verify_dummy", lambda pw: None)
    for i in range(100):  # 한 아이디로 여러 IP 에서 100번 실패하면 그 아이디가 잠긴다
        with pytest.raises(BadCredentials):
            service.login(
                login_id="victim", password="x", ip=f"10.1.{i // 256}.{i % 256}", user_agent=None
            )
    with pytest.raises(Throttled):
        service.login(login_id="victim", password="x", ip="10.9.9.9", user_agent=None)


def _signup(service, login_id: str, ip: str):
    return service.signup(
        login_id=login_id,
        password="password1",
        name="n",
        affiliation="a",
        email=None,
        ip=ip,
        user_agent=None,
    )


def test_signup_per_ip_limit(service, clock, monkeypatch):
    monkeypatch.setattr(accounts, "hash_password", lambda pw: "x")  # scrypt 생략
    for i in range(30):
        _signup(service, f"user{i:02d}", "10.0.0.30")
    for _ in range(20):  # 성공이 아니라 시도를 센다
        with pytest.raises(Conflict):
            _signup(service, "user00", "10.0.0.30")
    with pytest.raises(Throttled) as exc:  # 한 IP 에서 한 시간에 50번
        _signup(service, "late", "10.0.0.30")
    assert str(exc.value) == "가입 신청이 너무 많다. 잠시 뒤 다시 한다", "로그인 문구가 아니다"
    assert _signup(service, "other", "10.0.0.31"), "다른 IP 는 된다"
    clock[0] += 3601  # 한 시간이 지났다
    assert _signup(service, "late", "10.0.0.30")


def _signup_burst(service, ips: list[str]) -> list[str]:
    """가입을 한꺼번에 보낸다 (모두 확인을 같이 지나게). 결과는 'ok' 또는 예외 이름."""
    barrier = threading.Barrier(len(ips))
    results: list[str] = []

    def one(i: int) -> None:
        barrier.wait()
        try:
            _signup(service, f"burst{i:02d}", ips[i])
            results.append("ok")
        except (Throttled, SignupClosed) as exc:
            results.append(type(exc).__name__)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(len(ips))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return results


def test_concurrent_signups_from_one_ip_stay_under_the_limit(service, monkeypatch):
    """해시는 락 밖에서 돈다 (느리다). 시도를 확인과 같은 락 안에서 해시 전에 세어야 동시 가입이 상한을 넘지 못한다."""
    monkeypatch.setattr(accounts, "hash_password", lambda pw: time.sleep(0.05) or "x")
    monkeypatch.setattr(accounts, "_SIGNUP_PER_IP", 5)
    results = _signup_burst(service, ["10.0.0.50"] * 12)
    assert (results.count("ok"), results.count("Throttled")) == (5, 7)


def test_pending_cap_holds_under_concurrency(service, repo, monkeypatch):
    """해시하는 동안 다른 가입이 대기자 자리를 채워도 넘지 않는다. 대기자 수 확인과 만들기를 한 락으로 묶는다."""
    monkeypatch.setattr(accounts, "hash_password", lambda pw: time.sleep(0.05) or "x")
    monkeypatch.setattr(accounts, "_PENDING_CAP", 3)
    results = _signup_burst(service, [f"10.0.1.{i}" for i in range(10)])
    assert (results.count("ok"), results.count("SignupClosed")) == (3, 7)
    assert repo.count_pending() == 3


def test_pending_cap_returns_409(service, repo):
    for i in range(100):
        repo.create_account(
            login_id=f"p{i:03d}",
            password_hash="x",
            name="n",
            affiliation="a",
            email=None,
            role="pending",
            created_ts=T0,
            approved_ts=None,
            approved_by=None,
        )
    with pytest.raises(SignupClosed, match="가입 신청이 너무 많다"):
        service.signup(
            login_id="late",
            password="password1",
            name="n",
            affiliation="a",
            email=None,
            ip="10.0.0.40",
            user_agent=None,
        )


def test_wrong_current_password_counts_as_failure(service, repo, clock):
    acc = _mk(repo, "cpw", "user")
    for _ in range(5):
        with pytest.raises(WrongPassword):
            service.change_password(
                acc.id,
                keep_token_hash="x",
                current_password="wrongpass",
                new_password="newpass12",
                ip="10.0.0.9",
            )
    with pytest.raises(Throttled):  # 쌍 (cpw,10.0.0.9) 가 잠긴다
        service.login(login_id="cpw", password="password1", ip="10.0.0.9", user_agent=None)


# ---------------------------------------------------------------------- 마지막 관리자


def test_last_admin_cannot_demote_or_delete(repo):
    a = _mk(repo, "admin1", "admin")
    with pytest.raises(Conflict, match="관리자가 한 명"):
        repo.patch_account(a.id, {"role": "user"}, now=T0, actor_login=None)
    with pytest.raises(Conflict, match="관리자가 한 명"):
        repo.delete_account(a.id)
    b = _mk(repo, "admin2", "admin")
    assert repo.patch_account(a.id, {"role": "user"}, now=T0, actor_login="admin2").role == "user"
    with pytest.raises(Conflict):  # 이제 admin2 가 마지막
        repo.delete_account(b.id)


def test_concurrent_demotion_keeps_one_admin(repo):
    a = _mk(repo, "adminA", "admin")
    b = _mk(repo, "adminB", "admin")
    barrier = threading.Barrier(2)
    results: dict[str, str] = {}

    def demote(target_id: int, key: str) -> None:
        barrier.wait()
        try:
            repo.patch_account(target_id, {"role": "user"}, now=T0, actor_login=None)
            results[key] = "ok"
        except Conflict:
            results[key] = "conflict"

    t1 = threading.Thread(target=demote, args=(a.id, "A"))
    t2 = threading.Thread(target=demote, args=(b.id, "B"))
    t1.start()
    t2.start()
    t1.join(10)
    t2.join(10)
    assert sorted(results.values()) == ["conflict", "ok"], "한쪽만 성공한다"
    assert repo.count_pending() == 0
    with repo.orm() as db:
        from runboard_server.db.models import AccountRow

        admins = db.query(AccountRow).filter(AccountRow.role == "admin").count()
    assert admins == 1, "관리자가 한 명은 남는다"


# ---------------------------------------------------------------------- 종료 알림 (터미널 훅)


def test_revoke_listener(service, repo):
    events: list[tuple[int, str | None, str]] = []
    service.add_revoke_listener(lambda aid, th, reason: events.append((aid, th, reason)))
    acc, token = service.signup(
        login_id="rev",
        password="password1",
        name="n",
        affiliation="a",
        email=None,
        ip="10.0.0.5",
        user_agent=None,
    )
    service.logout(token)
    assert events[-1][0] == acc.id and events[-1][2] == "logout"

    acc2 = _mk(repo, "rev2", "user")
    service.admin_patch(acc2.id, {"role": "pending"}, actor_login="adm")
    assert events[-1] == (acc2.id, None, "role")
    service.admin_delete(acc2.id)
    assert events[-1] == (acc2.id, None, "deleted")


# ---------------------------------------------------------------------- HTTP API


@pytest.fixture
def app(config, repo):
    config.auth.shared_token = "join-token"

    class Clock:
        now = T0

    application = create_app(config, repo, start_scheduler=False)
    application.state.engine.clock = lambda: Clock.now
    application.state.clock = Clock
    return application  # authorize 를 걸지 않는다: 진짜 로그인·세션을 쓴다


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def auth(token: str) -> dict:
    return {"Authorization": f"Session {token}"}


def _login(client, login_id: str, password: str = "password1") -> str:
    r = client.post("/api/v1/auth/login", json={"login_id": login_id, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_signup_login_me_api(client):
    r = client.post(
        "/api/v1/auth/signup",
        json={
            "login_id": "alice",
            "password": "password1",
            "name": "앨리스",
            "affiliation": "KETI",
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["account"]["role"] == "pending" and body["token"]
    token = body["token"]

    me = client.get("/api/v1/auth/me", headers=auth(token))
    assert me.status_code == 200 and me.json()["login_id"] == "alice"
    assert me.json()["pending_count"] is None, "대기자에게는 숫자를 주지 않는다"

    assert client.get("/api/v1/overview", headers=auth(token)).status_code == 403, "대기자 차단"

    r = client.post("/api/v1/auth/login", json={"login_id": "alice", "password": "nope99999"})
    assert r.status_code == 401 and r.json()["detail"] == "아이디 또는 비밀번호가 맞지 않다"

    r = client.post(
        "/api/v1/auth/signup",
        json={"login_id": "alice", "password": "password1", "name": "n", "affiliation": "a"},
    )
    assert r.status_code == 409 and "이미 쓰는 아이디다" in r.json()["detail"]

    assert client.post("/api/v1/auth/logout", headers=auth(token)).status_code == 204
    assert client.get("/api/v1/auth/me", headers=auth(token)).status_code == 401
    assert client.get("/api/v1/auth/me").status_code == 401, "헤더 없음도 401"
    assert client.post("/api/v1/auth/logout").status_code == 204, "세션 없어도 204"


def test_signup_validation_is_422(client):
    r = client.post(
        "/api/v1/auth/signup",
        json={"login_id": "AB", "password": "password1", "name": "n", "affiliation": "a"},
    )
    assert r.status_code == 422, "아이디가 짧다"
    r = client.post(
        "/api/v1/auth/signup",
        json={"login_id": "abc", "password": "short", "name": "n", "affiliation": "a"},
    )
    assert r.status_code == 422, "비밀번호가 짧다"
    r = client.post(
        "/api/v1/auth/signup",
        json={"login_id": "abc", "password": "password1", "name": " ", "affiliation": "a"},
    )
    assert r.status_code == 422, "이름이 비었다"


def test_role_gates(client, repo, app):
    _mk(repo, "pend", "pending")
    _mk(repo, "usr", "user")
    _mk(repo, "adm", "admin")
    pend, usr, adm = _login(client, "pend"), _login(client, "usr"), _login(client, "adm")

    assert client.get("/api/v1/auth/me", headers=auth(pend)).status_code == 200
    for path in ("/api/v1/overview", "/api/v1/nodes", "/api/v1/users", "/api/v1/workloads"):
        assert client.get(path, headers=auth(pend)).status_code == 403, path
    assert client.get("/api/v1/admin/accounts", headers=auth(pend)).status_code == 403

    assert client.get("/api/v1/overview", headers=auth(usr)).status_code == 200
    assert client.get("/api/v1/workloads", headers=auth(usr)).status_code == 200
    assert client.get("/api/v1/admin/accounts", headers=auth(usr)).status_code == 403
    assert client.get("/api/v1/admin/nodes", headers=auth(usr)).status_code == 403

    assert client.get("/api/v1/overview", headers=auth(adm)).status_code == 200
    assert client.get("/api/v1/admin/accounts", headers=auth(adm)).status_code == 200
    assert client.get("/api/v1/admin/nodes", headers=auth(adm)).status_code == 200
    token_body = client.get("/api/v1/admin/agent-token", headers=auth(adm))
    assert token_body.status_code == 200 and token_body.json() == {"token": "join-token"}


def test_agent_token_admin_only(client, repo):
    _mk(repo, "usr", "user")
    _mk(repo, "adm", "admin")
    assert client.get("/api/v1/admin/agent-token").status_code == 401
    assert (
        client.get("/api/v1/admin/agent-token", headers=auth(_login(client, "usr"))).status_code
        == 403
    )
    assert (
        client.get("/api/v1/admin/agent-token", headers=auth(_login(client, "adm"))).status_code
        == 200
    )


def test_profile_and_password_change(client, repo):
    _mk(repo, "usr", "user")
    tok = _login(client, "usr")
    r = client.put(
        "/api/v1/auth/me",
        headers=auth(tok),
        json={"name": "새이름", "affiliation": "새소속", "email": "x@keti.re.kr"},
    )
    assert (
        r.status_code == 200
        and r.json()["name"] == "새이름"
        and r.json()["email"] == "x@keti.re.kr"
    )
    assert client.get("/api/v1/auth/me", headers=auth(tok)).json()["affiliation"] == "새소속"

    r = client.put(
        "/api/v1/auth/me/password",
        headers=auth(tok),
        json={"current_password": "wrongwrong", "new_password": "newpass12"},
    )
    assert r.status_code == 422 and r.json()["detail"] == "현재 비밀번호가 맞지 않다", (
        "401 이 아니다"
    )

    tok2 = _login(client, "usr")  # 두 번째 세션
    r = client.put(
        "/api/v1/auth/me/password",
        headers=auth(tok),
        json={"current_password": "password1", "new_password": "newpass12"},
    )
    assert r.status_code == 204
    assert client.get("/api/v1/auth/me", headers=auth(tok)).status_code == 200, "쓰던 세션은 남는다"
    assert client.get("/api/v1/auth/me", headers=auth(tok2)).status_code == 401, (
        "다른 세션은 끊긴다"
    )
    assert _login(client, "usr", "newpass12"), "새 비밀번호로 로그인된다"


def test_admin_account_management(client, repo):
    _mk(repo, "adm", "admin")
    _mk(repo, "pend", "pending")
    adm = _login(client, "adm")

    accounts_list = client.get("/api/v1/admin/accounts", headers=auth(adm)).json()
    assert accounts_list[0]["login_id"] == "pend", "대기자가 먼저"
    pend_id = accounts_list[0]["id"]
    adm_id = next(a["id"] for a in accounts_list if a["login_id"] == "adm")

    r = client.patch(f"/api/v1/admin/accounts/{pend_id}", headers=auth(adm), json={"role": "user"})
    assert r.status_code == 200
    assert r.json()["role"] == "user" and r.json()["approved_by"] == "adm"
    assert r.json()["approved_ts"] is not None
    assert client.get("/api/v1/auth/me", headers=auth(adm)).json()["pending_count"] == 0

    r = client.put(
        f"/api/v1/admin/accounts/{pend_id}/password",
        headers=auth(adm),
        json={"new_password": "resetpass1"},
    )
    assert r.status_code == 204

    assert client.delete(f"/api/v1/admin/accounts/{adm_id}", headers=auth(adm)).status_code == 409
    r = client.patch(f"/api/v1/admin/accounts/{adm_id}", headers=auth(adm), json={"role": "user"})
    assert r.status_code == 409 and "관리자가 한 명은 있어야" in r.json()["detail"]

    assert client.delete(f"/api/v1/admin/accounts/{pend_id}", headers=auth(adm)).status_code == 204
    assert (
        client.patch(
            "/api/v1/admin/accounts/99999", headers=auth(adm), json={"role": "user"}
        ).status_code
        == 404
    )


def test_role_change_takes_effect_mid_session(client, repo):
    _mk(repo, "adm", "admin")
    u = _mk(repo, "usr2", "user")
    adm = _login(client, "adm")
    utok = _login(client, "usr2")
    assert client.get("/api/v1/overview", headers=auth(utok)).status_code == 200
    client.patch(f"/api/v1/admin/accounts/{u.id}", headers=auth(adm), json={"role": "pending"})
    assert client.get("/api/v1/overview", headers=auth(utok)).status_code == 403, "캐시가 비워진다"


def test_signup_throttle_api(client, monkeypatch):
    monkeypatch.setattr(accounts, "hash_password", lambda pw: "x")  # scrypt 생략
    for i in range(50):
        r = client.post(
            "/api/v1/auth/signup",
            json={
                "login_id": f"u{i:02d}",
                "password": "password1",
                "name": "n",
                "affiliation": "a",
            },
        )
        assert r.status_code == 201, r.text
    r = client.post(
        "/api/v1/auth/signup",
        json={"login_id": "u50", "password": "password1", "name": "n", "affiliation": "a"},
    )
    assert (r.status_code, r.json()["detail"]) == (429, "가입 신청이 너무 많다. 잠시 뒤 다시 한다")


def test_password_change_is_throttled_before_hashing(client, repo, monkeypatch):
    """현재 비밀번호 오류는 로그인 실패로 센다. 로그인처럼 해시 전에 제한을 본다: 5번 틀리면 맞는 비밀번호도
    해시 없이 429 다 (폼이 까닭을 보여 준다).
    """
    _mk(repo, "usr", "user")
    tok = _login(client, "usr")
    hashed = []
    real = accounts.verify_password
    monkeypatch.setattr(accounts, "verify_password", lambda pw, h: hashed.append(pw) or real(pw, h))
    wrong = {"current_password": "wrongwrong", "new_password": "newpass12"}
    for _ in range(5):
        r = client.put("/api/v1/auth/me/password", headers=auth(tok), json=wrong)
        assert r.status_code == 422
    r = client.put(
        "/api/v1/auth/me/password",
        headers=auth(tok),
        json={**wrong, "current_password": "password1"},
    )
    assert (r.status_code, r.json()["detail"]) == (
        429,
        "로그인 시도가 너무 많다. 잠시 뒤 다시 한다",
    )
    assert len(hashed) == 5, "막힌 요청은 해시하지 않는다"


def test_control_characters_are_4xx_not_500(client, repo):
    """NUL 은 PostgreSQL 이 받지 않는다. 이름·소속·이메일의 제어 문자는 422, 로그인 아이디의 NUL 은 모르는 아이디처럼
    401 이다 (DB 에 묻지 않는다). 내 정보·관리자 수정도 같은 검사를 지난다.
    """
    base = {"login_id": "ctl", "password": "password1", "name": "n", "affiliation": "a"}
    for field, value, message in (
        ("name", "a\x00b", "이름에 제어 문자(탭 등)는 넣지 않는다"),
        ("affiliation", "K\tETI", "소속에 제어 문자(탭 등)는 넣지 않는다"),
        ("email", "a\x00@keti.re.kr", "이메일에 제어 문자(탭 등)는 넣지 않는다"),
        ("login_id", "ct\x00l", "아이디는 영문 소문자·숫자 3~32자다"),
    ):
        r = client.post("/api/v1/auth/signup", json={**base, field: value})
        assert r.status_code == 422, field
        assert r.json()["detail"][0]["msg"] == f"Value error, {message}"
    r = client.post("/api/v1/auth/login", json={"login_id": "ct\x00l", "password": "password1"})
    assert (r.status_code, r.json()["detail"]) == (401, "아이디 또는 비밀번호가 맞지 않다")

    usr = _mk(repo, "usr", "user")
    _mk(repo, "adm", "admin")
    tok, adm = _login(client, "usr"), _login(client, "adm")
    r = client.put(
        "/api/v1/auth/me", headers=auth(tok), json={"name": "a\x00b", "affiliation": "a"}
    )
    assert r.status_code == 422
    r = client.patch(f"/api/v1/admin/accounts/{usr.id}", headers=auth(adm), json={"name": "a\x00b"})
    assert r.status_code == 422
    assert client.get("/api/v1/auth/me", headers=auth(tok)).json()["name"] == "이름", "그대로다"


SURROGATE_PASSWORD = "password\ud800"  # 8자가 넘어 길이 검사를 지난다


def _send(client, method: str, path: str, body: dict, token: str | None = None):
    """본문을 json.dumps 로 보낸다. 짝 없는 서로게이트는 "\\ud800" 이스케이프로 간다 (httpx 의 json= 은 보내기 전에
    UTF-8 로 바꾸다 예외가 난다).
    """
    headers = {"Content-Type": "application/json", **(auth(token) if token else {})}
    return client.request(method, path, content=json.dumps(body), headers=headers)


def test_lone_surrogate_in_password_is_4xx_not_500(client, repo):
    """짝 없는 서로게이트(JSON 의 "\\ud800")는 UTF-8 로 바꿀 수 없어 해시에서 500 이 된다. 새 비밀번호(가입·비밀번호
    변경·관리자 재설정)는 받지 않아 422, 로그인은 틀린 비밀번호처럼 401, 현재 비밀번호도 틀린 것처럼 422 다.
    """
    refused = (422, "Value error, 비밀번호에 쓸 수 없는 글자가 있다")
    signup = {"login_id": "newbie", "name": "n", "affiliation": "a"}
    r = _send(client, "POST", "/api/v1/auth/signup", {**signup, "password": SURROGATE_PASSWORD})
    assert (r.status_code, r.json()["detail"][0]["msg"]) == refused
    assert r.json()["detail"][0]["loc"] == ["body", "password"]
    r = _send(client, "POST", "/api/v1/auth/signup", {**signup, "password": "\ud800"})
    assert (r.status_code, r.json()["detail"][0]["msg"]) == (
        422,
        "Value error, 비밀번호는 8자 이상이다",
    ), "짧으면 길이부터 본다"
    assert repo.account_by_login_id("newbie") is None, "계정을 만들지 않는다"

    usr = _mk(repo, "usr", "user")
    _mk(repo, "adm", "admin")
    for login_id in ("usr", "ghost"):  # 모르는 아이디도 같다
        r = _send(
            client,
            "POST",
            "/api/v1/auth/login",
            {"login_id": login_id, "password": SURROGATE_PASSWORD},
        )
        assert (r.status_code, r.json()["detail"]) == (401, "아이디 또는 비밀번호가 맞지 않다")

    tok, adm = _login(client, "usr"), _login(client, "adm")
    path = "/api/v1/auth/me/password"
    wrong_current = {"current_password": SURROGATE_PASSWORD, "new_password": "newpass12"}
    r = _send(client, "PUT", path, wrong_current, tok)
    assert (r.status_code, r.json()["detail"]) == (422, "현재 비밀번호가 맞지 않다")
    new = {"current_password": "password1", "new_password": SURROGATE_PASSWORD}
    r = _send(client, "PUT", path, new, tok)
    assert (r.status_code, r.json()["detail"][0]["msg"]) == refused

    reset = {"new_password": SURROGATE_PASSWORD}
    r = _send(client, "PUT", f"/api/v1/admin/accounts/{usr.id}/password", reset, adm)
    assert (r.status_code, r.json()["detail"][0]["msg"]) == refused

    assert _login(client, "usr"), "비밀번호는 그대로다"
    assert client.get("/api/v1/auth/me", headers=auth(tok)).status_code == 200, "세션도 그대로다"


def test_lone_surrogate_in_text_fields_is_422_not_500(client, repo):
    """이름·소속·이메일의 짝 없는 서로게이트는 DB 에 넣지 못해 500 이 된다. 가입·내 정보·관리자 수정 모두 422 다."""
    signup = {"login_id": "newbie", "password": "password1", "name": "n", "affiliation": "a"}
    for field, what in (("name", "이름"), ("affiliation", "소속"), ("email", "이메일")):
        r = _send(client, "POST", "/api/v1/auth/signup", {**signup, field: "a\ud800@b"})
        assert (r.status_code, r.json()["detail"][0]["msg"]) == (
            422,
            f"Value error, {what}에 쓸 수 없는 글자가 있다",
        )
    assert repo.account_by_login_id("newbie") is None, "계정을 만들지 않는다"

    usr = _mk(repo, "usr", "user")
    _mk(repo, "adm", "admin")
    tok, adm = _login(client, "usr"), _login(client, "adm")
    r = _send(client, "PUT", "/api/v1/auth/me", {"name": "a\ud800", "affiliation": "a"}, tok)
    assert r.status_code == 422
    for field in ("name", "affiliation", "email"):
        r = _send(client, "PATCH", f"/api/v1/admin/accounts/{usr.id}", {field: "a\ud800@b"}, adm)
        assert r.status_code == 422, field
    assert client.get("/api/v1/auth/me", headers=auth(tok)).json()["name"] == "이름", "그대로다"


def test_body_that_is_not_utf8_is_422_and_stays_out_of_the_log(client, caplog):
    """JSON 이 아닌 Content-Type 의 본문은 bytes 로 검증 오류에 실린다. UTF-8 이 아니면 되돌려 줄 수 없어 입력값을 뺀다.
    기본 처리로는 500 이고 traceback 에 비밀번호가 든 본문이 그대로 남는다.
    """
    caplog.set_level(logging.DEBUG)
    body = b'{"login_id":"usr","password":"NotARealPw\xff"}'
    for path in ("/api/v1/auth/login", "/api/v1/auth/signup"):
        r = client.post(path, content=body, headers={"Content-Type": "text/plain"})
        assert r.status_code == 422, path
        assert all("input" not in item for item in r.json()["detail"])
    assert "NotARealPw" not in caplog.text


def test_lone_surrogate_in_password_counts_as_failure(client, repo):
    """로그인·현재 비밀번호의 서로게이트도 틀린 비밀번호처럼 실패로 센다. 5번 틀리면 맞는 비밀번호도 429 다."""
    _mk(repo, "usr", "user")
    _mk(repo, "cur", "user")
    tok = _login(client, "cur")
    path = "/api/v1/auth/me/password"
    for _ in range(5):
        r = _send(
            client,
            "POST",
            "/api/v1/auth/login",
            {"login_id": "usr", "password": SURROGATE_PASSWORD},
        )
        assert r.status_code == 401
        body = {"current_password": SURROGATE_PASSWORD, "new_password": "newpass12"}
        assert _send(client, "PUT", path, body, tok).status_code == 422
    throttled = (429, "로그인 시도가 너무 많다. 잠시 뒤 다시 한다")
    r = client.post("/api/v1/auth/login", json={"login_id": "usr", "password": "password1"})
    assert (r.status_code, r.json()["detail"]) == throttled
    body = {"current_password": "password1", "new_password": "newpass12"}
    r = client.put(path, headers=auth(tok), json=body)
    assert (r.status_code, r.json()["detail"]) == throttled


def test_login_id_length_limit(client):
    """로그인 아이디는 256자까지 받는다 (규칙에 맞지 않으면 모르는 아이디처럼 401). 더 길면 422 다."""
    r = client.post("/api/v1/auth/login", json={"login_id": "a" * 256, "password": "password1"})
    assert (r.status_code, r.json()["detail"]) == (401, "아이디 또는 비밀번호가 맞지 않다")
    r = client.post("/api/v1/auth/login", json={"login_id": "a" * 257, "password": "password1"})
    assert (r.status_code, r.json()["detail"][0]["loc"]) == (422, ["body", "login_id"])


def test_long_user_agent_is_clipped(client, repo):
    """User-Agent 는 uvicorn 의 헤더 한도까지 길게 올 수 있다. 세션 열(200자)에 맞춰 잘라 쓴다 (500 이 아니다)."""
    _mk(repo, "usr", "user")
    ua = "Mozilla/5.0 " + "x" * 60_000
    r = client.post(
        "/api/v1/auth/login",
        json={"login_id": "usr", "password": "password1"},
        headers={"User-Agent": ua},
    )
    assert r.status_code == 200, r.text
    s = client.post(
        "/api/v1/auth/signup",
        json={"login_id": "newbie", "password": "password1", "name": "n", "affiliation": "a"},
        headers={"User-Agent": ua},
    )
    assert s.status_code == 201, s.text
    with repo.orm() as db:
        stored = [db.get(AuthSessionRow, token_hash(x.json()["token"])).user_agent for x in (r, s)]
    assert stored == [ua[:200], ua[:200]]


# ---------------------------------------------------------------------- 본문 크기·보안 헤더


def test_body_size_limits(client):
    big = "x" * (64 * 1024 + 10)
    r = client.post(
        "/api/v1/auth/login",
        content=json.dumps({"login_id": "a", "password": big}),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 413, "일반 경로는 64 KiB 를 넘으면 413"


def test_report_allows_larger_body(client):
    pad = "y" * (100 * 1024)
    r = client.post(
        "/api/v1/report",
        content=json.dumps({"pad": pad}),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code != 413, "보고는 2 MiB 까지 받는다"
    toobig = "y" * (2 * 1024 * 1024 + 100)
    r = client.post(
        "/api/v1/report",
        content=json.dumps({"pad": toobig}),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 413


def test_security_headers(client):
    for path in ("/api/v1/healthz", "/api/v1/auth/me"):  # 200 과 401 모두
        r = client.get(path)
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["content-security-policy"] == "frame-ancestors 'none'"
