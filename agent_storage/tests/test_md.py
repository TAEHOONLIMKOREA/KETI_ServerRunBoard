from runboard_storage_agent.collector.md import parse_sync_completed, read_md_arrays


def _md(tree, name, *, level, state="clean", members=None, sectors=1000, **files):
    base = f"sys/block/{name}"
    tree.write(f"{base}/size", f"{sectors}\n")
    tree.write(f"{base}/md/level", f"{level}\n")
    tree.write(f"{base}/md/array_state", f"{state}\n")
    for member, member_state in (members or {}).items():
        tree.write(f"{base}/md/dev-{member}/state", f"{member_state}\n")
    for key, value in files.items():
        tree.write(f"{base}/md/{key}", f"{value}\n")


def _arrays(tree):
    return {a["name"]: a for a in read_md_arrays(tree.sys)}


def test_clean_mirror(tree):
    _md(
        tree,
        "md0",
        level="raid1",
        members={"sda1": "in_sync", "sdb1": "in_sync"},
        degraded=0,
        sync_action="idle",
        sync_completed="none",
    )
    md0 = _arrays(tree)["md0"]
    assert md0 == {
        "name": "md0",
        "kind": "md",
        "level": "raid1",
        "state": "clean",
        "healthy": True,
        "size_bytes": 1000 * 512,
        "devices": ["sda1", "sdb1"],
        "failed_devices": [],
        "sync_action": None,
        "sync_pct": None,
    }


def test_degraded_with_faulty_member_and_spare(tree):
    _md(
        tree,
        "md1",
        level="raid5",
        state="clean",
        members={"sdc1": "in_sync", "sdd1": "faulty", "sde1": "in_sync", "sdf1": "spare"},
        degraded=1,
        sync_action="idle",
    )
    md1 = _arrays(tree)["md1"]
    assert md1["state"] == "degraded" and md1["healthy"] is False
    assert md1["failed_devices"] == ["sdd1"], "예비(spare)는 고장이 아니다"
    assert md1["devices"] == ["sdc1", "sdd1", "sde1", "sdf1"]


def test_faulty_member_alone_makes_it_unhealthy(tree):
    _md(tree, "md2", level="raid1", members={"sda2": "faulty,write_error"}, degraded=0)
    md2 = _arrays(tree)["md2"]
    assert md2["state"] == "clean" and md2["healthy"] is False


def test_recovery_progress(tree):
    _md(
        tree,
        "md3",
        level="raid6",
        state="active",
        members={"sda3": "in_sync", "sdb3": "spare"},
        degraded=1,
        sync_action="recover",
        sync_completed="1000 / 4000",
    )
    md3 = _arrays(tree)["md3"]
    assert (md3["sync_action"], md3["sync_pct"]) == ("recovery", 25.0)
    assert md3["state"] == "degraded"


def test_resync_delayed_has_no_percentage(tree):
    _md(tree, "md4", level="raid1", state="active", sync_action="resync", sync_completed="delayed")
    md4 = _arrays(tree)["md4"]
    assert (md4["sync_action"], md4["sync_pct"]) == ("resync", None)
    assert md4["healthy"] is True


def test_sync_completed_parse():
    assert parse_sync_completed("1 / 3") == 33.33
    assert parse_sync_completed("5 / 0") is None
    assert parse_sync_completed("none") is None


def test_container_is_skipped_and_raid0_has_no_degraded_file(tree):
    _md(tree, "md127", level="container", state="inactive", members={"sda": "", "sdb": ""})
    _md(tree, "md10", level="raid0", members={"sdc1": "in_sync", "sdd1": "in_sync"})
    _md(tree, "md9", level="raid1", state="inactive", members={"sde1": "in_sync"})
    arrays = read_md_arrays(tree.sys)
    assert [a["name"] for a in arrays] == ["md9", "md10"], "컨테이너는 빼고 숫자 순서"
    md10 = arrays[1]
    assert (md10["state"], md10["healthy"], md10["sync_action"]) == ("clean", True, None)
    assert arrays[0]["healthy"] is False, "inactive 는 이상"


def test_sync_action_vocabulary(tree):
    for i, action in enumerate(("check", "repair", "reshape", "frozen", "idle")):
        _md(tree, f"md{20 + i}", level="raid5", sync_action=action)
    actions = [a["sync_action"] for a in read_md_arrays(tree.sys)]
    assert actions == ["check", "repair", "reshape", None, None]
