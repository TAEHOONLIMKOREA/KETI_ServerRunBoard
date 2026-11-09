import pytest
from pydantic import ValidationError

from runboard_common.schemas import ReportError
from runboard_common.storage import MAX_ARRAY_DEVICES, MAX_ITEMS
from runboard_storage_agent.limits import build_report

NODE = {"name": "nas01", "boot_id": "b", "agent_version": "0.1.0", "measured_ts": 1.0}


def _volume(mount, **kw):
    return {
        "mount": mount,
        "device": "/dev/sda1",
        "fstype": "ext4",
        "total_bytes": 10,
        "used_bytes": 4,
        "free_bytes": 6,
        **kw,
    }


def _limits(report):
    return [e.message for e in report.errors if (e.scope, e.item) == ("node", "limit")]


def test_lists_are_truncated_with_a_limit_error():
    cap = MAX_ITEMS["volumes"]
    report = build_report(NODE, volumes=[_volume(f"/v{i}") for i in range(cap + 5)])
    assert len(report.volumes) == cap
    assert _limits(report) == [f"volumes {cap + 5}개 중 {cap}개만 보낸다"]
    assert all(e.code == "NOT_SUPPORTED" for e in report.errors), "한도는 노드 상태를 올리지 않는다"


def test_one_bad_item_is_dropped_not_the_report():
    disks = [
        {"name": "sda", "temp_c": 40},
        {"name": "sdb", "busy_pct": 150.0},
        {"name": "sdc", "model": "M" * 300, "serial": "S" * 300},
    ]
    report = build_report(NODE, disks=disks, nets=[{"name": "eno1", "speed_mbps": -5}])
    assert [d.name for d in report.disks] == ["sda", "sdc"]
    assert len(report.disks[1].model) == 128 and len(report.disks[1].serial) == 128
    errors = [(e.scope, e.item, e.code) for e in report.errors]
    assert errors == [("disk:sdb", "validation", "ERROR"), ("net:eno1", "validation", "ERROR")]
    assert report.errors[0].message.startswith("보고 형식에 맞지 않아 뺐다: busy_pct")
    assert report.nets == []


def test_long_paths_are_skipped_and_strings_clipped():
    long_mount = "/" + "m" * 300
    report = build_report(
        NODE,
        volumes=[_volume(long_mount), _volume("/ok", fstype="x" * 40)],
        dirs=[{"path": "/d" * 200}, {"path": "/data", "error": "e" * 500}],
        arrays=[
            {
                "name": "md0",
                "kind": "md",
                "state": "s" * 50,
                "level": "l" * 50,
                "healthy": True,
                "sync_action": "a" * 50,
                "devices": [f"d{i}" for i in range(MAX_ARRAY_DEVICES + 3)],
                "failed_devices": ["x" * 100],
            }
        ],
    )
    assert [v.mount for v in report.volumes] == ["/ok"] and report.volumes[0].fstype == "x" * 32
    assert [d.path for d in report.dirs] == ["/data"] and len(report.dirs[0].error) == 200
    (md0,) = report.arrays
    assert (len(md0.state), len(md0.level), len(md0.sync_action)) == (32, 32, 32)
    assert len(md0.devices) == MAX_ARRAY_DEVICES and md0.failed_devices == ["x" * 64]
    messages = _limits(report)
    assert len(messages) == 3
    assert messages[0].startswith("mount 가 256자를 넘어 뺐다: /mmm")
    assert (
        messages[1]
        == f"array:md0 의 devices {MAX_ARRAY_DEVICES + 3}개 중 {MAX_ARRAY_DEVICES}개만 보낸다"
    )
    assert messages[2].startswith("path 가 256자를 넘어 뺐다")


def test_errors_are_capped_and_clipped():
    errors = [
        ReportError(scope="node", item="x", code="ERROR", message="m" * 300) for _ in range(300)
    ]
    report = build_report(NODE, errors=errors)
    cap = MAX_ITEMS["errors"]
    assert len(report.errors) == cap
    assert report.errors[-1].message == f"errors 300개 중 {cap - 1}개만 보낸다"
    assert all(len(e.message) <= 200 for e in report.errors)


def test_node_strings_are_clipped_but_a_bad_node_fails():
    report = build_report({**NODE, "os": "o" * 300, "kernel": "k" * 300})
    assert len(report.node.os) == 128 and len(report.node.kernel) == 128
    with pytest.raises(ValidationError):
        build_report({**NODE, "name": "bad name!"})
