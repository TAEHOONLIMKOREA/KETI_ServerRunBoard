from runboard_common.storage import StorageReport
from runboard_storage_agent.collector.fake import (
    DAY,
    FakeCollector,
    fake_ip,
    node_offset_s,
    stable_boot_id,
)

T0 = 1_760_600_000.0


def _collect(now=T0, name="nas01", **kw):
    return FakeCollector(name, clock=lambda: now, **kw).collect()


def _pct(volume):
    return volume.used_bytes / (volume.used_bytes + volume.free_bytes) * 100


def test_report_is_valid_and_deterministic():
    report = _collect(node_id="nas01-id")
    StorageReport.model_validate(report.model_dump(mode="json"))
    assert report.model_dump() == _collect(node_id="nas01-id").model_dump(), (
        "같은 이름·시각이면 같은 보고"
    )
    assert (report.node.name, report.node.node_id) == ("nas01", "nas01-id")
    assert report.node.report_interval_s == 10.0
    assert _collect(interval=30.0).node.report_interval_s == 30.0
    assert report.errors == []


def test_layout_matches_the_fake_nas():
    report = _collect()
    local = [v for v in report.volumes if v.fstype != "zfs"]
    assert 3 <= len(local) <= 4
    assert [v for v in local if 85 <= _pct(v) < 95], "하나는 약 92% 로 경고"
    zfs = [v for v in report.volumes if v.fstype == "zfs"]
    assert [(v.mount, v.device) for v in zfs] == [
        ("/tank", "tank"),
        ("/tank/data", "tank/data"),
        ("/tank/backup", "tank/backup"),
    ], "ZFS 볼륨의 device 는 데이터셋 이름"
    md0, tank = report.arrays
    assert (md0.kind, md0.level, md0.state, md0.healthy) == ("md", "raid6", "clean", True)
    assert 4 <= len(md0.devices) <= 6 and md0.failed_devices == []
    assert (tank.kind, tank.name, tank.level, tank.state) == ("zfs", "tank", "raidz2", "ONLINE")
    assert tank.used_bytes == sum(v.used_bytes for v in zfs), "풀 사용량 = 데이터셋 합"
    assert tank.size_bytes == tank.used_bytes + zfs[0].free_bytes, "풀 크기 = 사용 + 남은 용량"
    assert all(v.device.split("/")[0] == tank.name for v in zfs)
    assert 6 <= len(report.disks) <= 8
    assert [d.name for d in report.disks if d.rotational is False] == ["nvme0n1"]
    assert {d.smart_health for d in report.disks} == {"passed"}
    assert all(d.temp_c is not None for d in report.disks)
    assert len(report.nets) == 2 and all(n.up for n in report.nets)
    assert 2 <= len(report.dirs) <= 3 and all(d.used_bytes for d in report.dirs)


def test_degraded_option():
    report = _collect(degraded=True)
    md0 = report.arrays[0]
    assert (md0.state, md0.healthy) == ("degraded", False)
    assert len(md0.failed_devices) == 1 and md0.failed_devices[0] in md0.devices
    failed = [d for d in report.disks if d.smart_health == "failed"]
    assert len(failed) == 1 and failed[0].reallocated_sectors > 0
    assert report.arrays[1].healthy is True, "ZFS 풀은 그대로"


def test_usage_grows_slowly_and_rates_vary_smoothly():
    now, later = _collect(T0), _collect(T0 + DAY)
    archive = next(v for v in now.volumes if v.mount == "/srv/archive")
    archive_later = next(v for v in later.volumes if v.mount == "/srv/archive")
    assert archive_later.used_bytes > archive.used_bytes, "사용량이 천천히 는다"
    assert abs(_pct(archive_later) - _pct(archive)) < 1.0, "하루에 1%p 도 안 는다"
    a, b = _collect(T0).disks[1], _collect(T0 + 10).disks[1]
    c = _collect(T0 + 150).disks[1]
    assert a.read_bps != c.read_bps, "속도가 오르내린다"
    assert abs(a.read_bps - b.read_bps) < 0.5 * max(a.read_bps, 1.0), "10초 사이에는 조금만 바뀐다"


def test_nodes_do_not_share_identifiers():
    a, b = _collect(name="nas01"), _collect(name="nas02")
    assert a.node.boot_id != b.node.boot_id == stable_boot_id("nas02")
    assert (a.node.ip, b.node.ip) == ("10.0.1.11", "10.0.1.12")
    assert fake_ip("no-digits") != fake_ip("other-name")
    assert {d.serial for d in a.disks}.isdisjoint({d.serial for d in b.disks})
    assert node_offset_s("nas01") == 0 and node_offset_s("nas02") > 0
    assert a.volumes[0].used_bytes != b.volumes[0].used_bytes, "노드마다 사용량이 어긋난다"
