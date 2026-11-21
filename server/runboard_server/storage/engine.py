"""스토리지 노드의 보고 처리와 조회 뷰. GPU 엔진(core/engine.py)과 따로 두고 락과 시계만 같이 쓴다.

ingest: 검증된 보고 → 시계 오차 검사 → 최신 상태 갱신 (처음 보면 Storage_n) → 노드 행 저장 → 5분 버킷에 더함
tick  : 연결 판정 (바뀌면 DB 에) → 시간이 지나 닫힌 5분 버킷 저장
flush : 서버를 끌 때 열린 5분 버킷 저장
관리  : 노드 이름 변경·삭제 (관리 API)
범위  : 조회는 요청의 범위(access.Scope)를 받아 그 계정이 볼 수 있는 노드만 담는다. None 은 전부다
이력  : 용량 행·노드 속도의 5분 버킷 (storage_capacity_samples·storage_io_samples)
컨테이너: 보고의 컨테이너 목록을 그대로 보이고, 감시 대상(storage_watched_containers 의 메모리 사본, 관리 API 가 고친다)과
        최근 재시작 횟수로 뱃지를 붙인다. 개요에는 요약만, 노드 상세에는 목록 전부와 볼륨별 컨테이너를 싣는다

락은 GPU 엔진의 것을 같이 쓴다 (create_app). 화면 이름은 두 종류 모두에서 겹치면 안 되므로 처음 붙일 때와 바꿀
때 다른 종류의 이름(other_names)도 본다. 락이 하나라 두 엔진이 서로 기다리다 멈추지 않는다.
이력은 원본 표·집계 단계 없이 엔진이 버킷을 메모리에 모았다가 닫히면(다음 버킷의 보고, 또는 시간이 지나 tick)
바로 쓴다. 쓰다 실패하면 버킷을 그대로 두고 다음에 다시 쓴다. 보존 정리는 Repository.purge 가 GPU 와 같이 한다.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable

from runboard_common.schemas import LAUNCHER_LABEL, ReportError
from runboard_common.storage import StorageReport
from runboard_server.access import Scope
from runboard_server.config import ServerConfig
from runboard_server.core.detector import conn_status
from runboard_server.core.history import BUCKET_S, RANGES, Range, bucket_start, closed_until
from runboard_server.core.state import free_name, node_key
from runboard_server.errors import Conflict
from runboard_server.ports import PortNodeOut, PortSnapshot, port_count, port_errors, port_rows
from runboard_server.storage.detector import (
    DOWN,
    array_level,
    badges,
    capacity_rows,
    container_flags,
    disk_level,
    flags_level,
    inodes_pct,
    is_network_fs,
    node_health,
    node_rates,
    pct,
    restart_increase,
    row_level,
    track_restarts,
    used_pct,
    volume_level,
    watched_down,
)
from runboard_server.storage.history import capacity_series, io_points
from runboard_server.storage.state import Bucket, StorageNodeState
from runboard_server.storage.views import (
    StorageArrayOut,
    StorageCapacityOut,
    StorageContainerOut,
    StorageContainerSummary,
    StorageDiskOut,
    StorageHistoryOut,
    StorageNodeOut,
    StorageOverviewOut,
    StorageSummary,
    StorageVolumeOut,
)
from runboard_server.views import NodeBrief, NoticeOut

log = logging.getLogger(__name__)

ERROR_TEXT_MAX = 200  # ReportError 글자 상한. 스키마에 길이 제한이 없어 받을 때 자른다


def _sees(scope: Scope | None, key: str) -> bool:
    """scope 가 None 이면(내부 호출) 모든 노드를 본다."""
    return scope is None or scope.sees("storage", key)


def _clip_errors(report: StorageReport) -> StorageReport:
    """수집 오류의 글자를 ERROR_TEXT_MAX 자로 자른다. 나머지 글자는 스키마가 길이를 막는다."""

    def clip(e: ReportError) -> ReportError:
        return ReportError(
            scope=e.scope[:ERROR_TEXT_MAX],
            item=e.item[:ERROR_TEXT_MAX],
            code=e.code[:ERROR_TEXT_MAX],
            message=e.message[:ERROR_TEXT_MAX] if e.message else e.message,
        )

    return report.model_copy(update={"errors": [clip(e) for e in report.errors]})


def _info_key(report: StorageReport) -> tuple:
    """바뀌면 persist 간격을 기다리지 않고 노드 행을 쓰는 정보."""
    n = report.node
    return (n.name, n.ip, n.boot_id, n.agent_version)


class StorageEngine:
    def __init__(
        self,
        cfg: ServerConfig,
        repo=None,
        *,
        lock: threading.RLock | None = None,
        clock: Callable[[], float] = time.time,
    ):
        """lock 은 GPU 엔진의 것을 넘긴다 (create_app). 혼자 쓸 때(테스트)만 새로 만든다."""
        self.cfg = cfg
        self.th = cfg.thresholds
        self.st = cfg.storage
        self.repo = repo
        self.clock = clock
        self.lock = lock if lock is not None else threading.RLock()
        self.nodes: dict[str, StorageNodeState] = {}
        # 노드 식별자 → 감시 대상 컨테이너 이름. DB(storage_watched_containers)가 원본이고 restore·set_watched 가 넣는다
        self.watched: dict[str, frozenset[str]] = {}
        # 다른 종류(GPU) 노드의 이름(화면 이름·식별자·호스트명) → 호스트명. create_app 이 GPU 엔진의 names 를
        # 잇는다. 락 안에서만 부른다
        self.other_names: Callable[[], dict[str, str]] = dict
        # 헤더 공지 (기한 전인 것). create_app 이 GPU 엔진의 shown_notices 를 잇는다
        self.shown_notices: Callable[[float], list[NoticeOut]] = lambda now: []
        # 포트 현황의 소유자 판정 (core/owner.OwnerResolver). create_app 이 GPU 엔진의 것을 잇는다 (등록 정보가
        # 바뀌면 GPU 엔진이 새로 만들므로 부를 때마다 가져온다). None 이면 소유자를 붙이지 않는다
        self.resolver: Callable[[], object | None] = lambda: None

    # ------------------------------------------------------------------ 쓰기 경로

    def restore(self) -> None:
        """재시작 복원. 노드는 마지막 보고 값으로 끊김(비활성화) 상태에서 시작한다. 열린 버킷은 없다."""
        if self.repo is None:
            return
        nodes = self.repo.load_storage_nodes()
        watched = self.repo.load_watched_containers()
        with self.lock:
            for node in nodes:
                self.nodes.setdefault(node.key, node)
            self.watched = dict(watched)
        log.info("복원: 스토리지 노드 %d (비활성화로 시작)", len(nodes))

    def ingest(self, report: StorageReport, received_ts: float | None = None) -> None:
        report = _clip_errors(report)
        with self.lock:
            received = self.clock() if received_ts is None else received_ts
            skew = received - report.node.measured_ts
            # NaN 처럼 비교가 안 되는 측정 시각도 오차로 본다 (API 는 422 로 먼저 막는다)
            skew_flag = not math.isfinite(skew) or abs(skew) > self.th.clock_skew_max_s
            ts = received if skew_flag else report.node.measured_ts
            key = node_key(report.node)
            node = self.nodes.get(key)
            if node is None:
                # 처음 본 노드: 스토리지 노드끼리의 순번과 화면 이름. 이름은 rename_node 와 같은 규칙으로
                # 다른 노드(GPU 포함)가 쓰는 이름을 피한다. 첫 보고는 바로 DB 에 쓰이므로 재시작 뒤에도 남는다
                node = StorageNodeState(
                    key=key,
                    report=report,
                    first_seen=received,
                    received_ts=received,
                    measured_ts=report.node.measured_ts,
                )
                node.seq = max((n.seq or 0 for n in self.nodes.values()), default=0) + 1
                taken = set(self.other_names() | self._names(except_key=key))
                node.display_name = free_name(self.st.display_name_prefix, node.seq, taken)
                self.nodes[key] = node
                log.info(
                    "새 스토리지 노드 등록: %s (호스트 %s) → %s",
                    key,
                    report.node.name,
                    node.display_name,
                )
            elif _info_key(node.report) != _info_key(report):
                node.info_dirty = True
            node.report = report
            node.received_ts = received
            node.measured_ts = report.node.measured_ts
            node.clock_skew_s = skew
            node.clock_skew_flag = skew_flag
            node.conn_status = "online"
            if skew_flag:
                log.warning(
                    "스토리지 노드 %s 시계 오차 %.0fs: 수신 시각으로 대체", node.display_name, skew
                )
            node.restarts = track_restarts(node.restarts, report.containers or (), ts)
            self._persist(node, received)
            self._collect(node, ts)

    def _persist(self, node: StorageNodeState, received: float) -> None:
        """노드 행(마지막 보고 포함)은 처음, 정보(호스트명·IP·부팅 ID·에이전트 버전)가 바뀌었을 때, 그리고
        persist_interval 마다 쓴다. 쓰다 실패하면 예외를 올려 보고는 500 이고 다음 보고가 다시 쓴다.
        """
        if self.repo is None:
            return
        due = (
            node.last_persist_ts == 0.0
            or received - node.last_persist_ts >= self.cfg.server.persist_interval_s
        )
        if due or node.info_dirty:
            self.repo.upsert_storage_node(node)
            node.last_persist_ts = received
            node.info_dirty = False

    def _collect(self, node: StorageNodeState, ts: float) -> None:
        """보고를 5분 버킷에 더한다. 다음 버킷의 보고면 열린 버킷을 먼저 쓴다.

        쓰다 실패하면 버킷을 그대로 두고 예외를 올린다 (이 보고는 버킷에 넣지 않는다). 다음 보고나 tick 이 다시
        쓴다. 앞 버킷의 보고(에이전트 시계가 뒤로 갔다)는 열린 버킷에 넣는다. 이미 쓴 버킷을 덮어쓰지 않는다.
        """
        if self.repo is None:
            return
        start = bucket_start(ts)
        if node.bucket is not None and start > node.bucket.ts:
            self._flush(node)
        if node.bucket is None:
            node.bucket = Bucket(ts=start)
        node.bucket.add(capacity_rows(node.report), node_rates(node.report))

    def _flush(self, node: StorageNodeState) -> None:
        """열린 버킷을 쓰고 비운다. 비우는 것은 쓰기에 성공한 뒤다."""
        bucket = node.bucket
        if bucket is None:
            return
        self.repo.write_storage_bucket(
            node.key, bucket.ts, bucket.capacity, bucket.means(), bucket.samples
        )
        node.bucket = None

    def tick(self, now: float | None = None) -> None:
        """연결 판정과, 끝나고 clock_skew_max_s 가 지난(닫힌) 열린 버킷 저장. GPU tick 과 따로 main 이 부른다."""
        with self.lock:
            now = self.clock() if now is None else now
            closed = closed_until(now, BUCKET_S, self.th.clock_skew_max_s)
            for node in self.nodes.values():
                status = self._conn(node, now)
                if status != node.conn_status:
                    log.info(
                        "스토리지 노드 %s 연결 상태 %s → %s", node.key, node.conn_status, status
                    )
                    node.conn_status = status
                    if self.repo is not None:
                        self.repo.update_storage_node_status(node.key, status)
                if (
                    self.repo is not None
                    and node.bucket is not None
                    and node.bucket.ts + BUCKET_S <= closed
                ):
                    self._flush(node)

    def flush(self) -> None:
        """열린 버킷을 닫히기 전이라도 모두 쓴다. 서버를 끌 때 main 이 부른다.

        다시 켜면 열린 버킷 없이 시작하므로 쓰지 않으면 끄기 전 보고가 사라진다. 같은 5분 안에 다시 켜면 그 뒤의
        보고로 모은 버킷이 덮어쓴다. 쓰다 실패하면(DB 가 멈췄다) 예외를 올리고 나머지 노드는 쓰지 않는다.
        """
        if self.repo is None:
            return
        with self.lock:
            for node in self.nodes.values():
                self._flush(node)

    def rename_node(self, key: str, display_name: str) -> NodeBrief | None:
        """화면 이름은 다른 노드(GPU 포함)의 화면 이름·식별자·호스트명과 겹치면 안 된다."""
        with self.lock:
            node = self.nodes.get(key)
            if node is None:
                return None
            # 겹치면 그 노드의 호스트명을 알린다. 같은 종류에도 다른 종류에도 있으면 같은 종류 쪽
            hostname = (self.other_names() | self._names(except_key=key)).get(display_name)
            if hostname is not None:
                raise Conflict(f"다른 노드({hostname})가 이미 쓰는 이름이다: {display_name}")
            if self.repo is not None:
                self.repo.rename_storage_node(key, display_name)
            log.info("스토리지 노드 %s 이름 변경: %s → %s", key, node.display_name, display_name)
            node.display_name = display_name
            return self._brief(node, self.clock())

    def delete_node(self, key: str, now: float | None = None) -> bool:
        """끊긴 노드만 지운다. 이력(5분 버킷)은 보존 기간까지 남긴다. 다시 보고하면 새 Storage_n 으로 등록된다.

        DB 에 쓰다 실패하면 예외를 올리고 노드는 남는다. 다시 지우면 된다.
        """
        with self.lock:
            node = self.nodes.get(key)
            if node is None:
                return False
            now = self.clock() if now is None else now
            if self._conn(node, now) != "offline":
                raise Conflict(
                    "보고 중인 노드는 지울 수 없다. 에이전트를 멈추고 '비활성화' 가 된 뒤에 지운다"
                )
            if self.repo is not None:
                self._flush(node)
                self.repo.delete_storage_node(key)
            del self.nodes[key]
            self.watched.pop(key, None)
            log.info("스토리지 노드 삭제: %s (%s)", node.display_name, key)
            return True

    # ------------------------------------------------------------------ 이름

    def _names(self, except_key: str | None = None) -> dict[str, str]:
        """except_key 가 아닌 노드들을 가리키는 이름(화면 이름·식별자·호스트명) → 그 노드의 호스트명."""
        return {
            name: n.info.name
            for n in self.nodes.values()
            if n.key != except_key
            for name in (n.display_name, n.key, n.info.name)
            if name
        }

    def names(self) -> dict[str, str]:
        """모든 스토리지 노드의 이름 → 호스트명. GPU 엔진이 이름 겹침을 볼 때 부른다 (같은 락 안에서)."""
        return self._names()

    def set_watched(self, key: str, names: frozenset[str]) -> None:
        """관리 API 가 DB 에 쓴 뒤 부른다 (노드 삭제와 같은 락 안에서)."""
        with self.lock:
            if names:
                self.watched[key] = frozenset(names)
            else:
                self.watched.pop(key, None)

    def watched_of(self, key: str) -> frozenset[str]:
        with self.lock:
            return self.watched.get(key, frozenset())

    def has_node(self, key: str) -> bool:
        with self.lock:
            return key in self.nodes

    def node_keys(self) -> list[str]:
        """모든 스토리지 노드의 식별자. 미배정 노드 수를 셀 때 쓴다."""
        with self.lock:
            return list(self.nodes)

    def node_brief(self, key: str, now: float | None = None) -> NodeBrief | None:
        """관리용 목록 한 줄 (ssh_* 는 비어 있다. 관리 API 가 DB 에서 채운다)."""
        with self.lock:
            node = self.nodes.get(key)
            if node is None:
                return None
            return self._brief(node, self.clock() if now is None else now)

    def node_address(self, key: str) -> tuple[str, str | None] | None:
        """(화면 이름, 보고된 IP 글자 그대로). 터미널이 접속 주소를 정할 때 쓴다. 모르는 노드면 None."""
        with self.lock:
            node = self.nodes.get(key)
            return None if node is None else (node.display_name or key, node.info.ip)

    # ------------------------------------------------------------------ 읽기 경로

    def overview(self, now: float | None = None, scope: Scope | None = None) -> StorageOverviewOut:
        """스토리지 대시보드. 요약의 수와 합계도 scope 가 보는 노드만 센다."""
        with self.lock:
            now = self.clock() if now is None else now
            nodes = [
                self._node_out(n, now, scope) for n in self._nodes_in_order() if _sees(scope, n.key)
            ]
            summary = StorageSummary(
                nodes=len(nodes),
                nodes_offline=sum(1 for n in nodes if n.conn_status == "offline"),
                nodes_warn=sum(1 for n in nodes if n.health == "warn"),
                nodes_crit=sum(1 for n in nodes if n.health == "crit"),
                size_bytes=sum(n.size_bytes for n in nodes),
                used_bytes=sum(n.used_bytes for n in nodes),
                free_bytes=sum(n.free_bytes for n in nodes),
            )
            return StorageOverviewOut(
                generated_ts=now, summary=summary, nodes=nodes, notices=self.shown_notices(now)
            )

    def node_view(
        self, key: str, now: float | None = None, scope: Scope | None = None
    ) -> StorageNodeOut | None:
        """모르는 노드와 scope 가 보지 못하는 노드는 똑같이 None 이다."""
        with self.lock:
            node = self.nodes.get(key)
            if node is None or not _sees(scope, key):
                return None
            return self._node_out(node, self.clock() if now is None else now, scope, detail=True)

    def node_list(self, now: float | None = None) -> list[NodeBrief]:
        """관리용 노드 목록 (kind storage). 스토리지 대시보드와 같은 순서다."""
        with self.lock:
            now = self.clock() if now is None else now
            return [self._brief(n, now) for n in self._nodes_in_order()]

    def history(
        self, key: str, range_: Range, now: float | None = None, scope: Scope | None = None
    ) -> StorageHistoryOut | None:
        """노드의 용량 행·속도 이력. 24h 는 5분 288점, 7d 는 1시간 168점이고 닫힌 마지막 구간에서 끝난다.

        닫힌 버킷은 다음 버킷의 보고나 tick(10초 주기)이 쓰므로 그 사이에는 마지막 칸이 비어 있을 수 있다.
        모르는 노드, scope 가 보지 못하는 노드, DB 가 없으면 None. 노드 정보만 락 안에서 읽고 DB 는 락 밖에서 읽는다.
        """
        with self.lock:
            node = self.nodes.get(key)
            if node is None or self.repo is None or not _sees(scope, key):
                return None
            display_name = node.display_name or key
            now = self.clock() if now is None else now
        size, count = RANGES[range_]
        end = closed_until(now, size, self.th.clock_skew_max_s)
        start = end - size * count
        capacity, io = self.repo.storage_samples(key, start, end)
        return StorageHistoryOut(
            key=key,
            display_name=display_name,
            range=range_,
            step_s=size,
            from_ts=start,
            to_ts=end,
            capacity=capacity_series(capacity, start, size, count),
            io=io_points(io, start, size, count),
        )

    def port_nodes(self, now: float | None = None, scope: Scope | None = None) -> list[PortNodeOut]:
        """포트 현황: 볼 수 있는 스토리지 노드, 대시보드 순서."""
        with self.lock:
            now = self.clock() if now is None else now
            resolver = self.resolver() or _NoOwners()
            out = []
            for node in self._nodes_in_order():
                if not _sees(scope, node.key):
                    continue
                snap = _port_snapshot(node)
                rows = port_rows(snap, resolver)
                out.append(
                    PortNodeOut(
                        kind="storage",
                        key=node.key,
                        display_name=node.display_name or node.key,
                        hostname=node.info.name,
                        ip=node.info.ip,
                        conn_status=self._conn(node, now),
                        collected=snap is not None,
                        read_ts=None if snap is None else snap.read_ts,
                        errors=[] if snap is None else list(snap.errors),
                        port_count=port_count(rows),
                        ports=rows,
                    )
                )
            return out

    # ------------------------------------------------------------------ 뷰 조립

    def _nodes_in_order(self) -> list[StorageNodeState]:
        """대시보드 순서: 처음 본 순서(seq), 같으면 식별자."""
        return sorted(self.nodes.values(), key=lambda n: (n.seq or 0, n.key))

    def _conn(self, node: StorageNodeState, now: float) -> str:
        return conn_status(node.received_ts, now, self.th, node.info.report_interval_s or 0.0)

    def _brief(self, node: StorageNodeState, now: float) -> NodeBrief:
        info = node.info
        return NodeBrief(
            kind="storage",
            key=node.key,
            display_name=node.display_name or node.key,
            hostname=info.name,
            node_id=info.node_id,
            seq=node.seq,
            ip=info.ip,
            gpu_count=0,
            conn_status=self._conn(node, now),
            last_received_ts=node.received_ts,
            age_s=max(0.0, now - node.received_ts),
        )

    def _containers(
        self, node: StorageNodeState
    ) -> tuple[list[StorageContainerOut], list[str], StorageContainerSummary | None]:
        """(컨테이너 줄들, 감시 대상 중 확인 못 한 이름, 요약). 수집하지 않는 노드면 ([], …, None)."""
        r = node.report
        watched = self.watched.get(node.key, frozenset())
        down = watched_down(r, watched)
        if r.containers is None:
            return [], down, None
        rows = []
        for c in r.containers:
            increase = restart_increase(node.restarts.get(c.id))
            flags = container_flags(c, c.name in watched, increase)
            rows.append(
                StorageContainerOut(
                    **dict(c),
                    launcher=c.labels.get(LAUNCHER_LABEL),
                    watched=c.name in watched,
                    restarts_recent=increase,
                    flags=flags,
                    level=flags_level(flags),
                )
            )
        present = {c.name for c in r.containers}
        running = sum(1 for c in r.containers if c.state == "running")
        summary = StorageContainerSummary(
            total=len(rows),
            running=running,
            stopped=len(rows) - running,
            watched=len(watched),
            watched_down=len(down),
            flagged=sum(1 for row in rows if row.flags),
        )
        return rows, [n for n in down if n not in present], summary

    def _node_out(
        self, node: StorageNodeState, now: float, scope: Scope | None = None, detail: bool = False
    ) -> StorageNodeOut:
        """detail 이면 컨테이너 목록, 감시 대상 중 없는 이름, 볼륨별 컨테이너도 싣는다 (노드 상세)."""
        r = node.report
        info = r.node
        st = self.st
        rows = capacity_rows(r)
        containers, missing, summary = self._containers(node)
        mounted = _mounted_by(r) if detail else {}
        snap = _port_snapshot(node)
        ports = port_rows(snap, self.resolver() or _NoOwners())
        capacity = [
            StorageCapacityOut(
                id=row.id,
                label=row.label,
                kind=row.kind,
                device=row.device,
                fstype=row.fstype,
                used_bytes=row.used_bytes,
                free_bytes=row.free_bytes,
                size_bytes=row.size_bytes,
                used_pct=row.used_pct,
                inodes_pct=row.inodes_pct,
                readonly=row.readonly,
                health=row_level(row, st),
            )
            for row in rows
        ]
        volumes = []
        for v in r.volumes:
            used, inodes = used_pct(v.used_bytes, v.free_bytes), inodes_pct(v)
            volumes.append(
                StorageVolumeOut(
                    **dict(v),
                    used_pct=used,
                    inodes_pct=inodes,
                    health=volume_level(used, inodes, v.readonly, st),
                    containers=mounted.get(v.mount, []),
                )
            )
        disks = [StorageDiskOut(**dict(d), health=disk_level(d, st)) for d in r.disks]
        arrays = [StorageArrayOut(**dict(a), health=array_level(a)) for a in r.arrays]
        size = sum(row.size_bytes for row in rows)
        used = sum(row.used_bytes for row in rows)
        rates = node_rates(r)
        return StorageNodeOut(
            key=node.key,
            display_name=node.display_name or node.key,
            hostname=info.name,
            node_id=info.node_id,
            ip=info.ip,
            conn_status=self._conn(node, now),
            last_received_ts=node.received_ts,
            last_measured_ts=node.measured_ts,
            age_s=max(0.0, now - node.received_ts),
            report_interval_s=info.report_interval_s,
            clock_skew_s=node.clock_skew_s,
            clock_skew_flag=node.clock_skew_flag,
            boot_id=info.boot_id,
            agent_version=info.agent_version,
            os=info.os,
            kernel=info.kernel,
            uptime_s=info.uptime_s,
            cpu_percent=info.cpu_percent,
            load_1m=info.load_1m,
            mem_used_mb=info.mem_used_mb,
            mem_total_mb=info.mem_total_mb,
            size_bytes=size,
            used_bytes=used,
            free_bytes=sum(row.free_bytes for row in rows),
            used_pct=pct(used, size),
            **rates,
            health=node_health(
                (c.health for c in capacity),
                (d.health for d in disks),
                (a.health for a in arrays),
                r.errors,
                [c.level for c in containers] + (["crit"] if missing else []),
            ),
            badges=badges(
                rows,
                r.disks,
                r.arrays,
                r.errors,
                st,
                [f for c in containers for f in c.flags] + ([DOWN] if missing else []),
            ),
            errors=list(r.errors),
            capacity=capacity,
            volumes=volumes,
            disks=disks,
            arrays=arrays,
            nets=list(r.nets),
            dirs=list(r.dirs),
            container_summary=summary,
            containers=containers if detail and summary is not None else None,
            watched_missing=missing if detail else [],
            docker=r.docker,
            port_count=None if snap is None else port_count(ports),
            ports_read_ts=None if snap is None else snap.read_ts,
            ports=ports if detail and snap is not None else None,
            access="use" if scope is None else (scope.level("storage", node.key) or "view"),
        )


def _mounted_by(report: StorageReport) -> dict[str, list[str]]:
    """볼륨 마운트 위치 → 그 볼륨 안의 호스트 경로를 마운트한 컨테이너 이름 (이름 순).

    컨테이너 마운트의 호스트 경로가 든 볼륨 중 마운트 위치가 가장 긴 것 하나에 붙인다 (/tank/data 가 / 보다 먼저).
    네트워크 파일시스템과 호스트 경로가 없는 마운트(tmpfs)는 보지 않는다.
    """
    mounts = sorted(
        (v.mount for v in report.volumes if not is_network_fs(v.fstype)), key=len, reverse=True
    )
    out: dict[str, set[str]] = {}
    for c in report.containers or ():
        for m in c.mounts:
            if not m.source or not m.source.startswith("/"):
                continue
            for mount in mounts:
                if m.source == mount or m.source.startswith(mount.rstrip("/") + "/"):
                    out.setdefault(mount, set()).add(c.name)
                    break
    return {mount: sorted(names) for mount, names in out.items()}


def _port_snapshot(node: StorageNodeState) -> PortSnapshot | None:
    """스토리지 노드는 보고마다 컨테이너와 듣는 포트를 싣는다. 둘 다 없으면(옛 에이전트, 둘 다 끔) None."""
    r = node.report
    if r.containers is None and r.listen_ports is None:
        found = port_errors(r.errors)
        if not found:
            return None
        return PortSnapshot(
            containers=None, listen=None, errors=tuple(found), read_ts=node.measured_ts
        )
    return PortSnapshot(
        containers=None if r.containers is None else tuple(r.containers),
        listen=None if r.listen_ports is None else tuple(r.listen_ports),
        errors=tuple(port_errors(r.errors)),
        read_ts=node.measured_ts,
    )


class _NoOwners:
    """소유자를 붙이지 않는 판정 (스토리지 엔진을 혼자 쓰는 테스트)."""

    def container_owner(self, name, image, labels):
        return None, "none"

    def account_owner(self, user, uid):
        return None, "none"

    def display_name(self, username):
        return username
