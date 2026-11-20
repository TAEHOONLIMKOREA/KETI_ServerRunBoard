"""저장소 계층 (repository 패턴). 엔진은 이 클래스만 알고 SQLAlchemy 를 모른다.

PostgreSQL 전용이다. 접속 정보는 settings.ini 에 있고, 테스트는 RUNBOARD_TEST_DB_URL 의 서버에 임시 DB 를 만든다.
"""

from __future__ import annotations

import dataclasses
import ipaddress
import logging
import math
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator
from contextlib import contextmanager

from pydantic import BaseModel, ValidationError
from sqlalchemy import case, create_engine, delete, exists, func, inspect, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError, StatementError
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from runboard_common.schemas import GpuReport, NodeInfo
from runboard_common.storage import StorageNodeInfo, StorageReport
from runboard_server.access import BUILTIN_NAME, BUILTIN_NOTE, GroupEntry, GroupNode
from runboard_server.accounts import Account, AccountSession, Credentials
from runboard_server.core.history import BUCKET_S, Point, Sample, aggregate, bucket_start
from runboard_server.core.sessions import Session, Workload
from runboard_server.core.state import GpuState, NodeState, free_name
from runboard_server.db.models import (
    AccountRow,
    AuthSessionRow,
    Base,
    GpuRow,
    GpuSample5mRow,
    GpuSampleRow,
    GroupMemberRow,
    GroupNodeRow,
    GroupRow,
    NodeRow,
    NoticeRow,
    ServiceRow,
    SessionRow,
    SshTargetRow,
    StorageCapacitySampleRow,
    StorageIoSampleRow,
    StorageNodeRow,
    StorageWatchedContainerRow,
    UserRow,
    WorkloadRow,
)
from runboard_server.errors import Conflict, Invalid
from runboard_server.notices import NoticeEntry, NoticeFields
from runboard_server.registry import (
    Registry,
    ServiceEntry,
    ServiceFields,
    UserEntry,
    UserFields,
)
from runboard_server.storage.detector import RATES
from runboard_server.storage.history import CapacitySample, IoSample
from runboard_server.storage.state import StorageNodeState
from runboard_server.terminal.target import SshTarget

log = logging.getLogger(__name__)

_WORKLOAD_FIELDS = [f.name for f in dataclasses.fields(Workload) if f.name != "dirty"]
_SESSION_FIELDS = [f.name for f in dataclasses.fields(Session) if f.name != "dirty"]
_SAMPLE_COLUMNS = [getattr(GpuSampleRow, f.name) for f in dataclasses.fields(Sample)]
_POINT_FIELDS = [f.name for f in dataclasses.fields(Point) if f.name != "ts"]  # 5분 행의 값 열

# create_all 은 기존 표에 열을 더하지 않는다. 나중에 생긴 열은 전부 NULL 허용이라 ADD COLUMN 만 하면 된다
_ADDED_COLUMNS = {
    "nodes": {"hostname": "VARCHAR(64)", "display_name": "VARCHAR(64)", "seq": "INTEGER"},
    "gpu_samples": {"occupied": "BOOLEAN"},
    "users": {"account_id": "INTEGER REFERENCES accounts(id) ON DELETE SET NULL"},
}


def _bucket_bound(ts: float) -> int:
    """bucket_ts(정수 열)와 비교할 경계. 실수와 비교하면 PostgreSQL 이 열 쪽을 바꿔 인덱스를 못 쓴다.

    정수 b 에 대해 b < ts 와 b < ceil(ts), b >= ts 와 b >= ceil(ts) 는 같은 뜻이다.
    """
    return math.ceil(ts)


def _workload_row(w: Workload) -> WorkloadRow:
    return WorkloadRow(**{f: getattr(w, f) for f in _WORKLOAD_FIELDS})


def _session_row(s: Session) -> SessionRow:
    return SessionRow(**{f: getattr(s, f) for f in _SESSION_FIELDS})


def _row_fault(exc: Exception) -> bool:
    """그 행의 값 탓인 실패인가. 다시 해도 같으므로 그 행만 건너뛴다.

    제약 위반(IntegrityError), DB 가 받지 않는 값(DataError), DB 에 보내기 전에 값을 바꾸다 난 예외가 그렇다.
    짝 없는 서로게이트(JSON 의 "\\udcff")는 psycopg 가 UnicodeEncodeError 를 감싸지 않고 그대로 올린다. 이런 행을
    돌려주면 다음 저장마다 다시 실패해 모든 노드의 저장이 멈춘다. 연결 끊김, 권한·스키마 문제 같은 나머지 DB
    오류와 SQLAlchemy 자체 오류는 행 탓이 아니다.
    """
    if isinstance(exc, (IntegrityError, DataError)):
        return True
    if isinstance(exc, DBAPIError):
        return False
    if isinstance(exc, StatementError):  # 바인드 값 처리에서 난 예외를 SQLAlchemy 가 감싼 것
        exc = exc.orig
    return isinstance(exc, (ValueError, TypeError))


def _text(value: str | None) -> str | None:
    """에이전트가 보낸 글자에서 NUL 을 뺀다. PostgreSQL 글자 열은 NUL 을 받지 않는다 (JSON 열은 받는다)."""
    return value.replace("\x00", "") if value else value


def _ip(value: str | None) -> str | None:
    """IP 주소로 읽히는 값만. 이름(호스트명)이나 다른 글자는 None."""
    if not value:
        return None
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return None
    return value


def _storage_report(row: StorageNodeRow) -> StorageReport | None:
    """storage_nodes 행의 마지막 보고. 없거나 지금 스키마로 읽을 수 없으면 경고를 남기고 행의 열(호스트명·IP·
    부팅 ID·에이전트 버전)만으로 빈 보고를 만들어 화면 이름·순번을 지킨다. 그것도 안 되면 None (행을 건너뛴다).
    """
    if row.last_report is not None:
        try:
            return StorageReport.model_validate(row.last_report)
        except ValidationError as exc:
            log.warning("storage_nodes 행 %s 의 마지막 보고를 읽을 수 없다: %s", row.key, exc)
    hostname = row.hostname or row.key
    try:
        return StorageReport(
            node=StorageNodeInfo(
                name=hostname,
                node_id=None if row.key == hostname else row.key,
                ip=row.ip,
                boot_id=row.boot_id or "unknown",
                agent_version=row.agent_version or "?",
                measured_ts=row.last_measured_ts,
            )
        )
    except ValidationError as exc:
        log.warning("storage_nodes 행을 건너뛴다 (값이 올바르지 않다): %s", exc)
        return None


def _ssh_target(row: SshTargetRow) -> SshTarget:
    return SshTarget(
        kind=row.kind,
        key=row.key,
        host=row.host,
        port=row.port,
        host_key=row.host_key,
        fingerprint=row.fingerprint,
        key_seen_ts=row.key_seen_ts,
    )


def _delete_ssh_target(kind: str, key: str):
    return delete(SshTargetRow).where(SshTargetRow.kind == kind, SshTargetRow.key == key)


def _delete_group_nodes(kind: str, key: str):
    """노드를 지울 때 그 노드의 그룹 배정도 지운다 (같은 식별자로 다시 등록되는 노드가 권한을 이어받지 않게)."""
    return delete(GroupNodeRow).where(GroupNodeRow.kind == kind, GroupNodeRow.node_key == key)


BUILTIN_MEMBERS = "'전체' 그룹에는 승인된 계정이 모두 들어 있다. 구성원을 따로 정하지 않는다"


def _missing_accounts(db: OrmSession, account_ids: Collection[int]) -> None:
    """없는 계정 id 가 있으면 Invalid (422)."""
    if not account_ids:
        return
    found = set(db.scalars(select(AccountRow.id).where(AccountRow.id.in_(account_ids))))
    missing = sorted(set(account_ids) - found)
    if missing:
        raise Invalid(f"없는 계정이다: {missing[0]}")


def _entries(model: type[BaseModel], rows: Iterable) -> list:
    """DB 행을 등록 정보·공지 모델로. 손으로 고쳐 값이 틀린 행은 경고만 남기고 건너뛴다."""
    out = []
    for row in rows:
        try:
            out.append(model.model_validate(row, from_attributes=True))
        except ValidationError as exc:
            log.warning("%s 행을 건너뛴다 (값이 올바르지 않다): %s", row.__tablename__, exc)
    return out


class Repository:
    def __init__(self, db_url: str) -> None:
        self.db_url = db_url
        # DB 가 재시작하면 풀의 연결이 끊겨 있다. 꺼낼 때 확인해서 저장이 한 번 실패하는 것을 막는다
        self.engine = create_engine(db_url, future=True, pool_pre_ping=True)
        Base.metadata.create_all(self.engine)
        self._migrate()
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    def close(self) -> None:
        self.engine.dispose()

    def _migrate(self) -> None:
        """create_all 은 기존 표를 바꾸지 않는다. Alembic 은 쓰지 않고 필요한 변경을 여기서 한다.

        빠진 열(_ADDED_COLUMNS)을 더하고, 옛 세션 키 유일 제약(uq_session_key)과 없앤 계정 매핑 표
        (account_mappings)를 지우고, 없는 인덱스를 만든다.
        """
        insp = inspect(self.engine)
        missing: list[tuple[str, str, str]] = []
        for table, wanted in _ADDED_COLUMNS.items():
            existing = {c["name"] for c in insp.get_columns(table)}
            missing += [(table, col, ddl) for col, ddl in wanted.items() if col not in existing]
        old_key = any(
            c["name"] == "uq_session_key" for c in insp.get_unique_constraints("gpu_sessions")
        )
        old_mappings = insp.has_table("account_mappings")
        with self.engine.begin() as conn:
            for table, col, ddl in missing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
            if old_key:  # 끝난 세션까지 막던 유일 제약 → 열린 세션만 막는 부분 인덱스
                conn.execute(text("ALTER TABLE gpu_sessions DROP CONSTRAINT uq_session_key"))
            if old_mappings:
                conn.execute(text("DROP TABLE account_mappings"))
        for table in Base.metadata.sorted_tables:
            for index in table.indexes:
                index.create(self.engine, checkfirst=True)
        if missing:
            log.info("표에 열 추가: %s", ", ".join(f"{t}.{col}" for t, col, _ in missing))
        if old_key:
            log.info("gpu_sessions 세션 키 유일 제약을 열린 세션에만 건다")
        if old_mappings:
            log.info("계정 매핑 표(account_mappings)를 지운다. 계정 매핑 기능은 없어졌다")

    # ------------------------------------------------------------------ 노드·GPU·샘플

    def upsert_node(self, node: NodeState) -> None:
        with self._sessions.begin() as db:
            row = db.get(NodeRow, node.key) or NodeRow(name=node.key, first_seen=node.first_seen)
            row.hostname = node.info.name
            row.display_name = node.display_name
            row.seq = node.seq
            row.ip = node.info.ip
            row.boot_id = node.info.boot_id
            row.driver_version = node.info.driver_version
            row.cuda_version = node.info.cuda_version
            row.agent_version = node.info.agent_version
            row.last_received_ts = node.received_ts
            row.last_measured_ts = node.measured_ts
            row.clock_skew_s = node.clock_skew_s
            row.conn_status = node.conn_status
            db.add(row)
            for uuid, gpu in node.gpus.items():
                grow = db.get(GpuRow, uuid) or GpuRow(uuid=uuid, first_seen=gpu.first_seen)
                grow.node_name = node.key
                grow.index = gpu.report.index
                grow.name = gpu.report.name
                grow.memory_total_mb = gpu.report.mem_total_mb
                grow.mig_enabled = gpu.report.mig_enabled
                db.add(grow)

    def update_node_status(self, name: str, status: str) -> None:
        with self._sessions.begin() as db:
            row = db.get(NodeRow, name)
            if row is not None:
                row.conn_status = status

    def insert_samples(
        self, node: NodeState, ts: float, received_ts: float, busy: Collection[str]
    ) -> int:
        """busy 는 지금 열린 세션이 있는 GPU 의 uuid. 샘플의 occupied 가 된다."""
        rows = [
            GpuSampleRow(
                gpu_uuid=uuid,
                ts=ts,
                received_ts=received_ts,
                util_gpu=g.report.util_gpu,
                util_mem=g.report.util_mem,
                mem_used_mb=g.report.mem_used_mb,
                temp_c=g.report.temp_c,
                power_w=g.report.power_w,
                occupied=uuid in busy,
            )
            for uuid, g in node.gpus.items()
        ]
        if rows:
            with self._sessions.begin() as db:
                db.add_all(rows)
        return len(rows)

    # ------------------------------------------------------------------ 작업·세션

    def save(self, workloads: Iterable[Workload], sessions: Iterable[Session]) -> None:
        """작업, 끝난 세션, 나머지 세션 순서로 한 트랜잭션에 쓴다.

        열린 세션의 유일 인덱스(uq_session_open_key)는 문장마다 검사한다. 같은 프로세스의 옛 세션을 끝내는
        UPDATE 가 새 세션의 INSERT 보다 먼저 나가야 한다 (다른 노드가 이어받을 때, 돌려받은 종료와 다시
        나타난 프로세스가 함께 올 때). 그래서 끝난 세션까지 쓰고 flush 한 뒤 나머지를 쓴다. 세션의 작업과
        돌려받은 옛 종료는 SessionTracker.take_dirty 가 늘 같은 저장에 함께 낸다.

        행 탓인 실패(_row_fault)면 같은 순서로 한 행씩 다시 쓰고 그래도 안 되는 행만 건너뛴다 (_save_each).
        다른 실패(연결 끊김 등)는 그대로 올린다. 엔진이 꺼낸 것을 전부 tracker 에 돌려준다.
        """
        workloads = list(workloads)
        sessions = list(sessions)
        if not workloads and not sessions:
            return
        first = [_workload_row(w) for w in workloads]
        first += [_session_row(s) for s in sessions if s.status == "ended"]
        rest = [_session_row(s) for s in sessions if s.status != "ended"]
        try:
            with self._sessions.begin() as db:
                for row in first:
                    db.merge(row)
                db.flush()
                for row in rest:
                    db.merge(row)
        except Exception as exc:
            if not _row_fault(exc):
                raise
            self._save_each(first + rest)

    def _save_each(self, rows: list[WorkloadRow | SessionRow]) -> None:
        """한 트랜잭션 안에서 행마다 savepoint 를 두고 쓴다. 행 탓으로 실패하는 행은 경고를 남기고 건너뛴다.

        그 행의 값 탓이라 다시 해도 같으므로 건너뛴 행은 돌려주지 않는다. 열린 세션은 다음 보고 때 다시
        dirty 가 되어 또 시도한다. 세션의 작업 행을 건너뛰었으면 그 세션도 외래 키 위반으로 건너뛴다.
        다른 실패(연결 끊김 등)는 아무것도 쓰지 않고 올린다.
        """
        with self._sessions.begin() as db:
            for row in rows:
                try:
                    with db.begin_nested():
                        db.merge(row)
                except Exception as exc:
                    if not _row_fault(exc):
                        raise
                    log.warning(
                        "%s 행을 쓰지 못해 건너뛴다 (id %s): %s",
                        row.__tablename__,
                        row.id,
                        getattr(exc, "orig", None) or exc,
                    )

    def load_nodes(self, prefix: str = "Server_") -> list[NodeState]:
        """재시작 복원용: 알려진 노드 전부. GPU 는 마지막 샘플 값으로 채우고 연결 상태는 끊김으로 둔다.

        에이전트가 한 번이라도 보고한 노드는 서버가 재시작돼도 사라지지 않고 '비활성화' 로 남는다.
        화면 이름이 없는 행(열을 추가하기 전 데이터)은 처음 본 순서대로 Server_n 을 붙여 저장한다.
        """
        out: list[NodeState] = []
        with self._sessions.begin() as db:
            rows = db.scalars(select(NodeRow).order_by(NodeRow.first_seen, NodeRow.name)).all()
            next_seq = max((r.seq or 0 for r in rows), default=0) + 1
            taken = {x for r in rows for x in (r.display_name, r.name, r.hostname) if x}
            for n in rows:
                if n.seq is None or not n.display_name:
                    n.seq = next_seq
                    n.display_name = free_name(prefix, next_seq, taken)
                    taken.add(n.display_name)
                    next_seq += 1
                hostname = n.hostname or n.name
                info = NodeInfo(
                    name=hostname,
                    node_id=None if n.name == hostname else n.name,
                    ip=n.ip,
                    boot_id=n.boot_id or "unknown",
                    driver_version=n.driver_version,
                    cuda_version=n.cuda_version,
                    agent_version=n.agent_version or "?",
                    measured_ts=n.last_measured_ts,
                )
                node = NodeState(
                    key=n.name,
                    info=info,
                    first_seen=n.first_seen,
                    received_ts=n.last_received_ts,
                    measured_ts=n.last_measured_ts,
                    ts=n.last_measured_ts,
                    clock_skew_s=n.clock_skew_s,
                    conn_status="offline",
                    display_name=n.display_name,
                    seq=n.seq,
                )
                gpu_rows = db.scalars(
                    select(GpuRow).where(GpuRow.node_name == n.name).order_by(GpuRow.index)
                ).all()
                for g in gpu_rows:
                    s = db.scalars(
                        select(GpuSampleRow)
                        .where(GpuSampleRow.gpu_uuid == g.uuid)
                        .order_by(GpuSampleRow.ts.desc())
                        .limit(1)
                    ).first()
                    report = GpuReport(
                        index=g.index,
                        uuid=g.uuid,
                        name=g.name,
                        mem_total_mb=g.memory_total_mb,
                        mem_used_mb=s.mem_used_mb if s else None,
                        util_gpu=s.util_gpu if s else None,
                        util_mem=s.util_mem if s else None,
                        temp_c=s.temp_c if s else None,
                        power_w=s.power_w if s else None,
                        mig_enabled=g.mig_enabled,
                    )
                    node.gpus[g.uuid] = GpuState(report=report, first_seen=g.first_seen)
                out.append(node)
        out.sort(key=lambda n: (n.seq or 0, n.key))
        return out

    def load_open(self) -> tuple[list[Workload], list[Session]]:
        """재시작 복원용: 끝나지 않은 작업·세션."""
        with self._sessions() as db:
            wrows = db.scalars(select(WorkloadRow).where(WorkloadRow.status != "ended")).all()
            srows = db.scalars(select(SessionRow).where(SessionRow.status != "ended")).all()
        workloads = [Workload(**{f: getattr(r, f) for f in _WORKLOAD_FIELDS}) for r in wrows]
        sessions = [Session(**{f: getattr(r, f) for f in _SESSION_FIELDS}) for r in srows]
        return workloads, sessions

    # ------------------------------------------------------------------ 등록 정보 (관리 API)

    def load_registry(self) -> Registry:
        with self._sessions() as db:
            users = db.scalars(select(UserRow).order_by(UserRow.position, UserRow.username)).all()
            services = db.scalars(select(ServiceRow).order_by(ServiceRow.id)).all()
            return Registry(
                users=_entries(UserEntry, users),
                services=_entries(ServiceEntry, services),
            )

    @contextmanager
    def _writing(self) -> Iterator[OrmSession]:
        """관리 쓰기 트랜잭션. API 가 먼저 검사하므로 제약 위반은 동시에 고친 경우뿐이다. 409 로 돌려준다.

        DB 가 받지 않는 값(DataError)은 422 로 돌려준다. 공지와 노드 화면 이름의 제어 문자는 입력 모델이 먼저
        막고(registry.check_chars), 등록 정보 문자열과 경로의 사용자 이름에 든 NUL 이 여기까지 온다.
        """
        try:
            with self._sessions.begin() as db:
                yield db
        except IntegrityError as exc:
            log.warning("등록 정보 제약 위반: %s", exc.orig)
            raise Conflict("다른 요청과 겹쳤다. 목록을 새로 읽고 다시 한다") from exc
        except DataError as exc:
            log.warning("DB 가 받지 않는 값: %s", exc.orig)
            raise Invalid("DB 에 넣을 수 없는 값이다 (NUL 같은 제어 문자 등)") from exc

    def _update(self, model, key, values: dict) -> bool:
        """기본 키는 바꾸지 않는다. 호출하는 쪽이 values 에서 뺀다."""
        with self._writing() as db:
            row = db.get(model, key)
            if row is None:
                return False
            for name, value in values.items():
                setattr(row, name, value)
            return True

    def _delete(self, model, key) -> bool:
        with self._writing() as db:
            row = db.get(model, key)
            if row is None:
                return False
            db.delete(row)
            return True

    def add_user(self, user: UserEntry) -> None:
        """맨 뒤에 붙인다 (색 순서도 맨 뒤). 로그인 계정은 잇지 않는다 (link_user_account)."""
        with self._writing() as db:
            last = db.scalar(select(func.max(UserRow.position)))
            row = UserRow(**user.model_dump(exclude={"account_id"}))
            row.position = 0 if last is None else last + 1
            db.add(row)

    def update_user(self, username: str, fields: UserFields) -> bool:
        return self._update(UserRow, username, fields.model_dump(exclude={"username"}))

    def link_user_account(self, username: str, account_id: int | None) -> bool:
        """사용자에 로그인 계정을 잇는다 (None 이면 끊는다). 없는 사용자면 False.

        없는 계정이면 Invalid, 그 계정이 다른 사용자에 이어져 있으면 Conflict. 계정 하나에 사용자 하나다.
        """
        with self._writing() as db:
            row = db.get(UserRow, username)
            if row is None:
                return False
            if account_id is not None:
                _missing_accounts(db, [account_id])
                other = db.scalar(
                    select(UserRow.username).where(
                        UserRow.account_id == account_id, UserRow.username != username
                    )
                )
                if other is not None:
                    raise Conflict(f"{other} 사용자에 이미 연결된 계정이다")
            row.account_id = account_id
            return True

    def delete_user(self, username: str) -> bool:
        """담당 서비스는 담당자가 비워진다 (외래 키)."""
        return self._delete(UserRow, username)

    def reorder_users(self, usernames: list[str]) -> bool:
        """usernames 순서로 색 순서를 다시 매긴다. 목록이 지금 사용자 전체와 다르면 False."""
        with self._writing() as db:
            rows = {r.username: r for r in db.scalars(select(UserRow)).all()}
            if len(usernames) != len(rows) or set(usernames) != set(rows):
                return False
            for position, username in enumerate(usernames):
                rows[username].position = position
            return True

    def add_service(self, service: ServiceFields) -> int:
        with self._writing() as db:
            row = ServiceRow(**service.model_dump(exclude={"id"}))
            db.add(row)
            db.flush()
            return row.id

    def update_service(self, service_id: int, service: ServiceFields) -> bool:
        return self._update(ServiceRow, service_id, service.model_dump(exclude={"id"}))

    def delete_service(self, service_id: int) -> bool:
        return self._delete(ServiceRow, service_id)

    # ------------------------------------------------------------------ 서버별 권한 (access.py, 관리 API)

    def load_groups(self) -> list[GroupEntry]:
        """그룹 전부와 구성원·노드. 손으로 고쳐 값이 틀린 노드 행은 경고만 남기고 건너뛴다."""
        with self._sessions() as db:
            rows = db.scalars(select(GroupRow).order_by(GroupRow.id)).all()
            members: dict[int, list[int]] = defaultdict(list)
            for group_id, account_id in db.execute(
                select(GroupMemberRow.group_id, GroupMemberRow.account_id).order_by(
                    GroupMemberRow.account_id
                )
            ):
                members[group_id].append(account_id)
            nodes: dict[int, list[GroupNode]] = defaultdict(list)
            for r in db.scalars(
                select(GroupNodeRow).order_by(GroupNodeRow.kind, GroupNodeRow.node_key)
            ):
                try:
                    nodes[r.group_id].append(GroupNode(kind=r.kind, key=r.node_key, level=r.level))
                except ValidationError as exc:
                    log.warning("group_nodes 행을 건너뛴다 (값이 올바르지 않다): %s", exc)
            return [
                GroupEntry(
                    id=r.id,
                    name=r.name,
                    note=r.note,
                    builtin=bool(r.builtin),
                    created_ts=r.created_ts,
                    member_ids=[] if r.builtin else members[r.id],
                    nodes=nodes[r.id],
                )
                for r in rows
            ]

    def ensure_builtin_group(self, now: float) -> tuple[int, int] | None:
        """'전체' 그룹이 없으면 만든다. 이미 있으면 None.

        그룹이 하나도 없던 DB(서버별 권한이 생기기 전의 DB, 빈 DB)면 그때 있던 노드를 모두 사용 수준으로 넣고
        (GPU 노드 수, 스토리지 노드 수)를 돌려준다. 올린 직후의 화면이 전과 같게 하려는 것이다. 그 뒤로 처음 보고하는
        노드는 미배정이다. 같은 이름의 보통 그룹이 있으면(DB 를 손으로 고친 경우) 그 그룹을 '전체' 그룹으로 바꾼다.
        """
        with self._sessions.begin() as db:
            if db.scalar(select(GroupRow.id).where(GroupRow.builtin.is_(True)).limit(1)):
                return None
            named = db.scalar(select(GroupRow).where(GroupRow.name == BUILTIN_NAME))
            if named is not None:
                log.warning("'%s' 그룹을 승인된 계정 모두의 그룹으로 바꾼다", BUILTIN_NAME)
                named.builtin = True
                db.execute(delete(GroupMemberRow).where(GroupMemberRow.group_id == named.id))
                return (0, 0)
            first = not db.scalar(select(func.count()).select_from(GroupRow))
            row = GroupRow(name=BUILTIN_NAME, note=BUILTIN_NOTE, builtin=True, created_ts=now)
            db.add(row)
            db.flush()
            if not first:
                return (0, 0)
            gpu = list(db.scalars(select(NodeRow.name).order_by(NodeRow.name)))
            storage = list(db.scalars(select(StorageNodeRow.key).order_by(StorageNodeRow.key)))
            db.add_all(
                GroupNodeRow(
                    group_id=row.id,
                    kind=kind,
                    node_key=key,
                    level="use",
                    added_ts=now,
                    added_by=None,
                )
                for kind, keys in (("gpu", gpu), ("storage", storage))
                for key in keys
            )
            return (len(gpu), len(storage))

    def create_group(self, name: str, note: str | None, now: float) -> GroupEntry:
        with self._writing() as db:
            row = GroupRow(name=name, note=note, builtin=False, created_ts=now)
            db.add(row)
            db.flush()
            return GroupEntry(id=row.id, name=name, note=note, builtin=False, created_ts=now)

    def update_group(self, group_id: int, name: str, note: str | None) -> bool:
        """이름·메모를 바꾼다. '전체' 그룹의 이름은 바꾸지 못한다 (Conflict). 없는 그룹이면 False."""
        with self._writing() as db:
            row = db.get(GroupRow, group_id)
            if row is None:
                return False
            if row.builtin and name != row.name:
                raise Conflict(f"'{row.name}' 그룹의 이름은 바꿀 수 없다")
            row.name = name
            row.note = note
            return True

    def delete_group(self, group_id: int) -> bool:
        """구성원·노드 배정은 외래 키로 함께 지워진다. '전체' 그룹은 지우지 못한다 (Conflict)."""
        with self._writing() as db:
            row = db.get(GroupRow, group_id)
            if row is None:
                return False
            if row.builtin:
                raise Conflict(f"'{row.name}' 그룹은 지울 수 없다")
            db.delete(row)
            return True

    def set_group_members(
        self, group_id: int, account_ids: Collection[int], now: float, actor_login: str | None
    ) -> bool:
        """구성원을 account_ids 로 바꾼다. 없는 그룹이면 False, 없는 계정이면 Invalid, '전체' 그룹이면 Conflict."""
        wanted = set(account_ids)
        with self._writing() as db:
            row = db.get(GroupRow, group_id)
            if row is None:
                return False
            if row.builtin:
                raise Conflict(BUILTIN_MEMBERS)
            _missing_accounts(db, wanted)
            have = set(
                db.scalars(
                    select(GroupMemberRow.account_id).where(GroupMemberRow.group_id == group_id)
                )
            )
            if have - wanted:
                db.execute(
                    delete(GroupMemberRow).where(
                        GroupMemberRow.group_id == group_id,
                        GroupMemberRow.account_id.in_(have - wanted),
                    )
                )
            db.add_all(
                GroupMemberRow(group_id=group_id, account_id=a, added_ts=now, added_by=actor_login)
                for a in sorted(wanted - have)
            )
            return True

    def set_group_nodes(
        self, group_id: int, nodes: Iterable[GroupNode], now: float, actor_login: str | None
    ) -> bool:
        """그룹의 노드와 수준을 nodes 로 바꾼다. 남는 노드의 배정 시각은 그대로다. 없는 그룹이면 False.

        노드가 있는지는 관리 API 가 엔진 락 안에서 본다 (노드 삭제와 엇갈리지 않게).
        """
        wanted = {(n.kind, n.key): n.level for n in nodes}
        with self._writing() as db:
            if db.get(GroupRow, group_id) is None:
                return False
            current = {
                (r.kind, r.node_key): r
                for r in db.scalars(select(GroupNodeRow).where(GroupNodeRow.group_id == group_id))
            }
            for node, r in current.items():
                if node not in wanted:
                    db.delete(r)
                elif r.level != wanted[node]:
                    r.level = wanted[node]
            db.add_all(
                GroupNodeRow(
                    group_id=group_id,
                    kind=kind,
                    node_key=key,
                    level=level,
                    added_ts=now,
                    added_by=actor_login,
                )
                for (kind, key), level in wanted.items()
                if (kind, key) not in current
            )
            return True

    # ------------------------------------------------------------------ 공지 (관리 API)

    def load_notices(self) -> list[NoticeEntry]:
        """기한이 지난 것까지 전부, 등록 순."""
        with self._sessions() as db:
            return _entries(NoticeEntry, db.scalars(select(NoticeRow).order_by(NoticeRow.id)).all())

    def add_notice(self, notice: NoticeFields, created_ts: float) -> NoticeEntry:
        with self._writing() as db:
            row = NoticeRow(**notice.model_dump(), created_ts=created_ts)
            db.add(row)
            db.flush()
            return NoticeEntry.model_validate(row, from_attributes=True)

    def update_notice(self, notice_id: int, notice: NoticeFields) -> NoticeEntry | None:
        """내용·수준·기한을 바꾼다. 등록 시각(배너 순서)은 그대로다. 없는 공지면 None."""
        with self._writing() as db:
            row = db.get(NoticeRow, notice_id)
            if row is None:
                return None
            for name, value in notice.model_dump().items():
                setattr(row, name, value)
            return NoticeEntry.model_validate(row, from_attributes=True)

    def delete_notice(self, notice_id: int) -> bool:
        return self._delete(NoticeRow, notice_id)

    # ------------------------------------------------------------------ 노드 관리

    def rename_node(self, key: str, display_name: str) -> None:
        """DB 가 받지 않는 이름이면 Invalid. 엔진은 이것이 성공한 뒤에 메모리 이름을 바꾼다."""
        with self._writing() as db:
            row = db.get(NodeRow, key)
            if row is not None:
                row.display_name = display_name

    def delete_node(self, key: str) -> None:
        """nodes·gpus 행과 터미널 접속 정보(ssh_targets)·그룹 배정(group_nodes)을 지운다. 작업·세션·샘플은 이력이라 남긴다.

        같은 식별자로 다시 등록되는 노드가 옛 주소·호스트 키·권한을 이어받지 않게 한 트랜잭션에서 지운다.
        """
        with self._sessions.begin() as db:
            db.execute(delete(GpuRow).where(GpuRow.node_name == key))
            db.execute(delete(NodeRow).where(NodeRow.name == key))
            db.execute(_delete_ssh_target("gpu", key))
            db.execute(_delete_group_nodes("gpu", key))

    # ------------------------------------------------------------------ 스토리지 노드 (storage/)

    def upsert_storage_node(self, node: StorageNodeState) -> None:
        """노드 행과 마지막 보고 전체(last_report)를 쓴다."""
        info = node.report.node
        with self._sessions.begin() as db:
            row = db.get(StorageNodeRow, node.key) or StorageNodeRow(
                key=node.key, first_seen=node.first_seen
            )
            row.hostname = info.name
            row.display_name = node.display_name
            row.seq = node.seq
            row.ip = _ip(info.ip)
            row.boot_id = _text(info.boot_id)
            row.agent_version = _text(info.agent_version)
            row.last_received_ts = node.received_ts
            row.last_measured_ts = node.measured_ts
            row.clock_skew_s = node.clock_skew_s
            row.conn_status = node.conn_status
            row.last_report = node.report.model_dump(mode="json")
            db.add(row)

    def update_storage_node_status(self, key: str, status: str) -> None:
        with self._sessions.begin() as db:
            row = db.get(StorageNodeRow, key)
            if row is not None:
                row.conn_status = status

    def load_storage_nodes(self) -> list[StorageNodeState]:
        """재시작 복원용: 알려진 스토리지 노드 전부. 마지막 보고로 값을 채우고 연결 상태는 끊김으로 둔다."""
        out: list[StorageNodeState] = []
        with self._sessions() as db:
            rows = db.scalars(select(StorageNodeRow).order_by(StorageNodeRow.first_seen)).all()
        for row in rows:
            report = _storage_report(row)
            if report is None:
                continue
            out.append(
                StorageNodeState(
                    key=row.key,
                    report=report,
                    first_seen=row.first_seen,
                    received_ts=row.last_received_ts,
                    measured_ts=row.last_measured_ts,
                    clock_skew_s=row.clock_skew_s or 0.0,
                    conn_status="offline",
                    display_name=row.display_name,
                    seq=row.seq,
                )
            )
        out.sort(key=lambda n: (n.seq or 0, n.key))
        return out

    def rename_storage_node(self, key: str, display_name: str) -> None:
        """DB 가 받지 않는 이름이면 Invalid. 엔진은 이것이 성공한 뒤에 메모리 이름을 바꾼다."""
        with self._writing() as db:
            row = db.get(StorageNodeRow, key)
            if row is not None:
                row.display_name = display_name

    def delete_storage_node(self, key: str) -> None:
        """노드 행과 터미널 접속 정보(ssh_targets)·그룹 배정(group_nodes)·감시 대상 컨테이너를 한 트랜잭션에서
        지운다. 5분 버킷은 이력이라 보존 기간까지 남긴다.
        """
        with self._sessions.begin() as db:
            db.execute(delete(StorageNodeRow).where(StorageNodeRow.key == key))
            db.execute(_delete_ssh_target("storage", key))
            db.execute(_delete_group_nodes("storage", key))
            db.execute(
                delete(StorageWatchedContainerRow).where(StorageWatchedContainerRow.node_key == key)
            )

    def load_watched_containers(self) -> dict[str, frozenset[str]]:
        """노드 식별자 → 감시 대상 컨테이너 이름."""
        out: dict[str, set[str]] = defaultdict(set)
        with self._sessions() as db:
            for row in db.scalars(select(StorageWatchedContainerRow)):
                out[row.node_key].add(row.name)
        return {key: frozenset(names) for key, names in out.items()}

    def set_watched_containers(
        self, key: str, names: Collection[str], now: float, by: str | None
    ) -> frozenset[str]:
        """노드의 감시 대상을 names 로 바꾼다. 남는 이름의 켠 시각·사람은 그대로 둔다."""
        wanted = set(names)
        with self._writing() as db:
            rows = {
                r.name: r
                for r in db.scalars(
                    select(StorageWatchedContainerRow).where(
                        StorageWatchedContainerRow.node_key == key
                    )
                )
            }
            for name, row in rows.items():
                if name not in wanted:
                    db.delete(row)
            for name in sorted(wanted - set(rows)):
                db.add(
                    StorageWatchedContainerRow(node_key=key, name=name, added_ts=now, added_by=by)
                )
        return frozenset(wanted)

    def write_storage_bucket(
        self,
        node: str,
        bucket_ts: int,
        capacity: dict[str, tuple[int, int]],
        rates: dict[str, float | None],
        samples: int,
    ) -> None:
        """스토리지 노드의 5분 버킷 하나 (용량 행마다 used·free, 노드 속도 평균). 있으면 덮어쓴다.

        값 탓인 실패(_row_fault: BIGINT 를 넘는 바이트 수, NUL 이 든 마운트 등)는 다시 해도 같으므로 경고만
        남기고 버린다. 그래야 엔진이 버킷을 비우고 다음 버킷으로 넘어간다. 나머지 실패(연결 끊김 등)는 올린다.
        """
        cap_rows = [
            {
                "node": node,
                "bucket_ts": bucket_ts,
                "cap_id": cap_id,
                "used_bytes": u,
                "free_bytes": f,
            }
            for cap_id, (u, f) in capacity.items()
        ]
        io_row = {"node": node, "bucket_ts": bucket_ts, **rates, "samples": samples}
        cap_stmt = pg_insert(StorageCapacitySampleRow)
        cap_stmt = cap_stmt.on_conflict_do_update(
            index_elements=["node", "bucket_ts", "cap_id"],
            set_={f: cap_stmt.excluded[f] for f in ("used_bytes", "free_bytes")},
        )
        io_stmt = pg_insert(StorageIoSampleRow)
        io_stmt = io_stmt.on_conflict_do_update(
            index_elements=["node", "bucket_ts"],
            set_={f: io_stmt.excluded[f] for f in (*RATES, "samples")},
        )
        try:
            with self.engine.begin() as conn:
                if cap_rows:
                    conn.execute(cap_stmt, cap_rows)
                conn.execute(io_stmt, [io_row])
        except Exception as exc:
            if not _row_fault(exc):
                raise
            log.warning(
                "스토리지 노드 %s 의 5분 버킷(%d)을 쓰지 못해 버린다: %s",
                node,
                bucket_ts,
                getattr(exc, "orig", None) or exc,
            )

    def storage_samples(
        self, node: str, start: float, end: float
    ) -> tuple[list[CapacitySample], list[IoSample]]:
        """노드의 5분 버킷 중 bucket_ts 가 [start, end) 인 것. 용량은 id·시각 순, 속도는 시각 순."""
        cap = StorageCapacitySampleRow
        io = StorageIoSampleRow
        cap_query = (
            select(cap.cap_id, cap.bucket_ts, cap.used_bytes, cap.free_bytes)
            .where(
                cap.node == node,
                cap.bucket_ts >= _bucket_bound(start),
                cap.bucket_ts < _bucket_bound(end),
            )
            .order_by(cap.cap_id, cap.bucket_ts)
        )
        io_query = (
            select(io.bucket_ts, *(getattr(io, f) for f in RATES), io.samples)
            .where(
                io.node == node,
                io.bucket_ts >= _bucket_bound(start),
                io.bucket_ts < _bucket_bound(end),
            )
            .order_by(io.bucket_ts)
        )
        with self.engine.connect() as conn:
            capacity = [CapacitySample(*row) for row in conn.execute(cap_query)]
            rates = [IoSample(*row) for row in conn.execute(io_query)]
        return capacity, rates

    # ------------------------------------------------------------------ 터미널 접속 정보 (terminal/)

    def ssh_targets(self) -> dict[tuple[str, str], SshTarget]:
        """(종류, 식별자) → 터미널 접속 정보. 관리용 노드 목록이 한 번에 읽는다."""
        with self._sessions() as db:
            return {(r.kind, r.key): _ssh_target(r) for r in db.scalars(select(SshTargetRow))}

    def ssh_target(self, kind: str, key: str) -> SshTarget | None:
        with self._sessions() as db:
            row = db.get(SshTargetRow, (kind, key))
            return None if row is None else _ssh_target(row)

    def set_ssh_address(self, kind: str, key: str, host: str | None, port: int | None) -> SshTarget:
        """관리자 주소·포트를 바꾼다 (None 이면 보고된 IP·22). 등록한 호스트 키는 그대로 둔다.

        남는 값이 없는 행은 지운다.
        """
        with self._writing() as db:
            row = db.get(SshTargetRow, (kind, key))
            if host is None and port is None and (row is None or row.host_key is None):
                if row is not None:
                    db.delete(row)
                return SshTarget(kind=kind, key=key)
            if row is None:
                row = SshTargetRow(kind=kind, key=key)
                db.add(row)
            row.host = host
            row.port = port
            return _ssh_target(row)

    def pin_host_key(
        self, kind: str, key: str, host_key: str, fingerprint: str, seen_ts: float
    ) -> SshTarget:
        """호스트 키를 등록한다 (있으면 바꾼다). 주소·포트는 그대로 둔다."""
        with self._writing() as db:
            row = db.get(SshTargetRow, (kind, key))
            if row is None:
                row = SshTargetRow(kind=kind, key=key)
                db.add(row)
            row.host_key = host_key
            row.fingerprint = fingerprint
            row.key_seen_ts = seen_ts
            return _ssh_target(row)

    def unpin_host_key(self, kind: str, key: str) -> SshTarget:
        """등록한 호스트 키를 지운다. 주소·포트도 없으면 행을 지운다."""
        with self._writing() as db:
            row = db.get(SshTargetRow, (kind, key))
            if row is None:
                return SshTarget(kind=kind, key=key)
            if row.host is None and row.port is None:
                db.delete(row)
                return SshTarget(kind=kind, key=key)
            row.host_key = None
            row.fingerprint = None
            row.key_seen_ts = None
            return _ssh_target(row)

    # ------------------------------------------------------------------ 계정 (accounts.py)

    def create_account(
        self,
        *,
        login_id: str,
        password_hash: str,
        name: str,
        affiliation: str,
        email: str | None,
        role: str,
        created_ts: float,
        approved_ts: float | None,
        approved_by: str | None,
    ) -> Account:
        """계정 하나를 만든다. 아이디가 겹치면 Conflict (평문 그대로)."""
        try:
            with self._sessions.begin() as db:
                row = AccountRow(
                    login_id=login_id,
                    password_hash=password_hash,
                    name=name,
                    affiliation=affiliation,
                    email=email,
                    role=role,
                    created_ts=created_ts,
                    approved_ts=approved_ts,
                    approved_by=approved_by,
                    last_login_ts=None,
                )
                db.add(row)
                db.flush()
                account = Account.from_row(row)
        except IntegrityError:
            raise Conflict(f"이미 쓰는 아이디다: {login_id}") from None
        return account

    def credentials_by_login_id(self, login_id: str) -> Credentials | None:
        with self._sessions() as db:
            row = db.scalar(select(AccountRow).where(AccountRow.login_id == login_id))
            return None if row is None else Credentials(row.id, row.login_id, row.password_hash)

    def credentials_by_id(self, account_id: int) -> Credentials | None:
        with self._sessions() as db:
            row = db.get(AccountRow, account_id)
            return None if row is None else Credentials(row.id, row.login_id, row.password_hash)

    def account_by_id(self, account_id: int) -> Account | None:
        with self._sessions() as db:
            row = db.get(AccountRow, account_id)
            return None if row is None else Account.from_row(row)

    def account_by_login_id(self, login_id: str) -> Account | None:
        with self._sessions() as db:
            row = db.scalar(select(AccountRow).where(AccountRow.login_id == login_id))
            return None if row is None else Account.from_row(row)

    def list_accounts(self) -> list[Account]:
        """대기자가 먼저, 그다음 가입 순."""
        order = case((AccountRow.role == "pending", 0), else_=1)
        with self._sessions() as db:
            rows = db.scalars(
                select(AccountRow).order_by(order, AccountRow.created_ts, AccountRow.id)
            ).all()
            return [Account.from_row(r) for r in rows]

    def count_pending(self) -> int:
        with self._sessions() as db:
            return (
                db.scalar(
                    select(func.count()).select_from(AccountRow).where(AccountRow.role == "pending")
                )
                or 0
            )

    def set_password(self, account_id: int, password_hash: str) -> bool:
        with self._writing() as db:
            row = db.get(AccountRow, account_id)
            if row is None:
                return False
            row.password_hash = password_hash
            return True

    @staticmethod
    def _admin_count(db: OrmSession) -> int:
        return (
            db.scalar(
                select(func.count()).select_from(AccountRow).where(AccountRow.role == "admin")
            )
            or 0
        )

    def patch_account(
        self, account_id: int, changes: dict, *, now: float, actor_login: str | None
    ) -> Account | None:
        """있는 필드만 바꾼다. 역할 변경은 관리자 행을 먼저 잠그고 마지막 관리자를 못 내리게 한다.

        대기자 → 이용자·관리자는 승인 시각·승인자를, → 대기자는 그 둘을 비운다. 없는 계정이면 None.
        group_ids 가 있으면 계정이 든 그룹을 같은 트랜잭션에서 바꾼다 (승인할 때 그룹을 같이 정한다).
        """
        with self._writing() as db:
            if "role" in changes:
                db.execute(
                    select(AccountRow.id).where(AccountRow.role == "admin").with_for_update()
                )
            row = db.get(AccountRow, account_id)
            if row is None:
                return None
            if "role" in changes:
                new_role = changes["role"]
                if row.role == "admin" and new_role != "admin" and self._admin_count(db) <= 1:
                    raise Conflict("관리자가 한 명은 있어야 한다")
                if new_role != "pending" and row.role == "pending":
                    row.approved_ts = now
                    row.approved_by = actor_login
                elif new_role == "pending":
                    row.approved_ts = None
                    row.approved_by = None
                row.role = new_role
            if "name" in changes:
                row.name = changes["name"]
            if "affiliation" in changes:
                row.affiliation = changes["affiliation"]
            if "email" in changes:
                row.email = changes["email"]
            if "group_ids" in changes:
                self._set_account_groups(
                    db, account_id, changes["group_ids"], now=now, actor_login=actor_login
                )
            return Account.from_row(row)

    @staticmethod
    def _set_account_groups(
        db: OrmSession, account_id: int, group_ids: Collection[int], *, now: float, actor_login
    ) -> None:
        """계정이 든 그룹을 group_ids 로 바꾼다. 없는 그룹이나 '전체' 그룹이면 Invalid."""
        wanted = set(group_ids)
        groups = list(db.scalars(select(GroupRow).where(GroupRow.id.in_(wanted)))) if wanted else []
        missing = sorted(wanted - {g.id for g in groups})
        if missing:
            raise Invalid(f"없는 그룹이다: {missing[0]}")
        if any(g.builtin for g in groups):
            raise Invalid(BUILTIN_MEMBERS)
        have = set(
            db.scalars(
                select(GroupMemberRow.group_id).where(GroupMemberRow.account_id == account_id)
            )
        )
        if have - wanted:
            db.execute(
                delete(GroupMemberRow).where(
                    GroupMemberRow.account_id == account_id,
                    GroupMemberRow.group_id.in_(have - wanted),
                )
            )
        db.add_all(
            GroupMemberRow(group_id=g, account_id=account_id, added_ts=now, added_by=actor_login)
            for g in sorted(wanted - have)
        )

    def delete_account(self, account_id: int) -> bool:
        """관리자 행을 먼저 잠그고 마지막 관리자는 못 지우게 한다. 세션은 외래 키로 함께 지워진다."""
        with self._writing() as db:
            db.execute(select(AccountRow.id).where(AccountRow.role == "admin").with_for_update())
            row = db.get(AccountRow, account_id)
            if row is None:
                return False
            if row.role == "admin" and self._admin_count(db) <= 1:
                raise Conflict("관리자가 한 명은 있어야 한다")
            db.delete(row)
            return True

    # ------------------------------------------------------------------ 세션 (accounts.py)

    def create_session(
        self,
        *,
        token_hash: str,
        account_id: int,
        now: float,
        expires_ts: float,
        ip: str | None,
        user_agent: str | None,
        cap: int,
    ) -> None:
        """세션을 만들고 last_login_ts 를 갱신한다. 계정당 cap 개를 넘으면 오래된 것부터 지운다."""
        with self._sessions.begin() as db:
            db.add(
                AuthSessionRow(
                    token_hash=token_hash,
                    account_id=account_id,
                    created_ts=now,
                    last_seen_ts=now,
                    expires_ts=expires_ts,
                    ip=ip[:64] if ip else None,
                    user_agent=user_agent,
                )
            )
            acc = db.get(AccountRow, account_id)
            if acc is not None:
                acc.last_login_ts = now
            extra = db.scalars(
                select(AuthSessionRow.token_hash)
                .where(AuthSessionRow.account_id == account_id)
                .order_by(AuthSessionRow.created_ts.desc(), AuthSessionRow.token_hash)
                .offset(cap)
            ).all()
            if extra:
                db.execute(delete(AuthSessionRow).where(AuthSessionRow.token_hash.in_(extra)))

    def session_lookup(self, token_hash: str) -> AccountSession | None:
        with self._sessions() as db:
            srow = db.get(AuthSessionRow, token_hash)
            if srow is None:
                return None
            acc = db.get(AccountRow, srow.account_id)
            if acc is None:
                return None
            return AccountSession(
                account=Account.from_row(acc),
                created_ts=srow.created_ts,
                last_seen_ts=srow.last_seen_ts,
                expires_ts=srow.expires_ts,
            )

    def touch_session(self, token_hash: str, last_seen_ts: float, expires_ts: float) -> None:
        with self._sessions.begin() as db:
            srow = db.get(AuthSessionRow, token_hash)
            if srow is not None:
                srow.last_seen_ts = last_seen_ts
                srow.expires_ts = expires_ts

    def delete_session(self, token_hash: str) -> int:
        with self._sessions.begin() as db:
            return db.execute(
                delete(AuthSessionRow).where(AuthSessionRow.token_hash == token_hash)
            ).rowcount

    def delete_account_sessions(self, account_id: int, keep_token_hash: str | None = None) -> None:
        stmt = delete(AuthSessionRow).where(AuthSessionRow.account_id == account_id)
        if keep_token_hash is not None:
            stmt = stmt.where(AuthSessionRow.token_hash != keep_token_hash)
        with self._sessions.begin() as db:
            db.execute(stmt)

    # ------------------------------------------------------------------ 이력: 5분 집계·보존 정리

    def aggregate_samples(self, start: int, end: int) -> int:
        """버킷 경계 [start, end) 의 원본 샘플을 GPU·5분 버킷별로 묶어 gpu_samples_5m 에 쓴다.

        같은 구간을 다시 해도 결과가 같다 (있는 행은 덮어쓴다). 쓴 행 수를 돌려준다.
        """
        groups: dict[tuple[str, int], list[Sample]] = defaultdict(list)
        query = select(GpuSampleRow.gpu_uuid, *_SAMPLE_COLUMNS).where(
            GpuSampleRow.ts >= start, GpuSampleRow.ts < end
        )
        with self.engine.connect() as conn:
            for uuid, *values in conn.execute(query):
                sample = Sample(*values)
                groups[(uuid, bucket_start(sample.ts))].append(sample)
        rows = []
        for (uuid, bucket), samples in groups.items():
            point = aggregate(bucket, samples)
            rows.append(
                {"gpu_uuid": uuid, "bucket_ts": bucket}
                | {f: getattr(point, f) for f in _POINT_FIELDS}
            )
        if rows:
            stmt = pg_insert(GpuSample5mRow)
            stmt = stmt.on_conflict_do_update(
                index_elements=["gpu_uuid", "bucket_ts"],
                set_={f: stmt.excluded[f] for f in _POINT_FIELDS},
            )
            with self.engine.begin() as conn:
                conn.execute(stmt, rows)
        return len(rows)

    def aggregation_resume(self) -> int | None:
        """집계를 이어 할 버킷 시작. 마지막 집계 버킷의 끝, 집계가 없으면 가장 오래된 원본 샘플의 버킷.

        둘 다 없으면 None.
        """
        with self.engine.connect() as conn:
            last = conn.scalar(select(func.max(GpuSample5mRow.bucket_ts)))
            if last is not None:
                return last + BUCKET_S
            first = conn.scalar(select(func.min(GpuSampleRow.ts)))
        return None if first is None else bucket_start(first)

    def purge(
        self, raw_before: float, agg_before: float, sessions_before: float, *, now: float
    ) -> dict[str, int]:
        """보존 기간이 지난 행을 지우고 표별로 지운 수를 돌려준다. 노드·GPU 행은 지우지 않는다.

        원본 샘플은 ts, 5분 집계는 bucket_ts 로 본다. 세션은 끝난 것 중 end_ts 가 기한 전인 것만,
        작업은 끝났고 end_ts 가 기한 전이며 남은 세션이 없는 것만 지운다 (세션이 작업을 참조한다).
        스토리지 5분 버킷은 GPU 5분 집계와 같은 기한(agg_days)이다.
        로그인 세션(auth_sessions)은 만료 시각이 now 보다 전인 것을 지운다.
        """
        statements = {
            "gpu_samples": delete(GpuSampleRow).where(GpuSampleRow.ts < raw_before),
            "gpu_samples_5m": delete(GpuSample5mRow).where(
                GpuSample5mRow.bucket_ts < _bucket_bound(agg_before)
            ),
            "gpu_sessions": delete(SessionRow).where(
                SessionRow.status == "ended", SessionRow.end_ts < sessions_before
            ),
            "workloads": delete(WorkloadRow).where(
                WorkloadRow.status == "ended",
                WorkloadRow.end_ts < sessions_before,
                ~exists().where(SessionRow.workload_id == WorkloadRow.id),
            ),
            "storage_capacity_samples": delete(StorageCapacitySampleRow).where(
                StorageCapacitySampleRow.bucket_ts < _bucket_bound(agg_before)
            ),
            "storage_io_samples": delete(StorageIoSampleRow).where(
                StorageIoSampleRow.bucket_ts < _bucket_bound(agg_before)
            ),
            "auth_sessions": delete(AuthSessionRow).where(AuthSessionRow.expires_ts < now),
        }
        with self.engine.begin() as conn:
            return {table: conn.execute(stmt).rowcount for table, stmt in statements.items()}

    # ------------------------------------------------------------------ 이력 조회

    def has_gpu(self, gpu_uuid: str) -> bool:
        return self.gpu_node(gpu_uuid) is not None

    def gpu_node(self, gpu_uuid: str) -> str | None:
        """GPU 가 속한 노드의 식별자 (gpus 표). 모르는 GPU 면 None."""
        with self._sessions() as db:
            return db.scalar(select(GpuRow.node_name).where(GpuRow.uuid == gpu_uuid))

    def node_gpus(self, key: str) -> list[GpuReport]:
        """노드의 GPU (gpus 표, index 순). 지금 보고에서 빠진 GPU 도 들어 있다. 측정값은 비어 있다.

        빠진 GPU 는 예전 index 를 그대로 가지므로 뒤 GPU 의 번호가 당겨지면 같은 index 가 둘이 된다.
        그때도 요청마다 순서가 같도록 uuid 로 가른다.
        """
        with self._sessions() as db:
            rows = db.scalars(
                select(GpuRow).where(GpuRow.node_name == key).order_by(GpuRow.index, GpuRow.uuid)
            ).all()
            return [
                GpuReport(
                    index=g.index,
                    uuid=g.uuid,
                    name=g.name,
                    mem_total_mb=g.memory_total_mb,
                    mig_enabled=g.mig_enabled,
                )
                for g in rows
            ]

    def samples(self, gpu_uuid: str, start: float, end: float) -> list[Sample]:
        """GPU 하나의 원본 샘플 [start, end), 시각 순."""
        query = (
            select(*_SAMPLE_COLUMNS)
            .where(
                GpuSampleRow.gpu_uuid == gpu_uuid,
                GpuSampleRow.ts >= start,
                GpuSampleRow.ts < end,
            )
            .order_by(GpuSampleRow.ts)
        )
        with self.engine.connect() as conn:
            return [Sample(*row) for row in conn.execute(query)]

    def buckets(
        self, gpu_uuids: Collection[str], start: float, end: float
    ) -> dict[str, list[Point]]:
        """GPU 별 5분 집계 점. bucket_ts 가 [start, end) 인 것, 시각 순. 행이 없는 GPU 는 빈 목록."""
        out: dict[str, list[Point]] = {uuid: [] for uuid in gpu_uuids}
        if not out:
            return out
        values = [getattr(GpuSample5mRow, f) for f in _POINT_FIELDS]
        query = (
            select(GpuSample5mRow.gpu_uuid, GpuSample5mRow.bucket_ts, *values)
            .where(
                GpuSample5mRow.gpu_uuid.in_(list(out)),
                GpuSample5mRow.bucket_ts >= _bucket_bound(start),
                GpuSample5mRow.bucket_ts < _bucket_bound(end),
            )
            .order_by(GpuSample5mRow.bucket_ts)
        )
        with self.engine.connect() as conn:
            for uuid, bucket, *rest in conn.execute(query):
                out[uuid].append(Point(bucket, *rest))
        return out

    # ------------------------------------------------------------------ 조회·테스트 보조

    def count(self, model) -> int:
        with self._sessions() as db:
            return db.scalar(select(func.count()).select_from(model)) or 0

    def orm(self) -> OrmSession:
        return self._sessions()
