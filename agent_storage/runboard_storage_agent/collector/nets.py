"""네트워크: /sys/class/net/<이름>.

물리 인터페이스(device 링크가 있는 것)만 보낸다. bond·team 의 구성원(slave)은 물리라 들어가고, 묶음(master)·브리지·
VLAN·lo·veth·docker 는 device 가 없어 빠진다. 묶음의 트래픽은 구성원의 합이라 둘 다 넣으면 두 번 센다.
speed 가 0 이하이거나 읽히지 않으면(링크가 내려가 있으면 EINVAL) None 이다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from runboard_storage_agent.collector.disks import per_second
from runboard_storage_agent.files import read_int, read_text


@dataclass(frozen=True)
class NetCounters:
    rx_bytes: int | None
    tx_bytes: int | None


def _up(iface: str) -> bool | None:
    state = read_text(os.path.join(iface, "operstate"))
    if state == "up":
        return True
    if state in (None, "", "unknown"):  # 일부 드라이버는 unknown 이다. 그때는 carrier 를 본다
        carrier = read_text(os.path.join(iface, "carrier"))
        return None if carrier not in ("0", "1") else carrier == "1"
    return False


def read_nets(sys_root: str) -> list[tuple[dict[str, Any], NetCounters]]:
    """(NetReport 필드, 누적 바이트) 목록. 속도는 부르는 쪽이 직전 값과의 차이로 구한다."""
    base = os.path.join(sys_root, "class", "net")
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return []
    out = []
    for name in names:
        iface = os.path.join(base, name)
        if not os.path.lexists(os.path.join(iface, "device")):
            continue
        speed = read_int(os.path.join(iface, "speed"))
        stats = os.path.join(iface, "statistics")
        out.append(
            (
                {
                    "name": name,
                    "speed_mbps": speed if speed and speed > 0 else None,
                    "up": _up(iface),
                },
                NetCounters(
                    read_int(os.path.join(stats, "rx_bytes")),
                    read_int(os.path.join(stats, "tx_bytes")),
                ),
            )
        )
    return out


def net_rates(prev: NetCounters | None, cur: NetCounters, dt: float) -> dict[str, float | None]:
    def rate(a: int | None, b: int | None) -> float | None:
        return None if a is None or b is None else per_second(a, b, dt)

    if prev is None:
        return {"rx_bps": None, "tx_bps": None}
    return {
        "rx_bps": rate(prev.rx_bytes, cur.rx_bytes),
        "tx_bps": rate(prev.tx_bytes, cur.tx_bytes),
    }
