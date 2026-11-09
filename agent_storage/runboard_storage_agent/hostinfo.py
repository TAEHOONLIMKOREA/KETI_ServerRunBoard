"""노드 정보: 부팅 ID, IP, OS, 커널, 가동 시간, 부하. 모두 /proc·/etc 의 작은 파일이다.

local_ip 와 read_boot_id 는 GPU 에이전트(runboard_agent.collector.nvml)와 같은 방식이다. 스토리지 서버에는
runboard_agent 가 설치되지 않으므로 가져다 쓰지 않고 옮겨 왔다.
"""

from __future__ import annotations

import os
import platform
import socket
import uuid

import psutil

from runboard_storage_agent.files import read_text

_BOOT_NAMESPACE = uuid.UUID("7c0d4d2f-9a1e-4b8c-b3f2-1e5a6c7d8e9f")


def read_boot_id(proc_root: str = "/proc") -> str:
    """재부팅마다 바뀌는 식별자. 커널이 주지 않으면 (hostname, 부팅 시각) 으로 만든다."""
    value = read_text(os.path.join(proc_root, "sys/kernel/random/boot_id"))
    if value:
        return value
    return str(uuid.uuid5(_BOOT_NAMESPACE, f"{socket.gethostname()}:{int(psutil.boot_time())}"))


def local_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # 실제로 보내지 않는다. 라우팅용 로컬 주소만 얻는다
            return s.getsockname()[0]
    except OSError:
        return None


def read_os_release(etc_root: str = "/etc") -> str | None:
    """배포판 이름 (/etc/os-release 의 PRETTY_NAME). 예: "Ubuntu 22.04.4 LTS"."""
    text = read_text(os.path.join(etc_root, "os-release"))
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "PRETTY_NAME":
            return value.strip().strip("\"'") or None
    return None


def read_kernel(proc_root: str = "/proc") -> str | None:
    return read_text(os.path.join(proc_root, "sys/kernel/osrelease")) or platform.release() or None


def _first_float(path: str) -> float | None:
    text = read_text(path)
    try:
        return float(text.split()[0]) if text else None
    except ValueError:
        return None


def read_uptime(proc_root: str = "/proc") -> float | None:
    return _first_float(os.path.join(proc_root, "uptime"))


def read_load_1m(proc_root: str = "/proc") -> float | None:
    return _first_float(os.path.join(proc_root, "loadavg"))
