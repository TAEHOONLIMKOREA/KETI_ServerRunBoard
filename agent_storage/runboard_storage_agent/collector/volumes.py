"""볼륨: /proc/self/mountinfo 와 statvfs.

psutil.disk_partitions 를 쓰지 않는다. 그것은 마운트별 옵션(ro)을 보는데, systemd 유닛의 ProtectSystem=strict 아래에서는
모든 마운트가 마운트별 ro 로 보인다. 읽기 전용은 파일시스템 자체의 옵션(super options)으로만 판정한다.

mountinfo 한 줄: ID 부모ID major:minor 루트 마운트위치 마운트옵션 [선택 필드…] - 종류 원본 super옵션
같은 장치(major:minor)는 처음 것만 보낸다. bind 마운트와 PrivateTmp 의 /tmp 가 이렇게 빠진다.
네트워크 파일시스템(nfs·cifs·fuse.* 등)은 보내지 않는다. 다른 노드의 용량이고, 응답 없는 마운트의 statvfs 는
끝나지 않는다. fuseblk(ntfs-3g 등)는 statfs 를 사용자 공간 데몬이 답하므로 도우미 스레드에서 부르고
STATVFS_TIMEOUT_S 초만 기다린다 (TimedStatvfs).
"""

from __future__ import annotations

import fnmatch
import os
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from runboard_common.schemas import ReportError
from runboard_storage_agent.workers import HUNG_MESSAGE

LOCAL_FSTYPES = frozenset(
    {
        "ext2",
        "ext3",
        "ext4",
        "xfs",
        "btrfs",
        "zfs",
        "f2fs",
        "jfs",
        "reiserfs",
        "bcachefs",
        "fuseblk",
        "exfat",
    }
)
FUSE_FSTYPES = frozenset({"fuseblk"})  # 커널이 statfs 를 데몬에 넘기고 답을 기한 없이 기다린다
STATVFS_TIMEOUT_S = 5.0
SKIP_MOUNTS = ("/boot/efi",)  # 그 자신과 그 아래
SKIP_PREFIXES = (  # 그 아래만. 컨테이너·스냅 패키지와 /run 의 마운트다
    "/snap/",
    "/var/snap/",
    "/run/",
    "/var/lib/docker/",
    "/var/lib/containerd/",
    "/var/lib/kubelet/",
)

_OCTAL = re.compile(r"\\([0-7]{3})")


def unescape(field: str) -> str:
    """mountinfo 의 8진 이스케이프(공백 \\040, 탭 \\011, 줄바꿈 \\012, 역슬래시 \\134)를 푼다."""
    return _OCTAL.sub(lambda m: chr(int(m.group(1), 8)), field)


def printable(path: str) -> str:
    """UTF-8 이 아닌 바이트(surrogateescape)를 보고에 실을 수 있게 바꾼다."""
    return path.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


@dataclass(frozen=True)
class MountEntry:
    dev: str  # major:minor
    mount: str
    fstype: str
    source: str
    readonly: bool  # super options 가 ro 로 시작한다


def parse_mountinfo(text: str) -> list[MountEntry]:
    out: list[MountEntry] = []
    for line in text.splitlines():
        left, sep, right = line.partition(" - ")
        fields, tail = left.split(), right.split()
        if not sep or len(fields) < 5 or len(tail) < 2:
            continue
        super_options = tail[2] if len(tail) > 2 else ""
        out.append(
            MountEntry(
                dev=fields[2],
                mount=unescape(fields[4]),
                fstype=tail[0],
                source=unescape(tail[1]),
                readonly=super_options.split(",")[0] == "ro",
            )
        )
    return out


def skipped(mount: str, exclude: Sequence[str] = ()) -> bool:
    if any(mount == m or mount.startswith(m + "/") for m in SKIP_MOUNTS):
        return True
    if mount.startswith(SKIP_PREFIXES):
        return True
    return any(fnmatch.fnmatchcase(mount, pattern) for pattern in exclude)


def select_mounts(entries: Sequence[MountEntry], exclude: Sequence[str] = ()) -> list[MountEntry]:
    """보고할 로컬 파일시스템만 남긴다. 거른 뒤 같은 장치(major:minor)는 처음 것만."""
    seen: set[str] = set()
    out: list[MountEntry] = []
    for entry in entries:
        if entry.fstype not in LOCAL_FSTYPES or skipped(entry.mount, exclude):
            continue
        if entry.fstype == "zfs" and "@" in entry.source:
            continue  # .zfs/snapshot 을 열면 잠깐 자동 마운트되는 스냅숏 (읽기 전용)
        if entry.dev in seen:
            continue
        seen.add(entry.dev)
        out.append(entry)
    return out


def volume_from_statvfs(entry: MountEntry, st: Any) -> dict[str, Any]:
    """df 와 같은 계산. free 는 일반 계정이 쓸 수 있는 남은 용량(f_bavail)이다."""
    has_inodes = st.f_files > 0
    return {
        "mount": printable(entry.mount),
        "device": printable(entry.source),
        "fstype": entry.fstype,
        "total_bytes": st.f_blocks * st.f_frsize,
        "used_bytes": max(0, st.f_blocks - st.f_bfree) * st.f_frsize,
        "free_bytes": st.f_bavail * st.f_frsize,
        "inodes_total": st.f_files if has_inodes else None,
        "inodes_used": max(0, st.f_files - st.f_ffree) if has_inodes else None,
        "readonly": entry.readonly,
    }


class TimedStatvfs:
    """statvfs 를 도우미 스레드에서 부르고 timeout 초까지만 기다린다. FUSE 마운트에 쓴다.

    데몬이 멈추면 부른 스레드도 함께 멈추므로 보고 루프에서 직접 부르지 않는다. 시간 안에 끝나지 않은 마운트는
    그 호출이 끝날 때까지 새 스레드를 띄우지 않고 바로 TimeoutError(응답 없음)를 낸다 (멈춘 스레드가 쌓이지 않게).
    """

    def __init__(self, statvfs: Callable[[str], Any], timeout: float = STATVFS_TIMEOUT_S) -> None:
        self._statvfs = statvfs
        self.timeout = timeout
        self._lock = threading.Lock()
        self._busy: set[str] = set()  # 호출이 시간을 넘겨 아직 돌고 있는 마운트

    def __call__(self, path: str) -> Any:
        with self._lock:
            if path in self._busy:
                raise TimeoutError(HUNG_MESSAGE)
        done = threading.Event()
        out: dict[str, Any] = {}

        def call() -> None:
            try:
                out["result"] = self._statvfs(path)
            except Exception as exc:
                out["error"] = exc
            finally:
                with self._lock:
                    done.set()
                    self._busy.discard(path)

        # concurrent.futures 의 스레드는 프로세스가 끝날 때 기다리므로 데몬 스레드를 직접 띄운다
        threading.Thread(target=call, name="runboard-statvfs", daemon=True).start()
        if not done.wait(self.timeout):
            with self._lock:
                if not done.is_set():
                    self._busy.add(path)
                    raise TimeoutError(HUNG_MESSAGE)
        if "error" in out:
            raise out["error"]
        return out["result"]


def read_volumes(
    proc_root: str,
    exclude: Sequence[str],
    statvfs: Callable[[str], Any],
    errors: list[ReportError],
    fuse_statvfs: Callable[[str], Any] | None = None,
) -> list[dict[str, Any]]:
    """fuse_statvfs(TimedStatvfs)는 FUSE_FSTYPES 마운트에 쓴다. 없으면 모두 statvfs 로 읽는다."""
    try:
        path = os.path.join(proc_root, "self", "mountinfo")
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            text = f.read()
    except OSError as exc:
        errors.append(
            ReportError(scope="node", item="mountinfo", code="ERROR", message=str(exc)[:200])
        )
        return []
    volumes = []
    for entry in select_mounts(parse_mountinfo(text), exclude):
        call = statvfs
        if fuse_statvfs is not None and entry.fstype in FUSE_FSTYPES:
            call = fuse_statvfs
        try:
            st = call(entry.mount)
        except OSError as exc:  # TimeoutError(응답 없음)도 OSError 다
            errors.append(
                ReportError(
                    scope=f"volume:{printable(entry.mount)}",
                    item="statvfs",
                    code="NO_PERMISSION" if isinstance(exc, PermissionError) else "ERROR",
                    message=(exc.strerror or str(exc))[:200],
                )
            )
            continue
        volumes.append(volume_from_statvfs(entry, st))
    return volumes
