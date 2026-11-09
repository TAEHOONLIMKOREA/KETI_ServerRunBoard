"""SMART: smartctl 7.0 이상의 JSON 출력(-j). 워커 스레드에서 smart_interval 마다 디스크 하나씩 읽는다.

명령: smartctl -j -i -H -A -n standby <장치> (LC_ALL=C). -n standby 는 잠든(스핀다운) 디스크를 깨우지 않고 건너뛴다.
SATA·SAS 는 /dev/sdX, NVMe 는 컨트롤러 /dev/nvmeX 에 한 번 묻고 그 이름공간(nvmeXnY)들에 같은 값을 쓴다.
가상 디스크(vd·xvd)와 mmcblk 은 묻지 않는다 (오류도 없다).

종료 코드는 비트마스크다. 비트 3~7 (고장 판정, 기준 이하 속성, 오류 기록)이어도 JSON 은 온전하므로 종료 코드와
상관없이 JSON 을 읽는다. 잠든 디스크(비트 1 + STANDBY 문구)는 지난 값을 그대로 두고 오류도 없다.
smart_status 가 없으면 사유에 따라 NO_PERMISSION·NOT_SUPPORTED·ERROR 를 disk:<이름> 에 남긴다.
smartctl 이 없거나 7.0 보다 오래됐으면 node 에 NOT_SUPPORTED 하나만 남긴다. smart = false 면 smartctl 을 돌리지
않고 오류도 없다. SMART 온도가 없으면 sysfs hwmon(NVMe, drivetemp) 온도를 쓴다.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from runboard_common.schemas import ReportError
from runboard_storage_agent.collector.disks import DiskInfo, discover_disks, read_hwmon_temp
from runboard_storage_agent.commands import TIMEOUT_MESSAGE, Runner
from runboard_storage_agent.workers import Worker

SMART_TIMEOUT_S = 30.0
MIN_VERSION = (7, 0)
_VERSION = re.compile(r"smartctl (\d+)\.(\d+)")
_NO_SMART = ("vd", "xvd", "mmcblk")
_TEXT_FIELDS = {"model": ("model_name", "scsi_model_name"), "serial": ("serial_number",)}
_NOT_SUPPORTED_HINTS = ("unknown usb bridge", "megaraid", "unsupported")


def parse_smartctl_version(text: str) -> tuple[int, int] | None:
    m = _VERSION.search(text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def smart_targets(disks: Sequence[DiskInfo]) -> dict[str, list[str]]:
    """smartctl 에 넘길 장치 → 그 값을 받을 디스크 이름들."""
    targets: dict[str, list[str]] = {}
    for disk in disks:
        if disk.name.startswith(_NO_SMART):
            continue
        targets.setdefault(f"/dev/{disk.controller or disk.name}", []).append(disk.name)
    return targets


@dataclass(frozen=True)
class SmartOutcome:
    values: dict[str, Any] = field(default_factory=dict)  # DiskReport 필드 중 얻은 것만
    standby: bool = False
    code: str | None = None  # 오류 코드. None 이면 정상
    message: str | None = None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _values(data: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for key, sources in _TEXT_FIELDS.items():
        texts = [data[s].strip() for s in sources if isinstance(data.get(s), str)]
        if any(texts):
            values[key] = next(t for t in texts if t)
    temp = _dict(data.get("temperature")).get("current")
    if isinstance(temp, (int, float)) and not isinstance(temp, bool):
        values["temp_c"] = round(temp)
    counts: dict[str, Any] = {"power_on_hours": _dict(data.get("power_on_time")).get("hours")}
    for attr in _dict(data.get("ata_smart_attributes")).get("table") or []:
        attr = _dict(attr)
        key = {5: "reallocated_sectors", 197: "pending_sectors"}.get(attr.get("id"))
        if key:
            counts[key] = _dict(attr.get("raw")).get("value")
    nvme = _dict(data.get("nvme_smart_health_information_log"))
    if "media_errors" in nvme:
        counts["media_errors"] = nvme["media_errors"]
    values.update({k: _count(v) for k, v in counts.items() if _count(v) is not None})
    return values


def parse_smartctl(stdout: str, returncode: int | None = None) -> SmartOutcome:
    try:
        data = json.loads(stdout)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        first = next((line.strip() for line in stdout.splitlines() if line.strip()), "")
        return SmartOutcome(code="ERROR", message=(first or "smartctl 출력을 읽지 못했다")[:200])
    meta = _dict(data.get("smartctl"))
    messages = [
        m["string"]
        for m in meta.get("messages") or []
        if isinstance(m, dict) and isinstance(m.get("string"), str)
    ]
    status = meta.get("exit_status")
    if not isinstance(status, int):
        status = returncode or 0
    if status & 2 and any("STANDBY" in m.upper() or "SLEEP" in m.upper() for m in messages):
        return SmartOutcome(standby=True)
    values = _values(data)
    passed = _dict(data.get("smart_status")).get("passed")
    if isinstance(passed, bool):
        values["smart_health"] = "passed" if passed else "failed"
        return SmartOutcome(values=values)
    text = " ".join(messages).lower()
    if "permission denied" in text:
        code = "NO_PERMISSION"
    elif _dict(data.get("smart_support")).get("available") is False or any(
        hint in text for hint in _NOT_SUPPORTED_HINTS
    ):
        code = "NOT_SUPPORTED"
    else:
        code = "ERROR"
    message = messages[0] if messages else "SMART 상태가 없다"
    return SmartOutcome(values=values, code=code, message=message[:200])


@dataclass(frozen=True)
class SmartSnapshot:
    values: dict[str, dict[str, Any]] = field(default_factory=dict)  # 디스크 이름 → DiskReport 필드
    errors: tuple[ReportError, ...] = ()


class SmartWorker(Worker):
    name = "smart"

    def __init__(
        self,
        sys_root: str,
        *,
        enabled: bool,
        period: float,
        runner: Runner | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(period, runner=runner, clock=clock)
        self.sys_root = sys_root
        self.enabled = enabled
        self.snapshot = SmartSnapshot()
        self._values: dict[str, dict[str, Any]] = {}  # 마지막으로 얻은 SMART 값
        self._errors: dict[str, ReportError] = {}
        self._temps: dict[str, int] = {}  # hwmon 온도
        self._node_error: ReportError | None = None

    def run_pass(self) -> None:
        disks = discover_disks(self.sys_root)
        names = {d.name for d in disks}
        for cache in (self._values, self._errors, self._temps):
            for gone in set(cache) - names:
                del cache[gone]
        standby = self._smart_pass(disks) if self.enabled else set()
        for disk in disks:
            if disk.name in standby or "temp_c" in self._values.get(disk.name, {}):
                continue  # 잠든 디스크는 hwmon 도 읽지 않는다 (drivetemp 는 디스크에 명령을 보낸다)
            temp = read_hwmon_temp(self.sys_root, disk.name)
            if temp is None:
                self._temps.pop(disk.name, None)
            else:
                self._temps[disk.name] = temp
        self._publish()

    def _smart_pass(self, disks: Sequence[DiskInfo]) -> set[str]:
        version = self.run(["smartctl", "--version"], SMART_TIMEOUT_S)
        found = parse_smartctl_version(version.stdout)
        problem = None
        if version.missing:
            problem = "smartctl 이 없다"
        elif found is not None and found < MIN_VERSION:
            problem = f"smartctl {found[0]}.{found[1]} 은 JSON 출력이 없다. 7.0 이상이 필요하다"
        if problem:
            self._node_error = ReportError(
                scope="node", item="smart", code="NOT_SUPPORTED", message=problem
            )
            self._values.clear()
            self._errors.clear()
            return set()
        self._node_error = None
        standby: set[str] = set()
        for device, members in smart_targets(disks).items():
            result = self.run(
                ["smartctl", "-j", "-i", "-H", "-A", "-n", "standby", device], SMART_TIMEOUT_S
            )
            if result.timed_out or result.returncode is None:
                for name in members:  # 지난 값은 그대로 둔다
                    self._errors[name] = ReportError(
                        scope=f"disk:{name}",
                        item="smart",
                        code="ERROR",
                        message=(result.error or TIMEOUT_MESSAGE)[:200],
                    )
            else:
                outcome = parse_smartctl(result.stdout, result.returncode)
                for name in members:
                    if outcome.standby:
                        standby.add(name)
                        self._errors.pop(name, None)
                        continue
                    self._values[name] = dict(outcome.values)
                    if outcome.code:
                        self._errors[name] = ReportError(
                            scope=f"disk:{name}",
                            item="smart",
                            code=outcome.code,
                            message=outcome.message,
                        )
                    else:
                        self._errors.pop(name, None)
            self._publish()  # 디스크 하나 끝날 때마다 바꿔 끼운다
        return standby

    def _publish(self) -> None:
        values: dict[str, dict[str, Any]] = {}
        for name in {*self._values, *self._temps}:
            merged = dict(self._values.get(name, {}))
            if "temp_c" not in merged and name in self._temps:
                merged["temp_c"] = self._temps[name]
            values[name] = merged
        errors = ([self._node_error] if self._node_error else []) + list(self._errors.values())
        self.snapshot = SmartSnapshot(values=values, errors=tuple(errors))
