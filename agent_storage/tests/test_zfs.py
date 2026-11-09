from runboard_storage_agent.collector.zfs import (
    ZpoolWorker,
    parse_zfs_list,
    parse_zpool_list,
    parse_zpool_status,
    vdev_type,
)
from runboard_storage_agent.commands import CommandResult

STATUS_ONLINE = """\
  pool: tank
 state: ONLINE
  scan: scrub repaired 0B in 05:12:33 with 0 errors on Sun Oct 12 05:36:34 2025
config:

\tNAME        STATE     READ WRITE CKSUM
\ttank        ONLINE       0     0     0
\t  raidz2-0  ONLINE       0     0     0
\t    sda     ONLINE       0     0     0
\t    sdb     ONLINE       0     0     0
\t    sdc     ONLINE       0     0     0
\t    sdd     ONLINE       0     0     0
\tlogs
\t  nvme0n1p1  ONLINE       0     0     0
\tcache
\t  nvme0n1p2  ONLINE       0     0     0
\tspares
\t  sdg       AVAIL

errors: No known data errors
"""

STATUS_DEGRADED = """\
  pool: backup
 state: DEGRADED
status: One or more devices are faulted in response to persistent errors.
\tSufficient replicas exist for the pool to continue functioning in a
\tdegraded state.
action: Replace the faulted device, or use 'zpool clear' to mark the device
\trepaired.
  scan: resilver in progress since Mon Nov  3 10:00:00 2025
\t1.23T scanned at 512M/s, 800G issued at 333M/s, 4.00T total
\t133G resilvered, 19.53% done, 02:43:12 to go
config:

\tNAME           STATE     READ WRITE CKSUM
\tbackup         DEGRADED     0     0     0
\t  mirror-0     DEGRADED     0     0     0
\t    sde        ONLINE       0     0     0
\t    sdf        FAULTED      3   112     0  too many errors
\t  mirror-1     ONLINE       0     0     0
\t    sdh        ONLINE       0     0     0
\t    replacing-1  DEGRADED   0     0     0
\t      sdi      OFFLINE      0     0     0
\t      sdj      ONLINE       0     0     0  (resilvering)

errors: No known data errors

  pool: scratch
 state: ONLINE
  scan: scrub in progress since Sun Nov  2 00:24:01 2025
\t1.40T scanned out of 9.31T at 1.02G/s, 2h14m to go
\t0B repaired, 15.04% done
config:

\tNAME        STATE     READ WRITE CKSUM
\tscratch     ONLINE       0     0     0
\t  nvme1n1   ONLINE       0     0     0
\t  nvme2n1   ONLINE       0     0     0

errors: No known data errors

  pool: odd
 state: ONLINE
  scan: none requested
config:

\tNAME                 STATE     READ WRITE CKSUM
\todd                  ONLINE       0     0     0
\t  mirror-0           ONLINE       0     0     0
\t    sdk              ONLINE       0     0     0
\t    sdl              ONLINE       0     0     0
\t  sdm                ONLINE       0     0     0
\t  raidz1-2           ONLINE       0     0     0
\t    sdn              ONLINE       0     0     0
\t    spare-1          ONLINE       0     0     0
\t      sdo            ONLINE       0     0     0
\t      sdp            ONLINE       0     0     0
\t    sdq              ONLINE       0     0     0
\tspares
\t  sdp                INUSE     currently in use

errors: No known data errors
"""


def test_list_parsers():
    assert parse_zpool_list("tank\tONLINE\nbackup\tDEGRADED\n\n") == [
        ("tank", "ONLINE"),
        ("backup", "DEGRADED"),
    ]
    assert parse_zfs_list("tank\t1000\t3000\nbackup\t5\t7\nbad\tx\t1\n") == {
        "tank": (1000, 3000),
        "backup": (5, 7),
    }


def test_vdev_types():
    assert [vdev_type(n) for n in ("mirror-0", "raidz2-11", "raidz3-0", "draid2:4d:11c:1s-0")] == [
        "mirror",
        "raidz2",
        "raidz3",
        "draid2",
    ]


def test_online_raidz2_excludes_spares():
    tank = parse_zpool_status(STATUS_ONLINE)["tank"]
    assert tank.level == "raidz2"
    assert tank.devices == ["sda", "sdb", "sdc", "sdd", "nvme0n1p1", "nvme0n1p2"]
    assert tank.failed == []
    assert (tank.sync_action, tank.sync_pct) == (None, None), "끝난 scrub 은 진행 중이 아니다"


def test_degraded_mirror_with_faulted_leaf_and_resilver():
    pools = parse_zpool_status(STATUS_DEGRADED)
    backup = pools["backup"]
    assert backup.level == "mirror"
    assert backup.devices == ["sde", "sdf", "sdh", "sdi", "sdj"], "replacing-1 은 leaf 가 아니다"
    assert backup.failed == ["sdf", "sdi"]
    assert (backup.sync_action, backup.sync_pct) == ("resilver", 19.53)


def test_scrub_in_progress_old_format_and_stripe():
    scratch = parse_zpool_status(STATUS_DEGRADED)["scratch"]
    assert (scratch.sync_action, scratch.sync_pct) == ("scrub", 15.04)
    assert scratch.level == "stripe" and scratch.devices == ["nvme1n1", "nvme2n1"]


def test_mixed_level_and_spare_in_use():
    odd = parse_zpool_status(STATUS_DEGRADED)["odd"]
    assert odd.level == "mixed"
    assert odd.devices == ["sdk", "sdl", "sdm", "sdn", "sdo", "sdp", "sdq"], (
        "쓰이는 예비는 데이터 vdev 안에서만 센다"
    )
    assert odd.failed == []


def _cmd(helpers, listing, sizes="tank\t4000\t6000\n", status=STATUS_ONLINE):
    return helpers.CannedRunner(
        {
            ("zpool", "list"): listing,
            ("zfs", "list"): helpers.ok(sizes),
            ("zpool", "status"): helpers.ok(status),
        }
    )


def test_worker_builds_arrays_with_usable_capacity(helpers):
    runner = _cmd(helpers, helpers.ok("tank\tONLINE\n"))
    worker = ZpoolWorker(period=10, runner=runner)
    worker.run_pass()
    (tank,) = worker.snapshot.arrays
    assert tank == {
        "name": "tank",
        "kind": "zfs",
        "level": "raidz2",
        "state": "ONLINE",
        "healthy": True,
        "size_bytes": 10000,
        "used_bytes": 4000,
        "devices": ["sda", "sdb", "sdc", "sdd", "nvme0n1p1", "nvme0n1p2"],
        "failed_devices": [],
        "sync_action": None,
        "sync_pct": None,
    }
    assert worker.snapshot.errors == ()
    assert runner.calls[0] == ("zpool", "list", "-Hp", "-o", "name,health")
    assert runner.calls[1] == ("zfs", "list", "-Hp", "-o", "name,used,avail", "-d", "0")


def test_degraded_pool_is_unhealthy(helpers):
    runner = _cmd(helpers, helpers.ok("backup\tDEGRADED\n"), "backup\t1\t2\n", STATUS_DEGRADED)
    worker = ZpoolWorker(period=10, runner=runner)
    worker.run_pass()
    (backup,) = worker.snapshot.arrays
    assert backup["state"] == "DEGRADED" and backup["healthy"] is False
    assert backup["failed_devices"] == ["sdf", "sdi"] and backup["sync_action"] == "resilver"


def test_no_zfs_means_no_arrays_and_no_error(helpers):
    for listing in (
        CommandResult(missing=True, error="명령이 없다: zpool"),
        helpers.ok("no pools available\n"),
        helpers.ok(
            "",
            returncode=1,
            stderr="The ZFS modules are not loaded.\nTry running '/sbin/modprobe zfs' as root to load them.\n",
        ),
    ):
        worker = ZpoolWorker(period=10, runner=_cmd(helpers, listing))
        worker.run_pass()
        assert worker.snapshot.arrays == () and worker.snapshot.errors == ()


def test_failures_keep_last_values(helpers):
    runner = _cmd(helpers, helpers.ok("tank\tONLINE\n"))
    worker = ZpoolWorker(period=10, runner=runner)
    worker.run_pass()
    first = worker.snapshot.arrays
    runner.responses[("zpool", "list")] = CommandResult(timed_out=True, error="시간 초과")
    worker.run_pass()
    assert worker.snapshot.arrays == first, "zpool list 가 실패하면 지난 값"
    assert [(e.scope, e.item, e.code, e.message) for e in worker.snapshot.errors] == [
        ("node", "zpool", "ERROR", "zpool list: 시간 초과")
    ]
    runner.responses[("zpool", "list")] = helpers.ok("tank\tONLINE\n")
    runner.responses[("zpool", "status")] = helpers.ok("", returncode=1, stderr="internal error\n")
    worker.run_pass()
    assert worker.snapshot.arrays[0]["devices"] == first[0]["devices"], (
        "zpool status 만 실패해도 지난 장치 목록"
    )
    assert [e.message for e in worker.snapshot.errors] == ["zpool status: internal error"]
