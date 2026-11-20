"""Docker 컨테이너: Docker Engine API(유닉스 소켓)와 cgroup v2.

워커 스레드 둘이 Docker 를 읽고 보고 루프는 그 결과만 쓴다 (smartctl·zpool 과 같다).

- ContainerWorker: containers_interval(기본 30초)마다 버전(GET /version), 목록(GET /containers/json?all=1),
  컨테이너마다 상세(GET /containers/{id}/json). 한 바퀴가 PASS_DEADLINE_S 를 넘으면 그 바퀴를 버린다
- DockerDfWorker: 디스크 사용량(GET /system/df). 볼륨 크기를 재느라 느리므로 docker_df_interval(기본 1시간)마다,
  바퀴가 끝난 때부터 잰다 (du 와 같다)
- 보고 루프: 도는 컨테이너의 cgroup 파일(cpu.stat·memory.current·memory.stat·memory.max·io.stat)을 보고마다 읽어
  CPU 사용률과 디스크 속도를 직전 보고와의 차이로 낸다. 첫 보고와 cgroup v1 은 None

없음과 실패:
- Docker 소켓이 없으면 Docker 가 없는 서버다. containers·docker 는 None 이고 오류도 없다. 한 번 있던 소켓이
  없어지면(데몬이 멈췄다) 오류를 남긴다
- 소켓에 붙지 못하거나(권한, 멈춘 데몬) 시간 안에 답하지 않으면 containers 는 None 이고 (node, docker, …) 오류를
  남긴다. 지난 목록을 그대로 보내지 않는다 (멈춘 데몬의 컨테이너가 도는 것으로 보이지 않게)
- 상세를 읽는 사이 지워진 컨테이너(404)는 뺀다. 상세만 실패한 컨테이너는 목록의 값으로 보내고 오류를 남긴다

보고에 싣는 것은 이름·이미지·상태·포트·마운트·자원과 runboard. 라벨, compose 프로젝트·서비스뿐이다. 상세 응답에
있는 환경변수와 명령줄(Config.Env·Cmd)은 비밀값이 들 수 있어 싣지 않는다.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

from runboard_common.dockerjson import (
    BOUND_STATES,
    as_dict,
    as_int,
    as_list,
    as_text,
    brief_entry,
    parse_rfc3339,
)
from runboard_common.schemas import ReportError
from runboard_storage_agent.files import read_text
from runboard_storage_agent.workers import Worker

log = logging.getLogger(__name__)

DOCKER_TIMEOUT_S = 10.0  # 요청 하나
PASS_DEADLINE_S = 60.0  # 목록 한 바퀴 (상세 요청 전부)
DF_TIMEOUT_S = 120.0  # GET /system/df 는 볼륨마다 크기를 잰다
MESSAGE_LEN = 200
_HEALTH = frozenset({"starting", "healthy", "unhealthy"})


# ---------------------------------------------------------------------- Docker API


class DockerError(Exception):
    """Docker 에 묻지 못했다. code 는 보고 오류 코드 (ERROR·NO_PERMISSION)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def report_error(self, item: str = "docker") -> ReportError:
        return ReportError(
            scope="node", item=item, code=self.code, message=self.message[:MESSAGE_LEN]
        )


class DockerGone(DockerError):
    """404. 목록과 상세 사이에 지워진 컨테이너."""


class DockerTimeout(DockerError):
    """요청이 시간 안에 끝나지 않았다. 데몬이 멈췄을 수 있어 그 바퀴를 버린다."""


def _permission(exc: BaseException) -> bool:
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, PermissionError) or "Permission denied" in str(cur):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


class DockerClient:
    """Docker 소켓에 붙는 작은 HTTP 클라이언트 (httpx). 예외는 DockerError 하나로 바꾼다.

    transport 는 테스트용이다 (httpx.MockTransport). 주면 소켓 파일이 없어도 있는 것으로 본다.
    """

    def __init__(
        self,
        socket_path: str,
        *,
        timeout: float = DOCKER_TIMEOUT_S,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.socket_path = socket_path
        self._fake = transport is not None
        self._client = httpx.Client(
            transport=transport or httpx.HTTPTransport(uds=socket_path),
            base_url="http://docker",
            timeout=timeout,
        )

    def available(self) -> bool:
        """소켓 파일이 있는가. 없으면 Docker 가 없는 서버로 본다."""
        return self._fake or os.path.exists(self.socket_path)

    def get(
        self, path: str, *, params: Mapping[str, str] | None = None, timeout: float | None = None
    ) -> Any:
        try:
            if timeout is None:
                res = self._client.get(path, params=params)
            else:
                res = self._client.get(path, params=params, timeout=timeout)
        except httpx.TimeoutException:
            raise DockerTimeout("ERROR", f"Docker {path}: 시간 초과") from None
        except httpx.HTTPError as exc:
            if _permission(exc):
                raise DockerError(
                    "NO_PERMISSION", f"Docker 소켓 {self.socket_path} 에 붙을 권한이 없다"
                ) from None
            raise DockerError("ERROR", f"Docker 에 붙지 못했다: {exc}") from None
        if res.status_code == 404:
            raise DockerGone("ERROR", f"{path}: 없다")
        if res.status_code >= 400:
            raise DockerError("ERROR", f"{path}: HTTP {res.status_code} {_detail(res)}".strip())
        try:
            return res.json()
        except ValueError:
            raise DockerError("ERROR", f"{path}: 응답이 JSON 이 아니다") from None

    def close(self) -> None:
        self._client.close()


def _detail(res: httpx.Response) -> str:
    try:
        message = res.json().get("message")
    except (ValueError, AttributeError):
        return ""
    return str(message)[:120] if message else ""


# ---------------------------------------------------------------------- 응답 읽기


def mounts_of(mounts: Iterable[Any]) -> list[dict[str, Any]]:
    out = []
    for m in mounts:
        m = as_dict(m)
        destination = as_text(m.get("Destination"))
        if destination is None:
            continue
        out.append(
            {
                "type": as_text(m.get("Type")),
                "source": as_text(m.get("Source")),
                "destination": destination,
                "name": as_text(m.get("Name")) if m.get("Type") == "volume" else None,
                "readonly": m.get("RW") is False,
            }
        )
    return out


def container_entry(item: Mapping[str, Any], detail: Mapping[str, Any] | None) -> dict[str, Any]:
    """목록 한 줄과 상세(없으면 None)로 ContainerReport 의 값(자원 빼고). 목록·포트는 dockerjson.brief_entry."""
    values = brief_entry(item, detail)
    detail = as_dict(detail)
    state = as_dict(detail.get("State"))
    host_config = as_dict(detail.get("HostConfig")) or as_dict(item.get("HostConfig"))
    health = str(as_dict(state.get("Health")).get("Status") or "").lower()
    finished = parse_rfc3339(state.get("FinishedAt"))
    created = as_int(item.get("Created"))
    status = values["state"]
    values.update(
        {
            "health": health if health in _HEALTH else None,
            "created_ts": float(created) if created else None,
            "started_ts": parse_rfc3339(state.get("StartedAt")),
            "finished_ts": finished,
            "exit_code": as_int(state.get("ExitCode"))
            if status not in BOUND_STATES and finished
            else None,
            "oom_killed": state.get("OOMKilled")
            if isinstance(state.get("OOMKilled"), bool)
            else None,
            "restart_count": as_int(detail.get("RestartCount")),
            "restart_policy": as_text(as_dict(host_config.get("RestartPolicy")).get("Name")),
            "mounts": mounts_of(as_list(item.get("Mounts"))),
        }
    )
    return values


# ---------------------------------------------------------------------- cgroup v2


def cgroup_dir(sys_root: str, proc_root: str, cid: str, pid: int | None) -> str | None:
    """컨테이너의 cgroup v2 디렉터리. systemd 드라이버(system.slice/docker-<id>.scope), cgroupfs 드라이버
    (docker/<id>) 순으로 보고, 없으면 주 프로세스의 /proc/<pid>/cgroup 경로에서 ID 가 든 마디까지 쓴다.
    """
    base = os.path.join(sys_root, "fs", "cgroup")
    for rel in (f"system.slice/docker-{cid}.scope", f"docker/{cid}"):
        cand = os.path.join(base, rel)
        if os.path.isfile(os.path.join(cand, "cgroup.procs")):
            return cand
    if not pid:
        return None
    text = read_text(os.path.join(proc_root, str(pid), "cgroup")) or ""
    for line in text.splitlines():
        if not line.startswith("0::"):
            continue
        parts = [p for p in line[3:].strip().split("/") if p]
        for i, part in enumerate(parts):
            if cid in part:
                parts = parts[: i + 1]
                break
        cand = os.path.join(base, *parts)
        if parts and os.path.isfile(os.path.join(cand, "cgroup.procs")):
            return cand
    return None


@dataclass(frozen=True)
class CgroupCounters:
    cpu_usec: int | None = None
    read_bytes: int | None = None
    write_bytes: int | None = None


def _keyed(text: str | None) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("-").isdigit():
            out[parts[0]] = int(parts[1])
    return out


def parse_io_stat(text: str | None) -> tuple[int | None, int | None]:
    """io.stat 의 장치마다 rbytes·wbytes 를 더한다. 파일이 없으면 (None, None), 장치가 없으면 (0, 0)."""
    if text is None:
        return None, None
    read = write = 0
    for line in text.splitlines():
        for item in line.split()[1:]:
            key, _, value = item.partition("=")
            if value.isdigit():
                if key == "rbytes":
                    read += int(value)
                elif key == "wbytes":
                    write += int(value)
    return read, write


def read_cgroup(path: str) -> tuple[CgroupCounters, int | None, int | None]:
    """(누적 카운터, 메모리 사용, 메모리 한도). 메모리 사용은 docker stats 처럼 memory.current - inactive_file."""
    cpu = _keyed(read_text(os.path.join(path, "cpu.stat"))).get("usage_usec")
    read, write = parse_io_stat(read_text(os.path.join(path, "io.stat")))
    current_text = read_text(os.path.join(path, "memory.current"))
    used = int(current_text) if current_text and current_text.isdigit() else None
    if used is not None:
        inactive = _keyed(read_text(os.path.join(path, "memory.stat"))).get("inactive_file", 0)
        if 0 < inactive < used:
            used -= inactive
    limit_text = read_text(os.path.join(path, "memory.max"))
    limit = int(limit_text) if limit_text and limit_text.isdigit() else None
    return CgroupCounters(cpu, read, write), used, limit


def cgroup_rates(prev: CgroupCounters, cur: CgroupCounters, dt: float) -> dict[str, float | None]:
    """직전 보고와의 차이. 카운터가 줄었으면(컨테이너를 다시 띄웠다) None."""

    def rate(a: int | None, b: int | None, scale: float) -> float | None:
        if a is None or b is None or dt <= 0 or b < a:
            return None
        return round((b - a) / dt * scale, 1)

    return {
        "cpu_pct": rate(prev.cpu_usec, cur.cpu_usec, 100 / 1e6),
        "read_bps": rate(prev.read_bytes, cur.read_bytes, 1.0),
        "write_bps": rate(prev.write_bytes, cur.write_bytes, 1.0),
    }


# ---------------------------------------------------------------------- 워커


@dataclass(frozen=True)
class ContainerEntry:
    values: dict[str, Any]  # ContainerReport 의 값 (자원 빼고)
    cgroup: str | None = None  # 도는 컨테이너의 cgroup v2 디렉터리


@dataclass(frozen=True)
class ContainerSnapshot:
    containers: tuple[ContainerEntry, ...] | None = None  # None = Docker 없음·읽지 못함
    version: str | None = None
    api_version: str | None = None
    errors: tuple[ReportError, ...] = ()


class ContainerWorker(Worker):
    name = "docker"

    def __init__(
        self,
        client: DockerClient,
        *,
        period: float,
        sys_root: str = "/sys",
        proc_root: str = "/proc",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(period, clock=clock)
        self.client = client
        self.sys_root = sys_root
        self.proc_root = proc_root
        self.snapshot = ContainerSnapshot()
        self._seen_socket = False

    def run_pass(self) -> None:
        if not self.client.available():
            gone: tuple[ReportError, ...] = ()
            if self._seen_socket:
                message = (
                    f"Docker 소켓이 없어졌다 (Docker 가 멈췄을 수 있다): {self.client.socket_path}"
                )
                gone = (ReportError(scope="node", item="docker", code="ERROR", message=message),)
            self.snapshot = ContainerSnapshot(errors=gone)
            return
        self._seen_socket = True
        started = self._clock()
        try:
            version = as_dict(self.client.get("/version"))
            items = as_list(self.client.get("/containers/json", params={"all": "1"}))
        except DockerError as exc:
            self.snapshot = ContainerSnapshot(errors=(exc.report_error(),))
            return
        entries: list[ContainerEntry] = []
        errors: list[ReportError] = []
        for item in items:
            item = as_dict(item)
            cid = item.get("Id")
            if not isinstance(cid, str) or len(cid) < 12:
                continue
            if self._clock() - started > PASS_DEADLINE_S:
                error = ReportError(
                    scope="node",
                    item="docker",
                    code="ERROR",
                    message=f"Docker 응답이 느리다: {PASS_DEADLINE_S:g}초 안에 컨테이너를 다 읽지 못했다",
                )
                self.snapshot = ContainerSnapshot(errors=(error,))
                return
            try:
                detail = as_dict(self.client.get(f"/containers/{cid}/json"))
            except DockerGone:
                continue  # 목록과 상세 사이에 지워졌다
            except DockerTimeout as exc:
                self.snapshot = ContainerSnapshot(errors=(exc.report_error(),))
                return
            except DockerError as exc:
                detail = None
                errors.append(exc.report_error())
            values = container_entry(item, detail)
            pid = as_int(as_dict(as_dict(detail).get("State")).get("Pid"))
            group = (
                cgroup_dir(self.sys_root, self.proc_root, cid, pid)
                if values["state"] in BOUND_STATES
                else None
            )
            entries.append(ContainerEntry(values, group))
        self.snapshot = ContainerSnapshot(
            containers=tuple(entries),
            version=as_text(version.get("Version")),
            api_version=as_text(version.get("ApiVersion")),
            errors=tuple(errors[:1]),  # 같은 까닭이 컨테이너마다 반복된다
        )


@dataclass(frozen=True)
class DfSnapshot:
    values: dict[str, Any] = field(default_factory=dict)  # DockerInfo 의 디스크 사용량 필드
    errors: tuple[ReportError, ...] = ()


def parse_system_df(data: Mapping[str, Any]) -> dict[str, int | None]:
    """GET /system/df → 이미지(겹치는 층은 한 번), 쓰기 층, 볼륨(크기를 모르는 -1 은 뺀다), 빌드 캐시(공유 안 한 것)."""

    def total(values: Iterable[Any]) -> int | None:
        kept = [v for v in values if isinstance(v, int) and not isinstance(v, bool) and v >= 0]
        return sum(kept) if kept else None

    containers = as_list(data.get("Containers"))
    volumes = as_list(data.get("Volumes"))
    cache = as_list(data.get("BuildCache"))
    layers = data.get("LayersSize")
    return {
        "images_bytes": layers if isinstance(layers, int) and layers >= 0 else None,
        "containers_bytes": total(as_dict(c).get("SizeRw") for c in containers)
        if containers
        else 0,
        "volumes_bytes": total(as_dict(as_dict(v).get("UsageData")).get("Size") for v in volumes)
        if volumes
        else 0,
        "build_cache_bytes": total(
            as_dict(c).get("Size") for c in cache if not as_dict(c).get("Shared")
        )
        if cache
        else 0,
    }


class DockerDfWorker(Worker):
    name = "docker-df"

    def __init__(
        self,
        client: DockerClient,
        *,
        period: float,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(period, clock=clock, after_end=True)
        self.client = client
        self._wall = wall_clock
        self.snapshot = DfSnapshot()

    def run_pass(self) -> None:
        if not self.client.available():
            self.snapshot = DfSnapshot()
            return
        try:
            data = as_dict(self.client.get("/system/df", timeout=DF_TIMEOUT_S))
        except DockerError as exc:  # 지난 값을 그대로 두고 오류만 바꾼다
            self.snapshot = DfSnapshot(self.snapshot.values, (exc.report_error("docker_df"),))
            return
        values: dict[str, Any] = dict(parse_system_df(data))
        values["df_measured_ts"] = self._wall()
        self.snapshot = DfSnapshot(values)


# ---------------------------------------------------------------------- 보고 루프


class ContainerStats:
    """보고 루프에서 도는 컨테이너의 cgroup 을 읽고 직전 보고와의 차이로 속도를 낸다."""

    def __init__(self) -> None:
        self._prev: dict[str, tuple[float, CgroupCounters]] = {}

    def apply(self, entries: Iterable[ContainerEntry], mono: float) -> list[dict[str, Any]]:
        seen: dict[str, tuple[float, CgroupCounters]] = {}
        out = []
        for entry in entries:
            item = dict(entry.values)
            if entry.cgroup is not None:
                counters, used, limit = read_cgroup(entry.cgroup)
                item["mem_used_bytes"] = used
                item["mem_limit_bytes"] = limit
                prev = self._prev.get(item["id"])
                if prev is not None:
                    item.update(cgroup_rates(prev[1], counters, mono - prev[0]))
                seen[item["id"]] = (mono, counters)
            out.append(item)
        self._prev = seen
        return out
