import json

from runboard_storage_agent.collector.disks import discover_disks
from runboard_storage_agent.collector.smart import (
    SmartWorker,
    parse_smartctl,
    parse_smartctl_version,
    smart_targets,
)
from runboard_storage_agent.commands import CommandResult


def _meta(exit_status=0, messages=()):
    return {
        "version": [7, 2],
        "argv": ["smartctl", "-j", "-i", "-H", "-A", "-n", "standby"],
        "messages": [{"string": m, "severity": "error"} for m in messages],
        "exit_status": exit_status,
    }


ATA = {
    "json_format_version": [1, 0],
    "smartctl": _meta(),
    "device": {"name": "/dev/sda", "type": "sat", "protocol": "ATA"},
    "model_name": "WDC WUH721212ALE6L4",
    "serial_number": "8HJXY12Z",
    "rotation_rate": 7200,
    "smart_support": {"available": True, "enabled": True},
    "smart_status": {"passed": True},
    "ata_smart_attributes": {
        "revision": 16,
        "table": [
            {"id": 1, "name": "Raw_Read_Error_Rate", "raw": {"value": 0, "string": "0"}},
            {"id": 5, "name": "Reallocated_Sector_Ct", "raw": {"value": 3, "string": "3"}},
            {
                "id": 194,
                "name": "Temperature_Celsius",
                "raw": {"value": 158915641386, "string": "42 (Min/Max 20/51)"},
            },
            {"id": 197, "name": "Current_Pending_Sector", "raw": {"value": 1, "string": "1"}},
        ],
    },
    "power_on_time": {"hours": 21345},
    "temperature": {"current": 42},
}

NVME = {
    "json_format_version": [1, 0],
    "smartctl": _meta(),
    "device": {"name": "/dev/nvme0", "type": "nvme", "protocol": "NVMe"},
    "model_name": "Samsung SSD 980 PRO 2TB",
    "serial_number": "S6B0NX0R000001",
    "smart_status": {"passed": True, "nvme": {"value": 0}},
    "nvme_smart_health_information_log": {
        "critical_warning": 0,
        "temperature": 38,
        "power_on_hours": 1234,
        "media_errors": 0,
        "num_err_log_entries": 12,
    },
    "temperature": {"current": 38},
    "power_on_time": {"hours": 1234},
}


def _failing():
    data = json.loads(json.dumps(ATA))
    data["smartctl"]["exit_status"] = 8 | 16  # 비트 3·4: 고장 판정, 기준 이하 속성
    data["smart_status"] = {"passed": False}
    return data


def test_ata_fields():
    out = parse_smartctl(json.dumps(ATA))
    assert out.code is None and not out.standby
    assert out.values == {
        "model": "WDC WUH721212ALE6L4",
        "serial": "8HJXY12Z",
        "temp_c": 42,
        "power_on_hours": 21345,
        "reallocated_sectors": 3,
        "pending_sectors": 1,
        "smart_health": "passed",
    }


def test_nvme_fields():
    out = parse_smartctl(json.dumps(NVME))
    assert out.values["media_errors"] == 0 and out.values["temp_c"] == 38
    assert out.values["power_on_hours"] == 1234 and out.values["smart_health"] == "passed"
    assert "reallocated_sectors" not in out.values


def test_failing_disk_nonzero_exit_still_parses_full_json():
    out = parse_smartctl(json.dumps(_failing()), returncode=24)
    assert out.code is None, "고장 판정은 수집 오류가 아니다"
    assert out.values["smart_health"] == "failed" and out.values["reallocated_sectors"] == 3


def test_standby_keeps_nothing_and_reports_no_error():
    data = {"smartctl": _meta(2, ["Device is in STANDBY mode, exit(2)"]), "device": {}}
    out = parse_smartctl(json.dumps(data), returncode=2)
    assert out.standby and out.code is None


def test_no_smart_status_reasons():
    def code(messages, **extra):
        data = {"smartctl": _meta(2, messages), "device": {}, **extra}
        return parse_smartctl(json.dumps(data), returncode=2)

    denied = code(["Smartctl open device: /dev/sda failed: Permission denied"])
    assert (denied.code, denied.message) == (
        "NO_PERMISSION",
        "Smartctl open device: /dev/sda failed: Permission denied",
    )
    assert code(["/dev/sdb: Unknown USB bridge [0x152d:0x0578 (0x214)]"]).code == "NOT_SUPPORTED"
    assert code(["Smartctl open device: /dev/sda failed: DELL or MegaRaid controller"]).code == (
        "NOT_SUPPORTED"
    )
    lacks = code([], smart_support={"available": False})
    assert (lacks.code, lacks.message) == ("NOT_SUPPORTED", "SMART 상태가 없다")
    other = code(["Read Device Identity failed: scsi error aborted command" + "x" * 300])
    assert other.code == "ERROR" and len(other.message) == 200


def test_garbage_output_is_an_error():
    out = parse_smartctl("=======> UNRECOGNIZED OPTION: j\n", returncode=1)
    assert (out.code, out.message) == ("ERROR", "=======> UNRECOGNIZED OPTION: j")


def test_version_parse():
    assert parse_smartctl_version("smartctl 7.2 2020-12-30 r5155 [x86_64-linux] (local build)") == (
        7,
        2,
    )
    assert parse_smartctl_version("nothing") is None


def _disks(tree):
    tree.block_disk("sda", 100, model="WDC WUH721212AL")
    tree.block_disk("sdb", 100)
    tree.block_disk("vda", 100, rotational=0)
    tree.block_disk("mmcblk0", 100, rotational=0)
    tree.block_disk("nvme0n1", 100, rotational=0, device_target="sys/class/nvme/nvme0")
    tree.link("sys/block/nvme0n2/device", "sys/class/nvme/nvme0")
    tree.write("sys/block/nvme0n2/size", "100\n")


def test_targets_nvme_controller_once_and_no_virtual_disks(tree):
    _disks(tree)
    assert smart_targets(discover_disks(tree.sys)) == {
        "/dev/nvme0": ["nvme0n1", "nvme0n2"],
        "/dev/sda": ["sda"],
        "/dev/sdb": ["sdb"],
    }


def _worker(tree, runner, enabled=True):
    return SmartWorker(tree.sys, enabled=enabled, period=600, runner=runner)


J = ("smartctl", "-j", "-i", "-H", "-A", "-n", "standby")


def _runner(helpers, sda=None, sdb=None, nvme=None, version="smartctl 7.2 2020-12-30 r5155"):
    def smart(data):
        return helpers.ok(json.dumps(data))

    return helpers.CannedRunner(
        {
            ("smartctl", "--version"): helpers.ok(version),
            (*J, "/dev/sda"): sda or smart(ATA),
            (*J, "/dev/sdb"): sdb or smart(ATA),
            (*J, "/dev/nvme0"): nvme or smart(NVME),
        }
    )


def test_worker_pass_fills_values_per_disk(tree, helpers):
    _disks(tree)
    runner = _runner(helpers, sdb=helpers.ok(json.dumps(_failing()), returncode=24))
    worker = _worker(tree, runner)
    worker.run_pass()
    snap = worker.snapshot
    assert snap.errors == ()
    assert snap.values["sda"]["smart_health"] == "passed"
    assert snap.values["sdb"]["smart_health"] == "failed"
    assert snap.values["nvme0n1"] == snap.values["nvme0n2"], "이름공간은 컨트롤러 값을 같이 쓴다"
    devices = [c[-1] for c in runner.calls if c[1] == "-j"]
    assert devices == ["/dev/nvme0", "/dev/sda", "/dev/sdb"], (
        "nvme 컨트롤러는 한 번, vd·mmcblk 은 묻지 않는다"
    )
    assert all(c[0] == "smartctl" for c in runner.calls)


def test_standby_keeps_cached_values_without_error(tree, helpers):
    _disks(tree)
    runner = _runner(helpers)
    worker = _worker(tree, runner)
    worker.run_pass()
    standby = {"smartctl": _meta(2, ["Device is in STANDBY mode, exit(2)"]), "device": {}}
    runner.responses[(*J, "/dev/sda")] = helpers.ok(json.dumps(standby), returncode=2)
    worker.run_pass()
    assert worker.snapshot.values["sda"]["smart_health"] == "passed", "잠든 디스크는 지난 값"
    assert worker.snapshot.errors == ()


def test_permission_denied_and_timeout_errors(tree, helpers):
    _disks(tree)
    denied = {"smartctl": _meta(2, ["Smartctl open device: /dev/sda failed: Permission denied"])}
    runner = _runner(helpers)
    worker = _worker(tree, runner)
    worker.run_pass()
    runner.responses[(*J, "/dev/sda")] = helpers.ok(json.dumps(denied), returncode=2)
    runner.responses[(*J, "/dev/sdb")] = CommandResult(timed_out=True, error="시간 초과")
    worker.run_pass()
    errors = {(e.scope, e.item, e.code, e.message) for e in worker.snapshot.errors}
    assert errors == {
        (
            "disk:sda",
            "smart",
            "NO_PERMISSION",
            "Smartctl open device: /dev/sda failed: Permission denied",
        ),
        ("disk:sdb", "smart", "ERROR", "시간 초과"),
    }
    assert worker.snapshot.values["sdb"]["smart_health"] == "passed", "시간 초과는 지난 값을 둔다"
    assert "smart_health" not in worker.snapshot.values["sda"]


def test_smartctl_missing_or_too_old_is_one_node_error(tree, helpers):
    _disks(tree)
    worker = _worker(tree, helpers.CannedRunner())
    worker.run_pass()
    assert [(e.scope, e.item, e.code, e.message) for e in worker.snapshot.errors] == [
        ("node", "smart", "NOT_SUPPORTED", "smartctl 이 없다")
    ]
    old = _runner(helpers, version="smartctl 6.6 2016-05-31 r4324 [x86_64-linux]")
    worker = _worker(tree, old)
    worker.run_pass()
    assert [(e.scope, e.code) for e in worker.snapshot.errors] == [("node", "NOT_SUPPORTED")]
    assert all(c[1] == "--version" for c in old.calls), "7.0 보다 오래되면 디스크는 묻지 않는다"


def test_smart_disabled_runs_nothing_and_uses_hwmon(tree, helpers):
    _disks(tree)
    tree.write("sys/class/nvme/nvme0/hwmon2/temp1_input", "44000\n")
    runner = helpers.CannedRunner()
    worker = _worker(tree, runner, enabled=False)
    worker.run_pass()
    assert runner.calls == [] and worker.snapshot.errors == ()
    assert worker.snapshot.values == {"nvme0n1": {"temp_c": 44}, "nvme0n2": {"temp_c": 44}}


def test_hwmon_only_when_smart_has_no_temperature(tree, helpers):
    _disks(tree)
    tree.write("sys/class/nvme/nvme0/hwmon2/temp1_input", "44000\n")
    no_temp = {k: v for k, v in ATA.items() if k != "temperature"}
    tree.write("sys/block/sdb/device/hwmon/hwmon5/temp1_input", "33000\n")
    worker = _worker(tree, _runner(helpers, sdb=helpers.ok(json.dumps(no_temp))))
    worker.run_pass()
    values = worker.snapshot.values
    assert values["nvme0n1"]["temp_c"] == 38, "SMART 온도가 있으면 그것"
    assert values["sdb"]["temp_c"] == 33, "SMART 에 온도가 없으면 hwmon"
