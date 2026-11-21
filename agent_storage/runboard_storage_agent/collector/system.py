"""실제 수집기. 리눅스의 /proc·/sys·statvfs 와 smartctl·zpool·du 로 스토리지 노드의 상태를 읽는다.

collect() 는 보고 루프에서 돌며 /proc·/sys 와 로컬 파일시스템의 statvfs 만 읽는다 (FUSE 마운트의 statvfs 는
도우미 스레드에서 부르고 시간 제한을 둔다). 외부 명령은 워커 스레드(smart·zpool·du)에서 돌고 collect() 는 워커마다
가장 최근 결과를 쓴다. 명령 하나가 시간 제한의 3배를 넘게 돌고 있으면 (node, smart|zpool, ERROR, "응답 없음") 을
붙이고 지난 값을 그대로 보낸다.
--once 는 start() 대신 prime() 으로 smart·zpool·Docker 목록·듣는 포트를 한 바퀴씩 이 스레드에서 돌고, du 와
Docker 디스크 사용량은 돌지 않는다. 듣는 포트는 collector/ports.py 의 워커가 읽는다. Docker 는 collector/containers.py 의 워커 둘(목록, 디스크 사용량)이 읽고, 도는 컨테이너의
cgroup 은 보고마다 이 루프가 읽는다.

/proc·/sys·/etc 위치, 명령 실행기(runner), statvfs, 시계는 테스트에서 바꿀 수 있다.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any

import psutil

from runboard_common.schemas import ReportError
from runboard_common.storage import StorageReport
from runboard_storage_agent import __version__
from runboard_storage_agent.collector.containers import (
    ContainerStats,
    ContainerWorker,
    DockerClient,
    DockerDfWorker,
)
from runboard_storage_agent.collector.dirs import DuSnapshot, DuWorker
from runboard_storage_agent.collector.disks import (
    DiskCounters,
    discover_disks,
    disk_rates,
    parse_diskstats,
)
from runboard_storage_agent.collector.md import read_md_arrays
from runboard_storage_agent.collector.nets import NetCounters, net_rates, read_nets
from runboard_storage_agent.collector.ports import ListenWorker
from runboard_storage_agent.collector.smart import SmartWorker
from runboard_storage_agent.collector.volumes import TimedStatvfs, read_volumes
from runboard_storage_agent.collector.zfs import ZpoolWorker
from runboard_storage_agent.commands import Runner
from runboard_storage_agent.config import AgentConfig
from runboard_storage_agent.files import read_text
from runboard_storage_agent.hostinfo import (
    local_ip,
    read_boot_id,
    read_kernel,
    read_load_1m,
    read_os_release,
    read_uptime,
)
from runboard_storage_agent.limits import build_report
from runboard_storage_agent.workers import HUNG_MESSAGE, Worker


class SystemCollector:
    def __init__(
        self,
        cfg: AgentConfig,
        *,
        proc_root: str = "/proc",
        sys_root: str = "/sys",
        etc_root: str = "/etc",
        runner: Runner | None = None,
        statvfs: Callable[[str], Any] = os.statvfs,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        docker: DockerClient | None = None,
    ) -> None:
        """docker 는 테스트용 클라이언트다. 주지 않으면 cfg.docker_socket 에 붙는다 (cfg.containers 일 때)."""
        self.cfg = cfg
        self.proc_root = proc_root
        self.sys_root = sys_root
        self.etc_root = etc_root
        self._statvfs = statvfs
        self.fuse_statvfs = TimedStatvfs(statvfs)
        self._clock = clock
        self._wall = wall_clock
        self.smart = SmartWorker(
            sys_root, enabled=cfg.smart, period=cfg.smart_interval, runner=runner, clock=clock
        )
        self.zpool = ZpoolWorker(period=cfg.interval, runner=runner, clock=clock)
        self.du = (
            DuWorker(
                cfg.dir_usage_paths,
                period=cfg.dir_usage_interval,
                runner=runner,
                clock=clock,
                wall_clock=wall_clock,
            )
            if cfg.dir_usage_paths
            else None
        )
        self.docker: DockerClient | None = None
        self.containers: ContainerWorker | None = None
        self.docker_df: DockerDfWorker | None = None
        if cfg.containers:
            self.docker = docker or DockerClient(cfg.docker_socket)
            self.containers = ContainerWorker(
                self.docker,
                period=cfg.containers_interval,
                sys_root=sys_root,
                proc_root=proc_root,
                clock=clock,
            )
            self.docker_df = DockerDfWorker(
                self.docker, period=cfg.docker_df_interval, clock=clock, wall_clock=wall_clock
            )
        self._container_stats = ContainerStats()
        self.ports = (
            ListenWorker(period=cfg.ports_interval, proc_root=proc_root, clock=clock)
            if cfg.ports
            else None
        )
        self.boot_id = read_boot_id(proc_root)
        self._prev_disks: dict[str, tuple[float, DiskCounters]] = {}
        self._prev_nets: dict[str, tuple[float, NetCounters]] = {}
        psutil.cpu_percent(interval=None)  # 첫 호출은 기준점만 잡는다

    @property
    def workers(self) -> list[Worker]:
        workers = (self.smart, self.zpool, self.du, self.containers, self.docker_df, self.ports)
        return [w for w in workers if w is not None]

    def start(self) -> None:
        for worker in self.workers:
            worker.start()

    def prime(self) -> None:
        """--once: SMART·zpool·Docker 목록·듣는 포트를 한 바퀴씩 지금 돈다. du 와 Docker 디스크 사용량은 돌지 않는다."""
        self.smart.run_once()
        self.zpool.run_once()
        if self.containers is not None:
            self.containers.run_once()
        if self.ports is not None:
            self.ports.run_once()

    def close(self) -> None:
        for worker in self.workers:
            worker.stop()
        if self.docker is not None:
            self.docker.close()

    # ------------------------------------------------------------------ 수집

    def collect(self) -> StorageReport:
        now = self._wall()
        mono = self._clock()
        errors: list[ReportError] = []
        volumes = read_volumes(
            self.proc_root, self.cfg.exclude_mounts, self._statvfs, errors, self.fuse_statvfs
        )
        disks = self._disks(mono, errors)
        zfs = self.zpool.snapshot
        du = self.du.current(mono) if self.du else DuSnapshot()
        errors += [*self.smart.snapshot.errors, *zfs.errors, *du.errors]
        for worker in (self.smart, self.zpool):
            if worker.hung(mono):
                errors.append(
                    ReportError(scope="node", item=worker.name, code="ERROR", message=HUNG_MESSAGE)
                )
        containers, docker = self._docker(mono, errors)
        listen = None
        if self.ports is not None:
            errors += self.ports.snapshot.errors
            listen = self.ports.snapshot.ports
        return build_report(
            self._node(now),
            volumes=volumes,
            disks=disks,
            arrays=[*read_md_arrays(self.sys_root), *zfs.arrays],
            nets=self._nets(mono),
            dirs=du.dirs,
            errors=errors,
            containers=containers,
            docker=docker,
            listen_ports=listen,
        )

    def _docker(
        self, mono: float, errors: list[ReportError]
    ) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
        """(컨테이너 목록, Docker 정보). Docker 를 읽지 않거나 없으면 (None, None)."""
        if self.containers is None or self.docker_df is None:
            return None, None
        snap = self.containers.snapshot
        df = self.docker_df.snapshot
        errors += [*snap.errors, *df.errors]
        if snap.containers is None:
            self._container_stats = ContainerStats()  # 다시 읽히면 속도를 처음부터 잰다
            docker = None
        else:
            docker = {"version": snap.version, "api_version": snap.api_version, **df.values}
        containers = (
            None if snap.containers is None else self._container_stats.apply(snap.containers, mono)
        )
        return containers, docker

    def _node(self, now: float) -> dict[str, Any]:
        vm = psutil.virtual_memory()
        return {
            "name": self.cfg.node_name,
            "node_id": self.cfg.node_id,
            "ip": local_ip(),
            "boot_id": self.boot_id,
            "agent_version": __version__,
            "measured_ts": now,
            "report_interval_s": self.cfg.interval,
            "os": read_os_release(self.etc_root),
            "kernel": read_kernel(self.proc_root),
            "uptime_s": read_uptime(self.proc_root),
            "cpu_percent": min(100.0, max(0.0, psutil.cpu_percent(interval=None))),
            "load_1m": read_load_1m(self.proc_root),
            "mem_used_mb": int(vm.used / 2**20),
            "mem_total_mb": int(vm.total / 2**20),
        }

    def _disks(self, mono: float, errors: list[ReportError]) -> list[dict[str, Any]]:
        text = read_text(os.path.join(self.proc_root, "diskstats"))
        if text is None:
            errors.append(
                ReportError(
                    scope="node", item="diskstats", code="ERROR", message="diskstats 를 읽지 못했다"
                )
            )
        counters = parse_diskstats(text or "")
        smart = self.smart.snapshot.values
        seen: dict[str, tuple[float, DiskCounters]] = {}
        out = []
        for info in discover_disks(self.sys_root):
            item: dict[str, Any] = {
                "name": info.name,
                "model": info.model,
                "serial": info.serial,
                "size_bytes": info.size_bytes,
                "rotational": info.rotational,
            }
            cur = counters.get(info.name)
            if cur is not None:
                prev = self._prev_disks.get(info.name)
                if prev is not None:
                    item.update(disk_rates(prev[1], cur, mono - prev[0]))
                seen[info.name] = (mono, cur)
            item.update(smart.get(info.name, {}))  # SMART 의 모델명·시리얼이 sysfs 값을 덮는다
            out.append(item)
        self._prev_disks = seen
        return out

    def _nets(self, mono: float) -> list[dict[str, Any]]:
        seen: dict[str, tuple[float, NetCounters]] = {}
        out = []
        for item, cur in read_nets(self.sys_root):
            prev = self._prev_nets.get(item["name"])
            if prev is not None:
                item.update(net_rates(prev[1], cur, mono - prev[0]))
            seen[item["name"]] = (mono, cur)
            out.append(item)
        self._prev_nets = seen
        return out
