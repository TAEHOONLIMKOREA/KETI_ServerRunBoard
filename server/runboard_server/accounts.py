"""로그인 계정과 세션 (DB 표 accounts·auth_sessions).

AccountService 하나가 해싱·세션·조회 캐시·속도 제한을 들고 있다. 상태는 모두 인스턴스에 두고 시계는
주입받는다 (모듈 전역 없음). 서버 프로세스가 하나라 5초 캐시와 제한 표가 한곳에서 맞는다.

비밀번호는 stdlib scrypt 해시만 둔다. 모든 scrypt 호출은 프로세스 공용 제한(4개 동시)을 지난다.
세션 토큰은 원문을 두지 않고 sha256 hex 만 둔다. 전송은 헤더(Authorization: Session <토큰>)다. 쿠키는
키티 DDNS·IP 주소에서 포트별로 나뉘지 않아 쓰지 않는다.

CLI 는 이 서비스를 거치지 않고 저장소(Repository)를 바로 쓴다. 돌고 있는 서버의 캐시는 5초면 지난다.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import hashlib
import hmac
import logging
import re
import secrets
import threading
import unicodedata
from collections.abc import Callable

from runboard_server.errors import Conflict
from runboard_server.registry import check_chars

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------- scrypt

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
# 로그인·가입·비밀번호 변경의 모든 scrypt 호출이 지나는 프로세스 공용 제한. 요청이 몰려도 CPU·메모리를
# 묶어 에이전트 보고(같은 스레드풀)를 굶기지 않는다. 모듈 전역이 맞다: 프로세스 전체에 하나여야 한다
_SCRYPT_LIMIT = threading.BoundedSemaphore(4)

_DUMMY_LOCK = threading.Lock()
_dummy_hash: str | None = None


def hash_password(password: str) -> str:
    """scrypt 해시. 'scrypt$<n>$<r>$<p>$<salt b64>$<hash b64>'."""
    salt = secrets.token_bytes(16)
    with _SCRYPT_LIMIT:
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=_SCRYPT_N,
            r=_SCRYPT_R,
            p=_SCRYPT_P,
            dklen=_SCRYPT_DKLEN,
            maxmem=0,
        )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    """저장된 해시와 대조한다. 형식이 깨졌거나 비밀번호를 UTF-8 로 바꿀 수 없으면(짝 없는 서로게이트) False
    (예외를 올리지 않는다).
    """
    try:
        secret = password.encode("utf-8")  # UnicodeEncodeError 도 ValueError 다
        algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        n, r, p = int(n), int(r), int(p)
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
    except (ValueError, binascii.Error):
        return False
    with _SCRYPT_LIMIT:
        dk = hashlib.scrypt(secret, salt=salt, n=n, r=r, p=p, dklen=len(expected), maxmem=0)
    return hmac.compare_digest(dk, expected)


def _verify_dummy(password: str) -> None:
    """모르는 아이디일 때도 같은 시간이 걸리도록 더미 해시를 대조한다 (결과는 버린다)."""
    global _dummy_hash
    if _dummy_hash is None:
        with _DUMMY_LOCK:
            if _dummy_hash is None:
                _dummy_hash = hash_password(secrets.token_urlsafe(16))
    verify_password(password, _dummy_hash)


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_token(authorization: str | None) -> str:
    """'Authorization: Session <토큰>' 에서 토큰. 쿠키는 읽지 않는다."""
    if not authorization:
        return ""
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "session":
        return ""
    return token.strip()


# ---------------------------------------------------------------------- 검증

_LOGIN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")


def check_login_id(value: str) -> str:
    value = value.strip().lower()
    if not _LOGIN_RE.match(value):
        raise ValueError("아이디는 영문 소문자·숫자 3~32자다")
    return value


def check_password(value: str, login_id: str | None = None) -> str:
    if len(value) < 8:
        raise ValueError("비밀번호는 8자 이상이다")
    if len(value) > 128:
        raise ValueError("비밀번호는 128자 이하다")
    try:
        value.encode("utf-8")  # 짝 없는 서로게이트(JSON 의 "\ud800")는 해시에서 500 이 된다
    except UnicodeEncodeError:
        raise ValueError("비밀번호에 쓸 수 없는 글자가 있다") from None
    if login_id is not None and value == login_id:
        raise ValueError("비밀번호가 아이디와 같다")
    return value


def _check_text(value: str, what: str) -> str:
    """이름·소속·이메일. NUL(제어 문자, check_chars)과 짝 없는 서로게이트는 DB 에 넣지 못해 500 이 된다."""
    if any(unicodedata.category(c) == "Cs" for c in value):
        raise ValueError(f"{what}에 쓸 수 없는 글자가 있다")
    return check_chars(value, what)


def check_name(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("이름을 적는다")
    if len(value) > 64:
        raise ValueError("이름은 64자 이하다")
    return _check_text(value, "이름")


def check_affiliation(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("소속을 적는다")
    if len(value) > 100:
        raise ValueError("소속은 100자 이하다")
    return _check_text(value, "소속")


def check_email(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if len(value) > 128:
        raise ValueError("이메일은 128자 이하다")
    _check_text(value, "이메일")
    if "@" not in value:
        raise ValueError("이메일 형식이 아니다")
    return value


ROLES = ("pending", "user", "admin")


# ---------------------------------------------------------------------- 모델·예외


@dataclasses.dataclass
class Account:
    """계정 스냅샷. current_account 가 돌려주고 조회 캐시에 담긴다."""

    id: int
    login_id: str
    name: str
    affiliation: str
    email: str | None
    role: str
    created_ts: float
    approved_ts: float | None
    approved_by: str | None
    last_login_ts: float | None

    @classmethod
    def from_row(cls, row) -> Account:
        return cls(
            id=row.id,
            login_id=row.login_id,
            name=row.name,
            affiliation=row.affiliation,
            email=row.email,
            role=row.role,
            created_ts=row.created_ts,
            approved_ts=row.approved_ts,
            approved_by=row.approved_by,
            last_login_ts=row.last_login_ts,
        )


@dataclasses.dataclass
class AccountSession:
    """조회용 세션+계정. 저장소가 돌려준다."""

    account: Account
    created_ts: float
    last_seen_ts: float
    expires_ts: float


@dataclasses.dataclass
class Credentials:
    """로그인·비밀번호 확인용. 해시가 들어 있어 스냅샷(Account)과 따로 둔다."""

    id: int
    login_id: str
    password_hash: str


class AccountError(Exception):
    """계정 서비스 오류. status 로 HTTP 코드를 나른다 (main.py 가 한 핸들러로 받는다)."""

    status = 400


class Throttled(AccountError):
    status = 429


class BadCredentials(AccountError):
    status = 401


class WrongPassword(AccountError):
    status = 422


class SignupClosed(AccountError):
    status = 409


# ---------------------------------------------------------------------- 속도 제한

_THROTTLE_MSG = "로그인 시도가 너무 많다. 잠시 뒤 다시 한다"
_SIGNUP_MSG = "가입 신청이 너무 많다"
_SIGNUP_THROTTLE_MSG = "가입 신청이 너무 많다. 잠시 뒤 다시 한다"

# 아이디 규칙에 맞지 않는 로그인 아이디를 제한 표에서 모두 묶는 키. 그런 아이디는 어느 계정과도 맞지 않는데 아무
# 글자로나 만들 수 있어 아이디마다 키를 두면 표마다 10000개까지 쌓인다. 빈 문자열은 규칙에 맞을 수 없다
_OTHER_ID = ""
_PAIR_FAILS = 5
_PAIR_LOCK_S = 300.0
_IP_FAILS = 100
_IP_WINDOW_S = 600.0
_ID_FAILS = 100
_ID_WINDOW_S = 3600.0
_ID_LOCK_S = 900.0
# 가입 시도(성공이 아니라 시도)를 IP 마다 센다. 내부망 사용자가 DDNS 이름으로 오면 공유기 주소 하나로 보일 수 있어
# 넉넉히 둔다. 대기자 수 상한(_PENDING_CAP)이 따로 막는다
_SIGNUP_PER_IP = 50
_SIGNUP_WINDOW_S = 3600.0
_PENDING_CAP = 100
# 가입의 대기자 수 확인과 계정 만들기를 묶어 동시 가입이 _PENDING_CAP 을 넘지 못하게 한다. 대기자 수는 DB 의
# 것이라 모듈 전역(프로세스에 하나)이 맞다. 해시는 이 락 밖에서 한다
_SIGNUP_LOCK = threading.Lock()
_SESSION_CAP = 10
_CACHE_TTL_S = 5.0
_TOUCH_INTERVAL_S = 3600.0
_TABLE_CAP = 10_000


@dataclasses.dataclass
class _Pair:
    count: int = 0
    locked_until: float = 0.0


def _evict(table: dict) -> None:
    """키가 10000개를 넘으면 가장 먼저 들어온 것을 버린다."""
    while len(table) > _TABLE_CAP:
        table.pop(next(iter(table)))


def _count_in_window(table: dict[str, list[float]], key: str, now: float, window: float) -> int:
    """key 의 최근 window 초 안 기록 수. 지난 기록은 버리고 비면 키를 지운다."""
    stamps = table.get(key)
    if not stamps:
        return 0
    cutoff = now - window
    stamps[:] = [t for t in stamps if t > cutoff]
    if not stamps:
        del table[key]
        return 0
    return len(stamps)


def _record_in_window(table: dict[str, list[float]], key: str, now: float) -> None:
    if key not in table:
        table[key] = []
        _evict(table)
    table[key].append(now)


# ---------------------------------------------------------------------- 서비스


class AccountService:
    """해싱·세션·조회 캐시·속도 제한. 상태는 인스턴스에, 시계는 주입. app.state.accounts 에 하나 둔다."""

    def __init__(
        self,
        repo,
        clock: Callable[[], float],
        *,
        session_days: int,
        session_max_days: int,
    ) -> None:
        self.repo = repo
        self.clock = clock
        self.session_s = session_days * 86400.0
        self.session_max_s = session_max_days * 86400.0
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[Account | None, float]] = {}
        self._pairs: dict[tuple[str, str], _Pair] = {}
        self._ip_fails: dict[str, list[float]] = {}
        self._id_fails: dict[str, list[float]] = {}
        self._id_locks: dict[str, float] = {}
        self._signup_ips: dict[str, list[float]] = {}
        self._revoke_listeners: list[Callable[[int, str | None, str], None]] = []

    # ------------------------------------------------------------------ 종료 알림 (터미널용)

    def add_revoke_listener(self, callback: Callable[[int, str | None, str], None]) -> None:
        """세션이 지워지거나(로그아웃·만료) 계정의 역할이 바뀌거나 계정이 지워지거나 비밀번호가
        바뀌/재설정될 때 (account_id, token_hash 또는 None, reason) 으로 불린다. token_hash 가 None 이면
        그 계정의 모든 세션이 대상이다. 아무 스레드에서나 불릴 수 있다 (조회는 스레드풀에서 돈다).
        """
        self._revoke_listeners.append(callback)

    def _revoke(self, account_id: int, hashed: str | None, reason: str) -> None:
        for cb in self._revoke_listeners:
            try:
                cb(account_id, hashed, reason)
            except Exception:
                log.exception("세션 종료 알림 실패")

    def _clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    # ------------------------------------------------------------------ 조회 (current_account)

    def lookup(self, token: str) -> Account | None:
        """토큰 → 계정 스냅샷. 유효하지 않으면 None. 5초 캐시. 만료 세션은 지운다."""
        if not token:
            return None
        hashed = token_hash(token)
        now = self.clock()
        with self._lock:
            cached = self._cache.get(hashed)
            if cached is not None and now - cached[1] < _CACHE_TTL_S:
                return cached[0]
        account = self._db_lookup(hashed, now)
        with self._lock:
            self._cache[hashed] = (account, now)
            _evict(self._cache)
        return account

    def _db_lookup(self, hashed: str, now: float) -> Account | None:
        found = self.repo.session_lookup(hashed)
        if found is None:
            return None
        if found.expires_ts <= now:
            self.repo.delete_session(hashed)
            self._revoke(found.account.id, hashed, "expired")
            return None
        if now - found.last_seen_ts >= _TOUCH_INTERVAL_S:
            self.repo.touch_session(hashed, now, self._expiry(found.created_ts, now))
        return found.account

    def _expiry(self, created_ts: float, last_seen: float) -> float:
        """슬라이딩(마지막 사용 + session_days)과 절대(생성 + session_max_days) 중 이른 것."""
        return min(last_seen + self.session_s, created_ts + self.session_max_s)

    # ------------------------------------------------------------------ 세션 만들기

    def _issue(
        self, account_row_id: int, now: float, ip: str | None, user_agent: str | None
    ) -> str:
        token = secrets.token_urlsafe(32)
        self.repo.create_session(
            token_hash=token_hash(token),
            account_id=account_row_id,
            now=now,
            expires_ts=self._expiry(now, now),
            ip=ip,
            user_agent=user_agent,
            cap=_SESSION_CAP,
        )
        return token

    # ------------------------------------------------------------------ 가입·로그인·로그아웃

    def signup(
        self,
        *,
        login_id: str,
        password: str,
        name: str,
        affiliation: str,
        email: str | None,
        ip: str | None,
        user_agent: str | None,
    ) -> tuple[Account, str]:
        now = self.clock()
        with self._lock:
            # 확인과 같은 락 안에서 해시 전에 센다. 해시 뒤에 세면 동시 요청이 모두 확인을 지난다
            if (
                _count_in_window(self._signup_ips, ip or "", now, _SIGNUP_WINDOW_S)
                >= _SIGNUP_PER_IP
            ):
                raise Throttled(_SIGNUP_THROTTLE_MSG)
            _record_in_window(self._signup_ips, ip or "", now)
        if self.repo.count_pending() >= _PENDING_CAP:
            raise SignupClosed(_SIGNUP_MSG)
        if self.repo.account_by_login_id(login_id) is not None:
            raise Conflict(f"이미 쓰는 아이디다: {login_id}")
        password_hash = hash_password(password)
        with _SIGNUP_LOCK:
            if self.repo.count_pending() >= _PENDING_CAP:  # 해시하는 동안 다른 가입이 찼다
                raise SignupClosed(_SIGNUP_MSG)
            account = self.repo.create_account(
                login_id=login_id,
                password_hash=password_hash,
                name=name,
                affiliation=affiliation,
                email=email,
                role="pending",
                created_ts=now,
                approved_ts=None,
                approved_by=None,
            )
        token = self._issue(account.id, now, ip, user_agent)
        account = self.repo.account_by_id(account.id)  # last_login_ts 가 채워진 최신 스냅샷
        self._clear_cache()
        return account, token

    def login(
        self, *, login_id: str, password: str, ip: str | None, user_agent: str | None
    ) -> tuple[Account, str]:
        now = self.clock()
        # 아이디 규칙에 맞지 않으면(NUL 같은 제어 문자 포함) DB 에 묻지 않고 모르는 아이디처럼 답한다. 제한 표에는
        # 그런 아이디를 모두 한 키(_OTHER_ID)로 센다
        valid = _LOGIN_RE.fullmatch(login_id) is not None
        key = login_id if valid else _OTHER_ID
        self._check_login_throttle(key, ip, now)
        cred = self.repo.credentials_by_login_id(login_id) if valid else None
        ok = verify_password(password, cred.password_hash) if cred is not None else False
        if cred is None:
            _verify_dummy(password)  # 모르는 아이디도 같은 시간이 걸린다
        if not ok:
            self._record_login_failure(key, ip, now)
            raise BadCredentials("아이디 또는 비밀번호가 맞지 않다")
        self._record_login_success(key, ip)
        token = self._issue(cred.id, now, ip, user_agent)
        self._clear_cache()
        account = self.repo.account_by_id(cred.id)
        return account, token

    def logout(self, token: str) -> None:
        if not token:
            return
        hashed = token_hash(token)
        found = self.repo.session_lookup(hashed)
        self.repo.delete_session(hashed)
        self._clear_cache()
        if found is not None:
            self._revoke(found.account.id, hashed, "logout")

    # ------------------------------------------------------------------ 속도 제한 내부

    def _check_login_throttle(self, login_id: str, ip: str | None, now: float) -> None:
        with self._lock:
            pair = self._pairs.get((login_id, ip or ""))
            if pair is not None and pair.locked_until > now:
                raise Throttled(_THROTTLE_MSG)
            if _count_in_window(self._ip_fails, ip or "", now, _IP_WINDOW_S) >= _IP_FAILS:
                raise Throttled(_THROTTLE_MSG)
            locked = self._id_locks.get(login_id)
            if locked is not None:
                if locked > now:
                    raise Throttled(_THROTTLE_MSG)
                del self._id_locks[login_id]

    def _record_login_failure(self, login_id: str, ip: str | None, now: float) -> None:
        with self._lock:
            key = (login_id, ip or "")
            pair = self._pairs.get(key)
            if pair is None:
                pair = self._pairs[key] = _Pair()
                _evict(self._pairs)
            pair.count += 1
            if pair.count >= _PAIR_FAILS:
                pair.locked_until = now + _PAIR_LOCK_S
                pair.count = 0
            _record_in_window(self._ip_fails, ip or "", now)
            _record_in_window(self._id_fails, login_id, now)
            if _count_in_window(self._id_fails, login_id, now, _ID_WINDOW_S) >= _ID_FAILS:
                self._id_locks[login_id] = now + _ID_LOCK_S
                self._id_fails.pop(login_id, None)
                _evict(self._id_locks)

    def _record_login_success(self, login_id: str, ip: str | None) -> None:
        with self._lock:
            self._pairs.pop((login_id, ip or ""), None)

    # ------------------------------------------------------------------ 내 정보

    def update_profile(
        self, account_id: int, *, name: str, affiliation: str, email: str | None
    ) -> Account | None:
        account = self.repo.patch_account(
            account_id,
            {"name": name, "affiliation": affiliation, "email": email},
            now=self.clock(),
            actor_login=None,
        )
        self._clear_cache()
        return account

    def change_password(
        self,
        account_id: int,
        *,
        keep_token_hash: str,
        current_password: str,
        new_password: str,
        ip: str | None,
    ) -> None:
        cred = self.repo.credentials_by_id(account_id)
        now = self.clock()
        login_id = cred.login_id if cred else ""
        self._check_login_throttle(login_id, ip, now)  # 로그인처럼 해시 전에 본다
        if cred is None or not verify_password(current_password, cred.password_hash):
            # 현재 비밀번호 오류도 실패로 센다 (브루트포스 방지)
            self._record_login_failure(login_id, ip, now)
            raise WrongPassword("현재 비밀번호가 맞지 않다")
        self._record_login_success(login_id, ip)
        self.repo.set_password(account_id, hash_password(new_password))
        self.repo.delete_account_sessions(account_id, keep_token_hash=keep_token_hash)
        self._clear_cache()
        self._revoke(account_id, None, "password")

    # ------------------------------------------------------------------ 관리 (admin)

    def count_pending(self) -> int:
        return self.repo.count_pending()

    def admin_list(self) -> list[Account]:
        return self.repo.list_accounts()

    def admin_get(self, account_id: int) -> Account | None:
        return self.repo.account_by_id(account_id)

    def admin_patch(
        self, account_id: int, changes: dict, *, actor_login: str | None
    ) -> Account | None:
        account = self.repo.patch_account(
            account_id, changes, now=self.clock(), actor_login=actor_login
        )
        self._clear_cache()
        if account is not None and "role" in changes:
            # 세션은 그대로 둔다 (승인된 대기자가 다시 로그인하지 않게). 캐시를 비워 다음 조회가 새 역할을
            # 보고, 터미널에는 알려 지금 대기자면 닫게 한다
            self._revoke(account_id, None, "role")
        return account

    def admin_delete(self, account_id: int) -> bool:
        deleted = self.repo.delete_account(account_id)
        self._clear_cache()
        if deleted:
            self._revoke(account_id, None, "deleted")
        return deleted

    def admin_reset_password(self, account_id: int, new_password: str) -> bool:
        changed = self.repo.set_password(account_id, hash_password(new_password))
        if changed:
            self.repo.delete_account_sessions(account_id)
            self._clear_cache()
            self._revoke(account_id, None, "password_reset")
        return changed
