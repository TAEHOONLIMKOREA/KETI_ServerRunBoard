"""소프트웨어 RAID(md): /sys/block/mdX/md.

/proc/mdstat 대신 sysfs 를 읽는다. 값이 파일 하나에 하나씩이라 파싱할 것이 없다.
- level = md/level. Intel IMSM·DDF 컨테이너(level container)는 배열이 아니라서 뺀다 (늘 inactive 로 보인다)
- devices = md/dev-* (sdb1 등), failed_devices = 그중 state 에 faulty 가 있는 것. 예비(spare)는 고장이 아니다
- degraded = md/degraded. raid0·linear 에는 이 파일이 없어 0 이다
- state = degraded > 0 이면 "degraded", 아니면 md/array_state (clean, active…)
- sync_action: resync·recover(→recovery)·check·repair·reshape, idle·frozen 은 None
- sync_pct = md/sync_completed "끝낸 섹터 / 전체". none·delayed(resync=PENDING/DELAYED)는 None
"""

from __future__ import annotations

import glob
import os
import re
from typing import Any

from runboard_storage_agent.files import read_int, read_text

BAD_STATES = frozenset({"inactive", "suspended", "clear", "broken"})
SYNC_ACTIONS = {
    "resync": "resync",
    "recover": "recovery",
    "check": "check",
    "repair": "repair",
    "reshape": "reshape",
}
_COMPLETED = re.compile(r"^(\d+)\s*/\s*(\d+)$")


def _natural(path: str) -> list[Any]:
    """md2 다음 md10."""
    name = os.path.basename(os.path.dirname(path))
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", name)]


def parse_sync_completed(text: str | None) -> float | None:
    m = _COMPLETED.match(text or "")
    if not m or int(m.group(2)) <= 0:
        return None
    return round(min(100.0, int(m.group(1)) / int(m.group(2)) * 100), 2)


def read_md_arrays(sys_root: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    block = os.path.join(sys_root, "block")
    for md_dir in sorted(glob.glob(os.path.join(glob.escape(block), "md*", "md")), key=_natural):
        name = os.path.basename(os.path.dirname(md_dir))
        level = read_text(os.path.join(md_dir, "level")) or None
        if level == "container":
            continue
        members = sorted(
            os.path.basename(p)[len("dev-") :]
            for p in glob.glob(os.path.join(glob.escape(md_dir), "dev-*"))
        )
        failed = [
            m
            for m in members
            if "faulty" in (read_text(os.path.join(md_dir, f"dev-{m}", "state")) or "")
        ]
        degraded = read_int(os.path.join(md_dir, "degraded")) or 0
        array_state = read_text(os.path.join(md_dir, "array_state")) or ""
        sectors = read_int(os.path.join(block, name, "size"))
        action = read_text(os.path.join(md_dir, "sync_action")) or ""
        out.append(
            {
                "name": name,
                "kind": "md",
                "level": level,
                "state": "degraded" if degraded > 0 else (array_state or "unknown"),
                "healthy": degraded == 0 and not failed and array_state not in BAD_STATES,
                "size_bytes": sectors * 512 if sectors is not None else None,
                "devices": members,
                "failed_devices": failed,
                "sync_action": SYNC_ACTIONS.get(action),
                "sync_pct": parse_sync_completed(read_text(os.path.join(md_dir, "sync_completed"))),
            }
        )
    return out
