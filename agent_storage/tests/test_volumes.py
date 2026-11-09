import threading
import time

from runboard_storage_agent.collector.volumes import (
    TimedStatvfs,
    parse_mountinfo,
    read_volumes,
    select_mounts,
    unescape,
)

# ProtectSystem=strict 유닛 안에서 본 mountinfo: 마운트별 옵션은 모두 ro 지만 super options 는 rw 다
MOUNTINFO = """\
24 29 0:22 / /sys rw,nosuid,nodev,noexec,relatime shared:7 - sysfs sysfs rw
28 29 0:25 / /run rw,nosuid,nodev,noexec,relatime shared:5 - tmpfs tmpfs rw,size=6541196k,mode=755
29 1 259:2 / / ro,relatime shared:1 - ext4 /dev/nvme0n1p2 rw,errors=remount-ro
44 29 7:2 / /snap/bare/5 ro,nodev,relatime shared:22 - squashfs /dev/loop2 ro,errors=continue
175 29 259:2 /usr/share/hunspell /var/snap/firefox/common/host-hunspell ro,noexec shared:1 - ext4 /dev/nvme0n1p2 rw,errors=remount-ro
181 29 259:1 / /boot/efi ro,relatime shared:60 - vfat /dev/nvme0n1p1 rw,fmask=0077
190 29 9:0 / /srv/archive ro,relatime shared:61 - xfs /dev/md0 rw,attr2,inode64
191 29 0:51 / /tank ro,noatime shared:62 - zfs tank rw,xattr,noacl
192 191 0:52 / /tank/data ro,noatime shared:63 - zfs tank/data rw,xattr,noacl
193 29 8:33 / /mnt/old\\040disk ro,relatime shared:64 - ext4 /dev/sdc1 ro,errors=continue
194 29 0:60 / /mnt/nas ro,relatime shared:65 - nfs4 10.0.3.9:/export rw,vers=4.2
195 29 0:61 / /mnt/smb ro,relatime shared:66 - cifs //nas/share rw
196 29 0:62 / /mnt/sshfs ro,relatime shared:67 - fuse.sshfs me@host:/ rw
197 29 0:63 / /mnt/auto ro,relatime shared:68 - autofs systemd-1 rw,fd=29
198 29 8:49 / /mnt/usb ro,relatime shared:69 - fuseblk /dev/sdd1 rw,user_id=0
199 29 9:0 /exports /srv/nfs/exports ro,relatime shared:61 - xfs /dev/md0 rw,attr2,inode64
200 29 259:2 /tmp/systemd-private-x/tmp /tmp rw,relatime shared:1 - ext4 /dev/nvme0n1p2 rw,errors=remount-ro
201 29 0:70 / /var/lib/docker/overlay2/abc/merged rw,relatime - overlay overlay rw
202 29 8:65 / /var/lib/docker rw,relatime shared:70 - ext4 /dev/sde1 rw
203 29 8:66 / /var/lib/kubelet/pods/x/volumes/y rw,relatime - ext4 /dev/sde2 rw
204 29 8:66 / /data/k8s rw,relatime - ext4 /dev/sde2 rw
205 29 8:80 / /scratch rw,relatime - btrfs /dev/sdf rw,space_cache
206 192 0:90 / /tank/data/.zfs/snapshot/daily-1 ro,relatime - zfs tank/data@daily-1 ro,xattr
"""


def _mounts(exclude=()):
    return [e.mount for e in select_mounts(parse_mountinfo(MOUNTINFO), exclude)]


def test_unescape_octal():
    assert unescape("/mnt/my\\040disk\\011tab\\134back") == "/mnt/my disk\ttab\\back"


def test_readonly_comes_from_super_options_only():
    entries = {e.mount: e for e in parse_mountinfo(MOUNTINFO)}
    assert entries["/"].readonly is False, "마운트별 ro 는 무시한다 (ProtectSystem=strict)"
    assert entries["/srv/archive"].readonly is False
    assert entries["/mnt/old disk"].readonly is True, "super options 가 ro 면 읽기 전용"
    assert entries["/mnt/old disk"].source == "/dev/sdc1"
    assert entries["/tank/data"].source == "tank/data", "ZFS 의 원본은 데이터셋 이름"


def test_local_filesystems_only_and_skipped_places():
    mounts = _mounts()
    assert mounts == [
        "/",
        "/srv/archive",
        "/tank",
        "/tank/data",
        "/mnt/old disk",
        "/mnt/usb",
        "/var/lib/docker",
        "/data/k8s",
        "/scratch",
    ]
    for gone in ("/mnt/nas", "/mnt/smb", "/mnt/sshfs", "/mnt/auto", "/boot/efi", "/snap/bare/5"):
        assert gone not in mounts
    assert "/tank/data/.zfs/snapshot/daily-1" not in mounts, "자동 마운트된 ZFS 스냅숏은 뺀다"


def test_dedupe_by_major_minor_first_wins():
    mounts = _mounts()
    assert "/srv/nfs/exports" not in mounts, "같은 장치(9:0)의 bind 마운트는 뺀다"
    assert "/tmp" not in mounts, "PrivateTmp 의 /tmp 는 / 와 같은 장치"
    assert "/var/snap/firefox/common/host-hunspell" not in mounts
    assert "/data/k8s" in mounts, "거른 마운트(kubelet 아래)는 장치를 차지하지 않는다"


def test_skip_prefixes_keep_the_directory_itself():
    text = (
        "1 0 8:1 / /boot/efi rw - ext4 /dev/sda1 rw\n"
        "2 0 8:2 / /run/media/usb rw - ext4 /dev/sda2 rw\n"
        "3 0 8:3 / /var/lib/containerd/x rw - xfs /dev/sda3 rw\n"
        "4 0 8:4 / /var/snap/lxd/common rw - ext4 /dev/sda4 rw\n"
        "5 0 8:5 / /boot rw - ext4 /dev/sda5 rw\n"
    )
    assert [e.mount for e in select_mounts(parse_mountinfo(text))] == ["/boot"]


def test_exclude_mounts_globs():
    assert "/scratch" not in _mounts(exclude=["/scratch"])
    left = _mounts(exclude=["/mnt/*", "/tank*"])
    assert not any(m.startswith(("/mnt/", "/tank")) for m in left)
    assert "/" in left


def test_read_volumes_statvfs_math(tree, helpers):
    tree.write("proc/self/mountinfo", MOUNTINFO)
    stats = {
        "/": helpers.FakeStat(blocks=1000, bfree=400, bavail=350, files=100, ffree=60),
        "/tank": helpers.FakeStat(blocks=500, bfree=100, bavail=100, files=0, ffree=0),
    }
    errors = []

    def statvfs(path):
        if path == "/mnt/usb":
            raise PermissionError(13, "Permission denied")
        if path == "/scratch":
            raise OSError(5, "Input/output error")
        return stats.get(path, helpers.FakeStat(blocks=10, bfree=5, bavail=5))

    # /mnt/usb(fuseblk)의 예외는 도우미 스레드에서 나 이쪽으로 넘어온다
    volumes = {
        v["mount"]: v for v in read_volumes(tree.proc, (), statvfs, errors, TimedStatvfs(statvfs))
    }
    root = volumes["/"]
    assert (root["total_bytes"], root["used_bytes"], root["free_bytes"]) == (
        1000 * 4096,
        600 * 4096,
        350 * 4096,
    ), "df 와 같다: used = blocks - bfree, free = bavail"
    assert (root["inodes_total"], root["inodes_used"]) == (100, 40)
    assert root["device"] == "/dev/nvme0n1p2" and root["fstype"] == "ext4"
    assert volumes["/tank"]["inodes_total"] is None, "f_files 가 0 이면 모른다"
    assert volumes["/tank"]["device"] == "tank"
    assert "/mnt/usb" not in volumes and "/scratch" not in volumes
    assert [(e.scope, e.item, e.code) for e in errors] == [
        ("volume:/mnt/usb", "statvfs", "NO_PERMISSION"),
        ("volume:/scratch", "statvfs", "ERROR"),
    ]


def test_stalled_fuse_statvfs_is_skipped_until_it_returns(tree, helpers):
    """fuseblk 의 statvfs 는 FUSE 데몬이 답할 때까지 끝나지 않는다. 기다리지 않고 응답 없음을 보낸다."""
    tree.write("proc/self/mountinfo", MOUNTINFO)
    release = threading.Event()
    calls = []

    def statvfs(path):
        calls.append((path, threading.current_thread()))
        if path == "/mnt/usb":
            release.wait(10)  # 디스크 I/O 에 멈춘 ntfs-3g
        return helpers.FakeStat(blocks=10, bfree=5, bavail=5)

    fuse = TimedStatvfs(statvfs, timeout=0.2)

    def read():
        errors = []
        started = time.monotonic()
        mounts = [v["mount"] for v in read_volumes(tree.proc, (), statvfs, errors, fuse)]
        assert time.monotonic() - started < 5.0, "멈춘 statvfs 를 기다리지 않는다"
        return mounts, [(e.scope, e.item, e.code, e.message) for e in errors]

    def usb_calls():
        return [thread for path, thread in calls if path == "/mnt/usb"]

    hung = [("volume:/mnt/usb", "statvfs", "ERROR", "응답 없음")]
    try:
        mounts, errors = read()
        assert "/mnt/usb" not in mounts and "/scratch" in mounts
        assert errors == hung
        assert usb_calls()[0] is not threading.current_thread(), "FUSE 는 도우미 스레드에서"
        others = {thread for path, thread in calls if path != "/mnt/usb"}
        assert others == {threading.current_thread()}, "커널 파일시스템은 바로 부른다"
        assert read()[1] == hung
        assert len(usb_calls()) == 1, "지난 호출이 끝나지 않았으면 새로 부르지 않는다"
    finally:
        release.set()
    assert helpers.wait_until(lambda: "/mnt/usb" in read()[0]), "끝나면 다시 잰다"


def test_missing_mountinfo_is_a_node_error(tree):
    errors = []
    assert read_volumes(tree.proc, (), lambda p: None, errors) == []
    assert [(e.scope, e.item, e.code) for e in errors] == [("node", "mountinfo", "ERROR")]
