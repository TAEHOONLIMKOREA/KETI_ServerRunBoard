import pytest

from runboard_storage_agent.collector.disks import (
    DiskCounters,
    discover_disks,
    disk_rates,
    parse_diskstats,
    read_hwmon_temp,
)


def test_discovery_names_size_and_attributes(tree):
    tree.block_disk("sda", 23437770752, model="WDC WUH721212AL")
    tree.block_disk("sdb", 0)  # 빈 카드 리더
    tree.block_disk("sdz", 100)
    tree.block_disk("sdaa", 100)
    tree.block_disk("vda", 2048, rotational=0)
    tree.block_disk("mmcblk0", 4096, rotational=0)
    tree.block_disk("nvme0n1", 3907029168, rotational=0, device_target="sys/class/nvme/nvme0")
    tree.write("sys/class/nvme/nvme0/model", "Samsung SSD 980 PRO 2TB\n")
    tree.write("sys/class/nvme/nvme0/serial", "S6B0NX0R000001\n")
    for name in ("sda1", "md0", "dm-0", "loop0", "sr0", "nvme0c0n1", "mmcblk0boot0", "zram0"):
        tree.block_disk(name, 100)

    disks = discover_disks(tree.sys)
    assert [d.name for d in disks] == ["mmcblk0", "nvme0n1", "sda", "sdz", "sdaa", "vda"]
    sda = disks[2]
    assert sda.size_bytes == 23437770752 * 512, "sysfs 크기는 512 바이트 단위"
    assert sda.rotational is True and sda.model == "WDC WUH721212AL"
    assert sda.serial is None and sda.controller is None, "SATA 는 sysfs 에 시리얼이 없다"
    nvme = disks[1]
    assert (nvme.model, nvme.serial, nvme.rotational) == (
        "Samsung SSD 980 PRO 2TB",
        "S6B0NX0R000001",
        False,
    )
    assert nvme.controller == "nvme0"


def test_nvme_controller_falls_back_to_name(tree):
    # 멀티패스면 device 가 서브시스템을 가리킨다
    tree.block_disk(
        "nvme1n2", 100, rotational=0, device_target="sys/class/nvme-subsystem/nvme-subsys1"
    )
    assert discover_disks(tree.sys)[0].controller == "nvme1"


def test_missing_block_dir_means_no_disks(tree):
    assert discover_disks(tree.sys) == []


def test_hwmon_temperature_nvme_and_drivetemp(tree):
    tree.block_disk("nvme0n1", 100, device_target="sys/class/nvme/nvme0")
    tree.write("sys/class/nvme/nvme0/hwmon1/temp1_input", "38850\n")
    tree.block_disk("sda", 100)
    tree.write("sys/block/sda/device/hwmon/hwmon3/temp1_input", "41000\n")
    tree.block_disk("sdb", 100)
    assert read_hwmon_temp(tree.sys, "nvme0n1") == 39
    assert read_hwmon_temp(tree.sys, "sda") == 41
    assert read_hwmon_temp(tree.sys, "sdb") is None


DISKSTATS_1 = """\
 259       0 nvme0n1 1000 10 80000 500 2000 20 160000 900 0 1000 1400 0 0 0 0 0 0
 259       1 nvme0n1p1 10 0 80 1 2 0 2 1 0 2 2 0 0 0 0
   8       0 sda 500 0 4000 100 100 0 800 50 0 400 150
   8      16 sdb 900 0 9000 100 100 0 800 50 0 400 150
"""
DISKSTATS_2 = """\
 259       0 nvme0n1 1100 10 100480 520 2200 20 200960 950 0 1500 1500 0 0 0 0 0 0
   8       0 sda 600 0 4800 120 150 0 1200 60 0 12400 300
   8      16 sdb 10 0 80 1 1 0 8 1 0 4 2
"""


def test_diskstats_fields():
    stats = parse_diskstats(DISKSTATS_1)
    assert stats["nvme0n1"] == DiskCounters(
        reads=1000, read_sectors=80000, writes=2000, write_sectors=160000, io_ticks_ms=1000
    )
    assert "sda" in stats and "nvme0n1p1" in stats


def test_rates_from_deltas():
    a, b = parse_diskstats(DISKSTATS_1), parse_diskstats(DISKSTATS_2)
    rates = disk_rates(a["nvme0n1"], b["nvme0n1"], 10.0)
    assert rates["read_bps"] == pytest.approx(20480 * 512 / 10), "섹터 × 512 / 초"
    assert rates["write_bps"] == pytest.approx(40960 * 512 / 10)
    assert rates["read_iops"] == pytest.approx(10.0)
    assert rates["write_iops"] == pytest.approx(20.0)
    assert rates["busy_pct"] == pytest.approx(5.0), "io_ticks 500ms / 10s"


def test_busy_is_clamped_and_negative_delta_is_none():
    a, b = parse_diskstats(DISKSTATS_1), parse_diskstats(DISKSTATS_2)
    assert disk_rates(a["sda"], b["sda"], 10.0)["busy_pct"] == 100.0, (
        "12000ms / 10s 는 100 으로 자른다"
    )
    reset = disk_rates(a["sdb"], b["sdb"], 10.0)
    assert reset == dict.fromkeys(reset), "카운터가 줄면(재연결) 모든 속도가 None"
    assert disk_rates(None, b["sda"], 10.0)["read_bps"] is None, "첫 수집은 비교할 값이 없다"
    assert disk_rates(a["sda"], b["sda"], 0.0)["read_bps"] is None
