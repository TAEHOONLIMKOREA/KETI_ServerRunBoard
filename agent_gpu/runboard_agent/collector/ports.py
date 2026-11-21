"""서버별 포트 현황: Docker 컨테이너가 연 포트와 호스트가 듣는 포트 (GPU 에이전트).

PortWorker 스레드가 ports_interval(기본 30초)마다 읽어 스냅숏을 만든다. 보고 루프는 1초마다 수집하지만 포트는 보고마다
싣지 않는다. 아직 보내지 않은 새 스냅숏이 있을 때 다음에 보내는 보고 하나에만 싣고(attach), 그 보고를 보내는 데
성공하면 보낸 것으로 친다(delivered). 그 밖의 보고는 containers·listen_ports 가 None(이번 보고에서 읽지 않음)이다.

- 컨테이너: collector/containers.py 가 docker 패키지로 읽는다. Docker 소켓이 없으면 None 이고 오류도 없다 (듣는 포트만
  보낸다). 붙지 못하거나 실패하면 None 과 (node, docker, …) 오류다
- 듣는 포트: runboard_common.listen. 에이전트는 비root(runboard 계정)라 다른 계정의 프로세스를 읽지 못해 계정까지만
  붙인다 (호스트 네트워크 컨테이너도 그 컨테이너인지 모른다)
- 한도: 컨테이너 MAX_CONTAINERS 개, 컨테이너마다 포트 MAX_CONTAINER_PORTS·라벨 MAX_CONTAINER_LABELS 개, 포트 합계
  MAX_PORTS 개 (컨테이너 포트가 먼저다). 컨테이너 목록 JSON 이 CONTAINER_BUDGET 을 넘으면 그 뒤 컨테이너는 라벨을 빼고
  CONTAINER_HARD_BUDGET 을 넘으면 그 뒤는 뺀다 (보고 본문 상한 2 MiB). 자르거나 뺀 것은 (node, ports, NOT_SUPPORTED)
포트 현황의 오류는 모두 item 이 docker·ports 다. 서버는 이것을 GPU 건강에 넣지 않고 포트 현황에 따로 보인다.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from runboard_common.listen import read_listen_ports
from runboard_common.schemas import (
    MAX_CONTAINER_LABELS,
    MAX_CONTAINER_PORTS,
    MAX_CONTAINERS,
    MAX_PORTS,
    ContainerBrief,
    ListenPort,
    NodeReport,
    ReportError,
)

log = logging.getLogger(__name__)

DOCKER_SOCKET = "/var/run/docker.sock"
DOCKER_TIMEOUT_S = 10.0
MESSAGE_LEN = 200
CONTAINER_BUDGET = 1024 * 1024
CONTAINER_HARD_BUDGET = 1280 * 1024
_CLIP = {
    "name": 128,
    "image": 256,
    "state": 16,
    "network_mode": 64,
    "compose_project": 128,
    "compose_service": 128,
}
_LISTEN_CLIP = {"address": 64, "user": 32, "command": 64}

Source = Callable[
    [], tuple[list[dict[str, Any]] | None, list[dict[str, Any]] | None, list[ReportError]]
]


def _note(message: str, code: str = "NOT_SUPPORTED") -> ReportError:
    return ReportError(scope="node", item="ports", code=code, message=message[:MESSAGE_LEN])


def _clip(value: Any, limit: int) -> Any:
    return value[:limit] if isinstance(value, str) else value


def _brief(raw: Mapping[str, Any], errors: list[ReportError]) -> ContainerBrief | None:
    item = {k: _clip(v, _CLIP[k]) if k in _CLIP else v for k, v in raw.items()}
    labels = {
        k: _clip(v, 256)
        for k, v in (item.get("labels") or {}).items()
        if isinstance(k, str) and 0 < len(k) <= 128
    }
    item["labels"] = dict(list(labels.items())[:MAX_CONTAINER_LABELS])
    ports = list(item.get("ports") or [])
    if len(ports) > MAX_CONTAINER_PORTS:
        errors.append(
            _note(
                f"container:{raw.get('name')} 의 포트 {len(ports)}개 중 {MAX_CONTAINER_PORTS}개만 보낸다"
            )
        )
        ports = ports[:MAX_CONTAINER_PORTS]
    item["ports"] = ports
    try:
        return ContainerBrief.model_validate(item)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        errors.append(
            _note(f"container:{raw.get('name')} 이 보고 형식에 맞지 않아 뺐다: {where}", "ERROR")
        )
        return None


def fit_ports(
    containers: Iterable[Mapping[str, Any]] | None,
    listen: Iterable[Mapping[str, Any]] | None,
    errors: list[ReportError],
) -> tuple[list[ContainerBrief] | None, list[ListenPort] | None]:
    """dict 로 읽은 값을 검증하고 한도에 맞춘다. None 은 그대로 None (읽지 못함)."""
    out_c: list[ContainerBrief] | None = None
    left = MAX_PORTS
    if containers is not None:
        models = [m for m in (_brief(raw, errors) for raw in containers) if m is not None]
        if len(models) > MAX_CONTAINERS:
            errors.append(_note(f"containers {len(models)}개 중 {MAX_CONTAINERS}개만 보낸다"))
            models = models[:MAX_CONTAINERS]
        out_c, size, cut, slim = [], 0, 0, 0
        for model in models:
            if len(model.ports) > left:
                cut += len(model.ports) - left
                model = model.model_copy(update={"ports": model.ports[: max(0, left)]})
            left -= len(model.ports)
            length = len(model.model_dump_json())
            if size + length > CONTAINER_BUDGET and model.labels:
                model = model.model_copy(update={"labels": {}})
                length = len(model.model_dump_json())
                slim += 1
            if size + length > CONTAINER_HARD_BUDGET:
                errors.append(
                    _note(f"containers 가 너무 커서 {len(models)}개 중 {len(out_c)}개만 보낸다")
                )
                break
            size += length
            out_c.append(model)
        if cut:
            errors.append(_note(f"포트가 {MAX_PORTS}개를 넘어 {cut}개를 뺐다"))
        if slim:
            errors.append(_note(f"containers 가 커서 {slim}개의 라벨을 뺐다"))
    out_l: list[ListenPort] | None = None
    if listen is not None:
        out_l, bad = [], 0
        for raw in listen:
            item = {
                k: _clip(v, _LISTEN_CLIP[k]) if k in _LISTEN_CLIP else v for k, v in raw.items()
            }
            try:
                out_l.append(ListenPort.model_validate(item))
            except ValidationError:
                bad += 1
        if bad:
            errors.append(_note(f"듣는 포트 {bad}개가 보고 형식에 맞지 않아 뺐다", "ERROR"))
        if len(out_l) > left:
            errors.append(
                _note(f"포트가 {MAX_PORTS}개를 넘어 듣는 포트 {len(out_l) - left}개를 뺐다")
            )
            out_l = out_l[: max(0, left)]
    return out_c, out_l


class SystemPortSource:
    """실제 노드: docker 패키지로 컨테이너를, /proc/net 으로 듣는 포트를 읽는다."""

    def __init__(self, socket_path: str = DOCKER_SOCKET, proc_root: str = "/proc") -> None:
        self.socket_path = socket_path
        self.proc_root = proc_root
        self._client: Any = None

    def __call__(
        self,
    ) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]] | None, list[ReportError]]:
        errors: list[ReportError] = []
        listen, failed = read_listen_ports(self.proc_root)
        if failed:
            errors.append(_note(f"읽지 못했다: {', '.join(failed)}", "ERROR"))
        return self._containers(errors), listen, errors

    def _containers(self, errors: list[ReportError]) -> list[dict[str, Any]] | None:
        if not os.environ.get("DOCKER_HOST") and not os.path.exists(self.socket_path):
            self._client = None
            return None  # Docker 가 없는 노드
        from runboard_agent.collector.containers import list_containers

        try:
            if self._client is None:
                import docker

                self._client = docker.from_env(timeout=DOCKER_TIMEOUT_S)
            return list_containers(self._client)
        except Exception as exc:
            self._client = None  # 다음 바퀴에 다시 붙는다
            text = str(exc)
            code = "NO_PERMISSION" if "Permission denied" in text else "ERROR"
            errors.append(
                ReportError(
                    scope="node",
                    item="docker",
                    code=code,
                    message=f"Docker 를 읽지 못했다: {text}"[:MESSAGE_LEN],
                )
            )
            return None

    def close(self) -> None:
        if self._client is not None:
            with contextlib.suppress(Exception):
                self._client.close()


@dataclass(frozen=True)
class PortSnapshot:
    seq: int
    containers: list[ContainerBrief] | None
    listen_ports: list[ListenPort] | None
    errors: list[ReportError] = field(default_factory=list)


class PortWorker:
    """ports_interval 마다 포트를 읽는 데몬 스레드. 보낼 보고에 아직 보내지 않은 스냅숏을 싣는다."""

    def __init__(self, source: Source, period: float) -> None:
        self._source = source
        self.period = period
        self._lock = threading.Lock()
        self._latest: PortSnapshot | None = None
        self._sent = 0
        self._seq = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self) -> None:
        try:
            containers, listen, errors = self._source()
            fitted = fit_ports(containers, listen, errors)
        except Exception:
            log.exception("포트 읽기 실패")
            return
        with self._lock:
            self._seq += 1
            self._latest = PortSnapshot(self._seq, *fitted, errors)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="runboard-ports", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        close = getattr(self._source, "close", None)
        if close is not None:
            close()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(self.period)

    def pending(self) -> PortSnapshot | None:
        with self._lock:
            latest = self._latest
            return latest if latest is not None and latest.seq > self._sent else None

    def delivered(self, snap: PortSnapshot) -> None:
        with self._lock:
            self._sent = max(self._sent, snap.seq)

    def attach(self, report: NodeReport) -> tuple[NodeReport, PortSnapshot | None]:
        """보낼 보고에 새 스냅숏을 싣는다. 없으면 그대로."""
        snap = self.pending()
        if snap is None:
            return report, None
        update = {
            "containers": snap.containers,
            "listen_ports": snap.listen_ports,
            "errors": [*report.errors, *snap.errors],
        }
        return report.model_copy(update=update), snap
