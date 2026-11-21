"""호스트가 듣는 포트 읽기 (Linux). GPU 에이전트와 스토리지 에이전트가 같이 쓴다.

- /proc/net/tcp·tcp6 의 LISTEN(0A) 소켓과 /proc/net/udp·udp6 의 상대가 없는(07, 상대 포트 0) 소켓. ss -tuln 과 같다
- root 가 아니어도 읽힌다. 보이는 것은 읽는 프로세스의 네트워크 네임스페이스다 (에이전트는 호스트 네임스페이스에서
  돈다. 브리지 네트워크 컨테이너 안에서 듣는 소켓은 보이지 않고, Docker 가 연 호스트 포트(docker-proxy)와 호스트
  네트워크 컨테이너는 보인다)
- 같은 (주소, 포트, 프로토콜)은 한 번 (SO_REUSEPORT 로 여럿이 들어도)
- resolve 면 소켓 inode 를 /proc/<pid>/fd 에서 찾아 PID, 이름(/proc/<pid>/comm), 컨테이너(cgroup 의 64자 ID)를
  붙인다. 다른 계정의 fd 는 root 만 읽으므로 기본은 root 일 때만이다
- 계정 이름은 pwd 로 uid 를 찾는다. 없는 uid 는 None
"""

from __future__ import annotations

import ipaddress
import os
import pwd
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

TCP_LISTEN = "0A"
UDP_UNCONNECTED = "07"
_FILES = (("tcp", False), ("tcp6", True), ("udp", False), ("udp6", True))
_CONTAINER = re.compile(r"(?:docker-|/docker/|/containerd/|cri-containerd-)([0-9a-f]{64})")


@dataclass(frozen=True)
class Socket:
    address: str
    port: int
    protocol: str  # tcp | udp
    uid: int | None
    inode: int


def _ipv4(text: str) -> str:
    return str(ipaddress.IPv4Address(bytes.fromhex(text)[::-1]))


def _ipv6(text: str) -> str:
    """IPv4 대응 주소는 Python 판본과 상관없이 ::ffff:127.0.0.1 처럼 적는다."""
    raw = bytes.fromhex(text)
    ip = ipaddress.IPv6Address(b"".join(raw[i : i + 4][::-1] for i in range(0, 16, 4)))
    return f"::ffff:{ip.ipv4_mapped}" if ip.ipv4_mapped is not None else str(ip)


def parse_proc_net(text: str, protocol: str, ipv6: bool) -> Iterator[Socket]:
    """/proc/net/<tcp|udp>[6] 의 듣는 소켓. 읽지 못하는 줄은 건너뛴다."""
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 10:
            continue
        local, remote, state = parts[1], parts[2], parts[3].upper()
        if protocol == "tcp" and state != TCP_LISTEN:
            continue
        if protocol == "udp" and (state != UDP_UNCONNECTED or not remote.endswith(":0000")):
            continue
        addr, _, port_hex = local.partition(":")
        try:
            port = int(port_hex, 16)
            address = _ipv6(addr) if ipv6 else _ipv4(addr)
        except ValueError:
            continue
        if port == 0:
            continue
        yield Socket(
            address=address,
            port=port,
            protocol=protocol,
            uid=int(parts[7]) if parts[7].isdigit() else None,
            inode=int(parts[9]) if parts[9].isdigit() else 0,
        )


def container_of(cgroup: str) -> str | None:
    """/proc/<pid>/cgroup 내용에서 컨테이너 ID. 없으면 None."""
    m = _CONTAINER.search(cgroup)
    return m.group(1) if m else None


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def socket_owners(proc_root: str, inodes: set[int]) -> dict[int, int]:
    """소켓 inode → 그 소켓을 연 PID (처음 찾은 것). 읽지 못하는 프로세스는 건너뛴다."""
    found: dict[int, int] = {}
    if not inodes:
        return found
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return found
    for name in entries:
        if not name.isdigit():
            continue
        fd_dir = os.path.join(proc_root, name, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if target.startswith("socket:[") and target.endswith("]"):
                inode = int(target[8:-1]) if target[8:-1].isdigit() else -1
                if inode in inodes and inode not in found:
                    found[inode] = int(name)
        if len(found) == len(inodes):
            break
    return found


_USERS: dict[int, str | None] = {}


def user_name(uid: int | None) -> str | None:
    if uid is None:
        return None
    if uid not in _USERS:
        try:
            _USERS[uid] = pwd.getpwuid(uid).pw_name[:32]
        except (KeyError, OverflowError):
            _USERS[uid] = None
    return _USERS[uid]


def read_listen_ports(
    proc_root: str = "/proc", resolve: bool | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """(ListenPort 의 값 목록, 읽지 못한 파일). 주소·포트·프로토콜 순. resolve 가 None 이면 root 일 때만 PID 를 찾는다."""
    if resolve is None:
        resolve = os.geteuid() == 0
    sockets: dict[tuple[str, int, str], Socket] = {}
    failed: list[str] = []
    for name, ipv6 in _FILES:
        path = os.path.join(proc_root, "net", name)
        text = _read(path)
        if text is None:
            if name in ("tcp", "udp"):  # IPv6 를 끈 커널은 tcp6·udp6 이 없다
                failed.append(path)
            continue
        protocol = name.rstrip("6")
        for sock in parse_proc_net(text, protocol, ipv6):
            sockets.setdefault((sock.address, sock.port, sock.protocol), sock)
    owners = (
        socket_owners(proc_root, {s.inode for s in sockets.values() if s.inode}) if resolve else {}
    )
    out = []
    for key in sorted(sockets, key=lambda k: (k[1], k[2], k[0])):
        sock = sockets[key]
        item: dict[str, Any] = {
            "address": sock.address,
            "port": sock.port,
            "protocol": sock.protocol,
            "uid": sock.uid,
            "user": user_name(sock.uid),
        }
        pid = owners.get(sock.inode)
        if pid is not None:
            comm = _read(os.path.join(proc_root, str(pid), "comm"))
            cgroup = _read(os.path.join(proc_root, str(pid), "cgroup")) or ""
            item["pid"] = pid
            item["command"] = (comm.strip()[:64] or None) if comm else None
            item["container_id"] = container_of(cgroup)
        out.append(item)
    return out, failed
