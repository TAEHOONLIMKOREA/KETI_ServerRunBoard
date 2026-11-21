import json
import threading

import pytest

from runboard_common.storage import StorageReport
from runboard_storage_agent.collector.system import SystemCollector
from runboard_storage_agent.config import AgentConfig

MOUNTINFO = """\
28 29 0:25 / /run rw,nosuid,nodev - tmpfs tmpfs rw,size=6541196k
29 1 259:2 / / ro,relatime shared:1 - ext4 /dev/nvme0n1p2 rw,errors=remount-ro
30 29 9:0 / /srv ro,relatime shared:2 - xfs /dev/md0 rw,attr2
31 29 0:51 / /tank ro,noatime shared:3 - zfs tank rw,xattr
32 31 0:52 / /tank/data ro,noatime shared:4 - zfs tank/data rw,xattr
"""
DISKSTATS = """\
 259       0 nvme0n1 {n} 0 {n}0 0 {n} 0 {n}0 0 0 {n} 0
   8       0 sda {n} 0 {n}00 0 {n} 0 {n}00 0 0 {n} 0
   8      16 sdb {n} 0 {n}00 0 {n} 0 {n}00 0 0 {n} 0
   9       0 md0 {n} 0 {n}00 0 {n} 0 {n}00 0 0 0 0
"""
ZPOOL_STATUS = """\
  pool: tank
 state: ONLINE
config:

\tNAME        STATE     READ WRITE CKSUM
\ttank        ONLINE       0     0     0
\t  mirror-0  ONLINE       0     0     0
\t    sdc     ONLINE       0     0     0
\t    sdd     ONLINE       0     0     0
"""


def _smart(model, serial, temp, passed=True, **extra):
    return json.dumps(
        {
            "smartctl": {"version": [7, 2], "exit_status": 0},
            "model_name": model,
            "serial_number": serial,
            "smart_status": {"passed": passed},
            "temperature": {"current": temp},
            "power_on_time": {"hours": 100},
            **extra,
        }
    )


def build_nas(tree):
    tree.write("proc/self/mountinfo", MOUNTINFO)
    tree.write("proc/diskstats", DISKSTATS.format(n=1000))
    tree.write("proc/uptime", "12345.67 99999.00\n")
    tree.write("proc/loadavg", "0.52 0.40 0.30 1/234 5678\n")
    tree.write("proc/sys/kernel/random/boot_id", "4b1c7d3e-0000-4000-8000-000000000001\n")
    tree.write("proc/sys/kernel/osrelease", "6.8.0-test\n")
    tree.write("etc/os-release", 'NAME="Ubuntu"\nPRETTY_NAME="Ubuntu 24.04.1 LTS"\nID=ubuntu\n')
    tree.block_disk("nvme0n1", 2000, rotational=0, device_target="sys/class/nvme/nvme0")
    tree.write("sys/class/nvme/nvme0/model", "Samsung SSD 980 PRO 2TB\n")
    tree.block_disk("sda", 4000, model="WDC WUH721212AL")
    tree.block_disk("sdb", 4000, model="WDC WUH721212AL")
    tree.write("sys/block/md0/size", "8000\n")
    for key, value in {"level": "raid1", "array_state": "clean", "degraded": "0"}.items():
        tree.write(f"sys/block/md0/md/{key}", f"{value}\n")
    for member in ("sda1", "sdb1"):
        tree.write(f"sys/block/md0/md/dev-{member}/state", "in_sync\n")
    for name, physical in (("eno1", True), ("bond0", False)):
        base = f"sys/class/net/{name}"
        if physical:
            tree.link(f"{base}/device", f"sys/devices/pci/{name}")
        tree.write(f"{base}/speed", "1000\n")
        tree.write(f"{base}/operstate", "up\n")
        tree.write(f"{base}/statistics/rx_bytes", "1000\n")
        tree.write(f"{base}/statistics/tx_bytes", "2000\n")


def nas_runner(helpers):
    j = ("smartctl", "-j", "-i", "-H", "-A", "-n", "standby")
    return helpers.CannedRunner(
        {
            ("smartctl", "--version"): helpers.ok("smartctl 7.2 2020-12-30 r5155"),
            (*j, "/dev/sda"): helpers.ok(_smart("WDC WUH721212ALE6L4", "8HJA", 35)),
            (*j, "/dev/sdb"): helpers.ok(_smart("WDC WUH721212ALE6L4", "8HJB", 36, False), 8),
            (*j, "/dev/nvme0"): helpers.ok(
                _smart(
                    "Samsung SSD 980 PRO 2TB",
                    "S6B0",
                    41,
                    nvme_smart_health_information_log={"media_errors": 2},
                )
            ),
            ("zpool", "list"): helpers.ok("tank\tONLINE\n"),
            ("zfs", "list"): helpers.ok("tank\t3000\t7000\n"),
            ("zpool", "status"): helpers.ok(ZPOOL_STATUS),
        }
    )


@pytest.fixture
def nas(tree, helpers):
    build_nas(tree)
    stats = {
        "/": helpers.FakeStat(blocks=1000, bfree=600, bavail=550, files=100, ffree=90),
        "/srv": helpers.FakeStat(blocks=2000, bfree=100, bavail=100, files=10, ffree=5),
        "/tank": helpers.FakeStat(blocks=1708, bfree=1708, bavail=1708),
        "/tank/data": helpers.FakeStat(blocks=2441, bfree=1708, bavail=1708),
    }
    clock = {"t": 1000.0}

    def make(**cfg):
        runner = nas_runner(helpers)
        collector = SystemCollector(
            AgentConfig(
                node_name="nas01",
                node_id="nas01-id",
                docker_socket=f"{tree.root}/run/docker.sock",  # 없다: Docker 가 없는 서버
                ports=False,  # 듣는 포트는 test_containers 에서 본다
                **cfg,
            ),
            proc_root=tree.proc,
            sys_root=tree.sys,
            etc_root=tree.etc,
            runner=runner,
            statvfs=lambda path: stats[path],
            clock=lambda: clock["t"],
            wall_clock=lambda: 1_760_600_000.0 + clock["t"],
        )
        return collector, runner

    return make, clock


def test_full_report_from_fake_nas(nas):
    make, _ = nas
    collector, _ = make()
    collector.prime()
    report = collector.collect()
    StorageReport.model_validate(report.model_dump(mode="json"))
    node = report.node
    assert (node.name, node.node_id, node.boot_id) == (
        "nas01",
        "nas01-id",
        "4b1c7d3e-0000-4000-8000-000000000001",
    )
    assert (node.os, node.kernel, node.uptime_s, node.load_1m) == (
        "Ubuntu 24.04.1 LTS",
        "6.8.0-test",
        12345.67,
        0.52,
    )
    assert node.report_interval_s == 10.0 and node.measured_ts == 1_760_601_000.0
    assert [(v.mount, v.device, v.readonly) for v in report.volumes] == [
        ("/", "/dev/nvme0n1p2", False),
        ("/srv", "/dev/md0", False),
        ("/tank", "tank", False),
        ("/tank/data", "tank/data", False),
    ]
    disks = {d.name: d for d in report.disks}
    assert list(disks) == ["nvme0n1", "sda", "sdb"]
    assert (disks["sda"].model, disks["sda"].serial) == ("WDC WUH721212ALE6L4", "8HJA"), (
        "SMART 모델명·시리얼이 sysfs 값을 덮는다"
    )
    assert disks["sdb"].smart_health == "failed" and disks["sda"].smart_health == "passed"
    assert disks["nvme0n1"].media_errors == 2 and disks["nvme0n1"].temp_c == 41
    assert disks["sda"].read_bps is None, "첫 수집은 속도가 없다"
    assert [(a.name, a.kind, a.level) for a in report.arrays] == [
        ("md0", "md", "raid1"),
        ("tank", "zfs", "mirror"),
    ]
    assert report.arrays[1].size_bytes == 10000 and report.arrays[1].used_bytes == 3000
    assert [n.name for n in report.nets] == ["eno1"]
    assert report.dirs == [] and report.errors == []
    assert report.containers is None and report.docker is None, "Docker 가 없는 서버"


def test_collect_never_runs_commands_and_computes_rates(nas, tree):
    make, clock = nas
    collector, runner = make()
    collector.prime()
    calls = len(runner.calls)
    collector.collect()
    tree.write("proc/diskstats", DISKSTATS.format(n=2000))
    tree.write("sys/class/net/eno1/statistics/rx_bytes", "11000\n")
    clock["t"] += 10.0
    report = collector.collect()
    assert len(runner.calls) == calls, "루프는 외부 명령을 부르지 않는다"
    sda = next(d for d in report.disks if d.name == "sda")
    assert sda.read_bps == pytest.approx((200000 - 100000) * 512 / 10)
    assert sda.read_iops == pytest.approx(100.0) and sda.busy_pct == pytest.approx(10.0)
    assert report.nets[0].rx_bps == pytest.approx(1000.0) and report.nets[0].tx_bps == 0.0


def test_exclude_mounts_and_smart_off(nas):
    make, _ = nas
    collector, runner = make(exclude_mounts=("/tank*",), smart=False)
    collector.prime()
    report = collector.collect()
    assert [v.mount for v in report.volumes] == ["/", "/srv"]
    assert all(c[0] != "smartctl" for c in runner.calls)
    assert {d.smart_health for d in report.disks} == {None}
    assert report.errors == [], "smart = false 면 SMART 오류도 없다"


def test_stalled_fuse_mount_does_not_hold_up_the_report(tree, helpers):
    build_nas(tree)
    tree.write(
        "proc/self/mountinfo",
        MOUNTINFO + "33 29 8:49 / /mnt/usb rw,relatime - fuseblk /dev/sdd1 rw,user_id=0\n",
    )
    release = threading.Event()

    def statvfs(path):
        if path == "/mnt/usb":
            release.wait(10)  # 멈춘 FUSE 데몬
        return helpers.FakeStat(blocks=10, bfree=5, bavail=5)

    collector = SystemCollector(
        AgentConfig(node_name="nas01", smart=False, containers=False, ports=False),
        proc_root=tree.proc,
        sys_root=tree.sys,
        etc_root=tree.etc,
        runner=nas_runner(helpers),
        statvfs=statvfs,
    )
    collector.fuse_statvfs.timeout = 0.2
    try:
        report = collector.collect()
    finally:
        release.set()
        collector.close()
    assert [v.mount for v in report.volumes] == ["/", "/srv", "/tank", "/tank/data"]
    assert [(e.scope, e.item, e.code, e.message) for e in report.errors] == [
        ("volume:/mnt/usb", "statvfs", "ERROR", "응답 없음")
    ]
