"""가짜 수집기. 스토리지 서버 없이 서버·UI 를 개발하고, 테스트·스크린숏에 쓴다.

같은 노드 이름·시각이면 같은 보고가 나온다. 사용량은 시간에 따라 천천히 늘었다가 주기마다 되돌아가고(정리),
속도·온도·CPU 는 부드럽게 오르내린다.

| 항목 | 내용 |
|---|---|
| 볼륨 | / (ext4, 약 40%), /boot (ext4), /srv/archive (xfs on md0, 약 92% → 경고) |
| ZFS | 풀 tank (raidz2: sde·sdf·sdg). 데이터셋 tank·tank/data·tank/backup 이 같은 이름의 /tank… 에 마운트 |
| md | md0 raid6 (sda1·sdb1·sdc1·sdd1) |
| 디스크 | nvme0n1 (시스템 SSD) + HDD sda~sdg 7개. 모두 SMART 통과 |
| NIC | eno1 (1 Gbps), enp65s0f0 (10 Gbps) |
| 디렉터리 | /srv/archive/projects, /tank/data/datasets, /tank/backup/daily (6시간마다 잰 값) |
| 컨테이너 | minio·nextcloud(app·db)·ftp(포트 범위)·node-exporter(호스트 네트워크)가 돌고, restic-backup(매일 03:00
            UTC 에 40분)·syncthing(멈춤, 포트를 잡아 둔 채)이 멈춰 있다. nextcloud-db 는 127.0.0.1 에만 연다 |

degraded 면 md0 의 sdc1 이 faulty 로 빠져 degraded 가 되고, sdc 의 SMART 가 failed 다 (재할당·보류 섹터 있음).
nextcloud-app 이 메모리 부족으로 2분마다 죽고 다시 뜬다 (restarting, 10분에 재시작 5번).
듣는 포트는 sshd·rpcbind·nfsd·smbd·systemd-resolved 와, 도는 컨테이너가 연 포트마다 docker-proxy, 호스트 네트워크의
node-exporter(9100) 다.
노드를 여러 개 띄우려면 node_name 만 다르게 하면 된다 (nas01, nas02…). 부팅 ID·IP·시리얼이 이름에서 정해지고
이름 끝 숫자에 따라 파형과 사용량이 어긋난다. nas01 은 오프셋 0 이다.
"""

from __future__ import annotations

import math
import re
import time
import uuid
from collections.abc import Callable

from runboard_common.schemas import LAUNCHER_LABEL, ListenPort, PortBinding
from runboard_common.storage import (
    ArrayReport,
    ContainerMount,
    ContainerReport,
    DirUsage,
    DiskReport,
    DockerInfo,
    NetReport,
    StorageNodeInfo,
    StorageReport,
    VolumeReport,
)
from runboard_storage_agent import __version__

_NAMESPACE = uuid.UUID("9f4c2a71-3b5d-4e8f-a1c6-7d2e9b0f5a34")
_EPOCH = 1_760_572_800  # 2025-10-16 00:00 UTC. 가동 시간·사용 시간의 기준
DAY = 86_400
GIB = 2**30
DIR_USAGE_INTERVAL_S = 21_600
POOL_USABLE = 15_740_000_000_000  # raidz2 (16 TB × 3) 의 쓸 수 있는 용량
MD_MEMBERS = ("sda1", "sdb1", "sdc1", "sdd1")
ZFS_MEMBERS = ("sde", "sdf", "sdg")
FAILED_MEMBER = "sdc1"
FAILED_DISK = "sdc"

# (마운트, 장치, 종류, 전체 바이트, 사용 비율, 늘어나는 폭, 주기 일, 예약 비율, inode 수)
_LOCAL_VOLUMES = (
    ("/", "/dev/nvme0n1p2", "ext4", 983_349_346_304, 0.38, 0.04, 14, 0.05, 61_054_976),
    ("/boot", "/dev/nvme0n1p1", "ext4", 2_040_373_248, 0.14, 0.02, 30, 0.05, 131_072),
    ("/srv/archive", "/dev/md0", "xfs", 23_991_808_000_000, 0.91, 0.02, 30, 0.0, 2_343_000_000),
)
# (데이터셋, 마운트, 사용 바이트, 늘어나는 폭, 주기 일)
_DATASETS = (
    ("tank", "/tank", 48 * GIB, 0, 30),
    ("tank/data", "/tank/data", 8_200_000_000_000, 400_000_000_000, 30),
    ("tank/backup", "/tank/backup", 3_100_000_000_000, 250_000_000_000, 7),
)
# (이름, 모델, 크기, HDD 인가, 기준 온도, 시리얼 앞자리, 기준 사용 시간)
_DISKS = (
    ("nvme0n1", "SAMSUNG MZVL21T0HCLR-00B00", 1_024_209_543_168, False, 41, "S676NF0R", 9_400),
    ("sda", "WDC WUH721212ALE6L4", 12_000_138_625_024, True, 35, "8HJ", 21_300),
    ("sdb", "WDC WUH721212ALE6L4", 12_000_138_625_024, True, 36, "8HJ", 21_300),
    ("sdc", "WDC WUH721212ALE6L4", 12_000_138_625_024, True, 37, "8HJ", 21_290),
    ("sdd", "WDC WUH721212ALE6L4", 12_000_138_625_024, True, 35, "8HJ", 21_280),
    ("sde", "ST16000NM001G-2KK103", 16_000_900_661_248, True, 38, "ZL2", 12_050),
    ("sdf", "ST16000NM001G-2KK103", 16_000_900_661_248, True, 39, "ZL2", 12_050),
    ("sdg", "ST16000NM001G-2KK103", 16_000_900_661_248, True, 38, "ZL2", 12_040),
)
# (이름, 링크 속도 Mbps, 수신 기준·폭, 송신 기준·폭 바이트/초)
_NETS = (
    ("eno1", 1_000, 6e6, 4e6, 2e6, 1.5e6),
    ("enp65s0f0", 10_000, 180e6, 120e6, 95e6, 70e6),
)
# (경로, 사용 바이트, 늘어나는 폭, 주기 일)
_DIRS = (
    ("/srv/archive/projects", 14_200_000_000_000, 300_000_000_000, 30),
    ("/tank/data/datasets", 6_100_000_000_000, 350_000_000_000, 30),
    ("/tank/backup/daily", 2_400_000_000_000, 200_000_000_000, 7),
)


MIB = 2**20
GB = 10**9
RESTART_EVERY_S = 120  # degraded 의 nextcloud-app 이 죽는 간격
BACKUP_AT_S = 3 * 3600  # restic-backup 이 매일 시작하는 때 (UTC 03:00)
BACKUP_RUN_S = 40 * 60


def _ports(spec: str) -> list[PortBinding]:
    """'0.0.0.0,:: 9000:9000/tcp 21000-21010:21000-21010' 처럼 적은 포트. 주소는 쉼표로 여럿."""
    addrs, *items = spec.split()
    out = []
    for item in items:
        pair, _, protocol = item.partition("/")
        host, _, inner = pair.partition(":")
        h0, _, h1 = host.partition("-")
        c0 = int(inner.partition("-")[0])
        for i in range(int(h1 or h0) - int(h0) + 1):
            for addr in addrs.split(","):
                out.append(
                    PortBinding(
                        host_ip=addr,
                        host_port=int(h0) + i,
                        container_port=c0 + i,
                        protocol=protocol or "tcp",
                    )
                )
    return out


def _bind(source: str, destination: str, readonly: bool = False) -> ContainerMount:
    return ContainerMount(type="bind", source=source, destination=destination, readonly=readonly)


def _volume(name: str, destination: str) -> ContainerMount:
    return ContainerMount(
        type="volume",
        name=name,
        source=f"/var/lib/docker/volumes/{name}/_data",
        destination=destination,
    )


# 컨테이너. cpu 는 (기준, 폭) 코어 하나 = 100, mem 은 MiB, limit 은 MiB (None = 한도 없음)
_CONTAINERS: tuple[dict, ...] = (
    {
        "name": "minio",
        "image": "minio/minio:RELEASE.2025-09-07T16-13-09Z",
        "project": ("minio", "minio"),
        "network": "minio_default",
        "health": "healthy",
        "ports": "0.0.0.0,:: 9000:9000 9001:9001",
        "mounts": (_bind("/tank/data/minio", "/data"),),
        "cpu": (6, 4),
        "mem": 1_300,
        "limit": None,
        "policy": "unless-stopped",
    },
    {
        "name": "nextcloud-app",
        "image": "nextcloud:29-apache",
        "project": ("nextcloud", "app"),
        "network": "nextcloud_default",
        "ports": "0.0.0.0,:: 8080:80",
        "mounts": (_bind("/tank/data/nextcloud", "/var/www/html"),),
        "cpu": (12, 8),
        "mem": 820,
        "limit": 4_096,
        "policy": "always",
    },
    {
        "name": "nextcloud-db",
        "image": "postgres:16",
        "project": ("nextcloud", "db"),
        "network": "nextcloud_default",
        "health": "healthy",
        "ports": "127.0.0.1 5432:5432",
        "mounts": (_volume("nextcloud_db", "/var/lib/postgresql/data"),),
        "cpu": (3, 2),
        "mem": 410,
        "limit": 2_048,
        "policy": "always",
    },
    {
        "name": "ftp",
        "image": "delfer/alpine-ftp-server:latest",
        "network": "bridge",
        "ports": "0.0.0.0 21:21 21000-21010:21000-21010",
        "mounts": (_bind("/srv/archive/projects", "/ftp/projects", readonly=True),),
        "cpu": (0.4, 0.3),
        "mem": 18,
        "limit": None,
        "policy": "unless-stopped",
    },
    {
        "name": "node-exporter",
        "image": "prom/node-exporter:v1.8.2",
        "network": "host",
        "mounts": (_bind("/", "/host", readonly=True),),
        "cpu": (0.6, 0.4),
        "mem": 24,
        "limit": None,
        "policy": "unless-stopped",
    },
    {
        "name": "restic-backup",
        "image": "restic/restic:0.17.1",
        "network": "bridge",
        "launcher": "jihye",
        "job": "backup",
        "mounts": (
            _bind("/tank/backup", "/backup"),
            _bind("/srv/archive", "/source", readonly=True),
        ),
        "cpu": (85, 15),
        "mem": 640,
        "limit": None,
        "policy": "no",
    },
    {
        "name": "syncthing",
        "image": "syncthing/syncthing:1.27",
        "network": "bridge",
        "launcher": "minsu",
        "stopped": True,
        "ports": "0.0.0.0 8384:8384 22000:22000/tcp 22000:22000/udp 21027:21027/udp",
        "mounts": (_bind("/tank/data/sync", "/var/syncthing"),),
        "policy": "unless-stopped",
    },
)


# 호스트가 듣는 포트 (주소, 포트, 프로토콜, uid, 계정, PID, 명령어). 커널 nfsd 는 프로세스가 없다
_HOST_LISTEN = (
    ("0.0.0.0", 22, "tcp", 0, "root", 1201, "sshd"),
    ("::", 22, "tcp", 0, "root", 1201, "sshd"),
    ("0.0.0.0", 111, "tcp", 108, "_rpc", 902, "rpcbind"),
    ("0.0.0.0", 111, "udp", 108, "_rpc", 902, "rpcbind"),
    ("0.0.0.0", 139, "tcp", 0, "root", 1544, "smbd"),
    ("0.0.0.0", 445, "tcp", 0, "root", 1544, "smbd"),
    ("0.0.0.0", 2049, "tcp", 0, "root", None, None),
    ("127.0.0.53", 53, "tcp", 101, "systemd-resolve", 780, "systemd-resolve"),
    ("127.0.0.53", 53, "udp", 101, "systemd-resolve", 780, "systemd-resolve"),
)
DOCKER_PROXY_PID = 4100


def container_id(node_name: str, name: str) -> str:
    """노드·이름마다 고정된 64자 ID."""
    a = uuid.uuid5(_NAMESPACE, f"runboard-fake-container:{node_name}:{name}")
    b = uuid.uuid5(_NAMESPACE, f"runboard-fake-container2:{node_name}:{name}")
    return a.hex + b.hex


def stable_boot_id(node_name: str) -> str:
    """에이전트를 재시작해도 같은 부팅 ID."""
    return str(uuid.uuid5(_NAMESPACE, f"runboard-fake-storage:{node_name}"))


def _node_number(node_name: str) -> int:
    """이름 끝의 숫자. nas01 → 1, 없으면 이름 해시."""
    m = re.search(r"(\d+)$", node_name)
    if m:
        return int(m.group(1))
    return int(uuid.uuid5(_NAMESPACE, f"runboard-fake-storage-n:{node_name}").int % 200) + 1


def fake_ip(node_name: str) -> str:
    """노드마다 다른 IP. nas01 → 10.0.1.11. GPU 가짜 노드(10.0.0.x)와 겹치지 않는다."""
    return f"10.0.1.{10 + (_node_number(node_name) % 240)}"


def node_offset_s(node_name: str) -> int:
    """노드마다 파형과 사용량을 어긋나게 하는 시간 오프셋(초). nas01 은 0, 하나 건널 때마다 사흘 남짓."""
    return (_node_number(node_name) - 1) * (3 * DAY + 137) % (30 * DAY)


def _wave(t: float, base: float, amp: float, period: float, phase: float = 0.0) -> float:
    return max(0.0, base + amp * math.sin(2 * math.pi * t / period + phase))


def _ramp(t: float, period_days: float) -> float:
    """0 에서 1 로 천천히 늘었다가 주기마다 0 으로 돌아간다."""
    period = period_days * DAY
    return (t % period) / period


class FakeCollector:
    def __init__(
        self,
        node_name: str,
        node_id: str | None = None,
        degraded: bool = False,
        interval: float = 10.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.node_name = node_name
        self.node_id = node_id
        self.degraded = degraded
        self.interval = interval
        self.boot_id = stable_boot_id(node_name)
        self._offset_s = node_offset_s(node_name)
        self._serial_seed = uuid.uuid5(_NAMESPACE, f"runboard-fake-serial:{node_name}").hex.upper()
        self._clock = clock

    def start(self) -> None:
        return None

    def prime(self) -> None:
        return None

    def close(self) -> None:
        return None

    def collect(self) -> StorageReport:
        now = self._clock()
        t = now + self._offset_s
        containers = [self._container(i, spec, now, t) for i, spec in enumerate(_CONTAINERS)]
        datasets = [
            (name, mount, int(used + growth * _ramp(t, days)))
            for name, mount, used, growth, days in _DATASETS
        ]
        return StorageReport(
            node=StorageNodeInfo(
                name=self.node_name,
                node_id=self.node_id,
                ip=fake_ip(self.node_name),
                boot_id=self.boot_id,
                agent_version=__version__,
                measured_ts=now,
                report_interval_s=self.interval,
                os="Ubuntu 22.04.4 LTS",
                kernel="5.15.0-122-generic",
                uptime_s=max(0.0, now - (_EPOCH - 12 * DAY - self._offset_s)),
                cpu_percent=round(min(100.0, _wave(t, 12, 8, 240)), 1),
                load_1m=round(_wave(t, 1.6, 1.0, 300), 2),
                mem_used_mb=round(_wave(t, 21_000, 3_000, 900)),
                mem_total_mb=65_536,
            ),
            volumes=self._volumes(t, datasets),
            disks=[self._disk(i, row, now, t) for i, row in enumerate(_DISKS)],
            arrays=self._arrays(datasets),
            nets=[self._net(i, row, t) for i, row in enumerate(_NETS)],
            dirs=self._dirs(now),
            containers=containers,
            docker=DockerInfo(
                version="27.3.1",
                api_version="1.47",
                images_bytes=18_400_000_000,
                containers_bytes=2_100_000_000,
                volumes_bytes=int(41 * GB + 6 * GB * _ramp(t, 30)),
                build_cache_bytes=3_200_000_000,
                df_measured_ts=now // 3600 * 3600,
            ),
            listen_ports=self._listen(containers),
        )

    def _listen(self, containers: list[ContainerReport]) -> list[ListenPort]:
        out = [
            ListenPort(
                address=addr, port=port, protocol=proto, uid=uid, user=user, pid=pid, command=cmd
            )
            for addr, port, proto, uid, user, pid, cmd in _HOST_LISTEN
        ]
        for i, p in enumerate(p for c in containers if c.state == "running" for p in c.ports):
            out.append(
                ListenPort(
                    address=p.host_ip,
                    port=p.host_port,
                    protocol="udp" if p.protocol == "udp" else "tcp",
                    uid=0,
                    user="root",
                    pid=DOCKER_PROXY_PID + i,
                    command="docker-proxy",
                )
            )
        out.append(
            ListenPort(
                address="::",
                port=9100,
                protocol="tcp",
                uid=65534,
                user="nobody",
                pid=2200,
                command="node_exporter",
                container_id=container_id(self.node_name, "node-exporter"),
            )
        )
        return sorted(out, key=lambda lp: (lp.port, lp.protocol, lp.address))

    def _container(self, index: int, spec: dict, now: float, t: float) -> ContainerReport:
        name = spec["name"]
        started = _EPOCH - 3 * DAY - self._offset_s + index * 60  # 서버가 켜지고 조금 뒤
        state, health = "running", spec.get("health")
        finished = exit_code = None
        oom = False
        restarts = 0
        ports = _ports(spec["ports"]) if spec.get("ports") else []
        if spec.get("stopped"):
            state, started = "exited", started - 9 * DAY
            finished, exit_code = _EPOCH - 2 * DAY - self._offset_s, 0
        elif name == "restic-backup":
            day = (now - BACKUP_AT_S) // DAY * DAY + BACKUP_AT_S  # 가장 최근의 03:00
            started = day
            if now - day >= BACKUP_RUN_S:
                state, finished, exit_code = "exited", day + BACKUP_RUN_S, 0
        elif name == "nextcloud-app" and self.degraded:
            state, oom = "restarting", True
            restarts = 3 + int(now % DAY // RESTART_EVERY_S)  # 하루마다 다시 만든 것처럼 줄어든다
            finished, exit_code = now // RESTART_EVERY_S * RESTART_EVERY_S, 137
            started = finished - RESTART_EVERY_S + 20
        running = state == "running"
        cpu_base, cpu_amp = spec.get("cpu", (0, 0))
        labels = {}
        if spec.get("launcher"):
            labels[LAUNCHER_LABEL] = spec["launcher"]
            labels["runboard.owner"] = spec["launcher"]
        if spec.get("job"):
            labels["runboard.job"] = spec["job"]
        project, service = spec.get("project", (None, None))
        phase = index * 0.9
        return ContainerReport(
            id=container_id(self.node_name, name),
            name=name,
            image=spec["image"],
            state=state,
            network_mode=spec["network"],
            compose_project=project,
            compose_service=service,
            labels=labels,
            ports=ports,
            health=health if running else None,
            created_ts=_EPOCH - 40 * DAY - self._offset_s + index * 3_600,
            started_ts=started,
            finished_ts=finished,
            exit_code=exit_code,
            oom_killed=oom,
            restart_count=restarts,
            restart_policy=spec.get("policy"),
            mounts=list(spec.get("mounts", ())),
            cpu_pct=round(_wave(t, cpu_base, cpu_amp, 180 + index * 40, phase), 1)
            if running
            else None,
            mem_used_bytes=int(_wave(t, spec["mem"], spec["mem"] * 0.08, 600, phase) * MIB)
            if running
            else None,
            mem_limit_bytes=spec["limit"] * MIB if running and spec.get("limit") else None,
            read_bps=round(_wave(t, 2e6, 1.5e6, 300, phase), 1) if running else None,
            write_bps=round(_wave(t, 1e6, 0.8e6, 420, phase), 1) if running else None,
        )

    def _volumes(self, t: float, datasets: list[tuple[str, str, int]]) -> list[VolumeReport]:
        out = []
        for mount, device, fstype, total, frac, span, days, reserve, inodes in _LOCAL_VOLUMES:
            used = int(total * (frac + span * _ramp(t, days)))
            out.append(
                VolumeReport(
                    mount=mount,
                    device=device,
                    fstype=fstype,
                    total_bytes=total,
                    used_bytes=used,
                    free_bytes=max(0, total - used - int(total * reserve)),
                    inodes_total=inodes,
                    inodes_used=int(inodes * min(0.95, frac * 0.3)),
                )
            )
        avail = POOL_USABLE - sum(used for _, _, used in datasets)
        for name, mount, used in datasets:
            out.append(
                VolumeReport(
                    mount=mount,
                    device=name,
                    fstype="zfs",
                    total_bytes=used + avail,
                    used_bytes=used,
                    free_bytes=avail,
                )
            )
        return out

    def _disk(self, index: int, row: tuple, now: float, t: float) -> DiskReport:
        name, model, size, hdd, temp, serial_prefix, hours = row
        failed = self.degraded and name == FAILED_DISK
        phase = index * 0.7
        scale = 1.0 if hdd else 1.8
        read = 0.0 if failed else _wave(t, 18e6 * scale, 12e6 * scale, 300, phase)
        write = 0.0 if failed else _wave(t, 9e6 * scale, 7e6 * scale, 420, phase)
        busy = (
            0.0 if failed else min(100.0, _wave(t, 22 if hdd else 6, 15 if hdd else 4, 360, phase))
        )
        return DiskReport(
            name=name,
            model=model,
            serial=f"{serial_prefix}{self._serial_seed[index * 3 : index * 3 + 6]}",
            size_bytes=size,
            rotational=hdd,
            read_bps=round(read, 1),
            write_bps=round(write, 1),
            read_iops=round(read / 131_072, 1),
            write_iops=round(write / 131_072, 1),
            busy_pct=round(busy, 1),
            temp_c=round(_wave(t, temp, 2, 1_800, phase)),
            smart_health="failed" if failed else "passed",
            power_on_hours=hours + max(0, int((now - _EPOCH) // 3600)),
            reallocated_sectors=(184 if failed else 0) if hdd else None,
            pending_sectors=(24 if failed else 0) if hdd else None,
            media_errors=None if hdd else 0,
        )

    def _arrays(self, datasets: list[tuple[str, str, int]]) -> list[ArrayReport]:
        used = sum(used for _, _, used in datasets)
        return [
            ArrayReport(
                name="md0",
                kind="md",
                level="raid6",
                state="degraded" if self.degraded else "clean",
                healthy=not self.degraded,
                size_bytes=23_998_552_293_376,
                devices=list(MD_MEMBERS),
                failed_devices=[FAILED_MEMBER] if self.degraded else [],
            ),
            ArrayReport(
                name="tank",
                kind="zfs",
                level="raidz2",
                state="ONLINE",
                healthy=True,
                size_bytes=POOL_USABLE,
                used_bytes=used,
                devices=list(ZFS_MEMBERS),
            ),
        ]

    def _net(self, index: int, row: tuple, t: float) -> NetReport:
        name, speed, rx, rx_amp, tx, tx_amp = row
        return NetReport(
            name=name,
            speed_mbps=speed,
            up=True,
            rx_bps=round(_wave(t, rx, rx_amp, 600 + index * 300), 1),
            tx_bps=round(_wave(t, tx, tx_amp, 540 + index * 240), 1),
        )

    def _dirs(self, now: float) -> list[DirUsage]:
        # 6시간마다 잰 값. 잰 시각의 사용량을 보낸다
        offset = self._offset_s % DIR_USAGE_INTERVAL_S
        measured = (now - offset) // DIR_USAGE_INTERVAL_S * DIR_USAGE_INTERVAL_S + offset
        t = measured + self._offset_s
        return [
            DirUsage(path=p, used_bytes=int(used + grow * _ramp(t, days)), measured_ts=measured)
            for p, used, grow, days in _DIRS
        ]
