"""포트 현황의 공통 코드: /proc/net 해석(listen.py), Docker 응답 해석(dockerjson.py), 보고의 포트 합계 상한."""

import os

import pytest
from pydantic import ValidationError

from runboard_common.dockerjson import brief_entry, state_of
from runboard_common.listen import container_of, parse_proc_net, read_listen_ports, socket_owners
from runboard_common.schemas import MAX_PORTS, NodeInfo, NodeReport

HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
TCP = HEAD + (
    # 0.0.0.0:22 LISTEN root, 127.0.0.1:5432 LISTEN uid 999, 10.0.3.54:22 → 접속 중(ESTABLISHED, 01)
    "   0: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1111 1\n"
    "   1: 0100007F:1538 00000000:0000 0A 00000000:00000000 00:00000000 00000000   999        0 2222 1\n"
    "   2: 3603000A:0016 0F03000A:D2B4 01 00000000:00000000 02:0009A1E3 00000000     0        0 3333 4\n"
)
TCP6 = HEAD + (
    # :::22 LISTEN, ::1:631 LISTEN, ::ffff:127.0.0.1:8080 LISTEN
    "   0: 00000000000000000000000000000000:0016 00000000000000000000000000000000:0000 0A "
    "00000000:00000000 00:00000000 00000000     0        0 4444 1\n"
    "   1: 00000000000000000000000001000000:0277 00000000000000000000000000000000:0000 0A "
    "00000000:00000000 00:00000000 00000000     0        0 5555 1\n"
    "   2: 0000000000000000FFFF00000100007F:1F90 00000000000000000000000000000000:0000 0A "
    "00000000:00000000 00:00000000 00000000  1000        0 6666 1\n"
)
UDP = HEAD + (
    # 127.0.0.53:53 (상대 없음, 07), 10.0.3.54:40000 → 1.1.1.1:53 연결된(01) 소켓
    "  10: 3500007F:0035 00000000:0000 07 00000000:00000000 00:00000000 00000000   101        0 7777 2\n"
    "  11: 3603000A:9C40 01010101:0035 01 00000000:00000000 00:00000000 00000000  1000        0 8888 2\n"
)


def test_parse_proc_net_tcp_and_udp():
    assert [(s.address, s.port, s.uid, s.inode) for s in parse_proc_net(TCP, "tcp", False)] == [
        ("0.0.0.0", 22, 0, 1111),
        ("127.0.0.1", 5432, 999, 2222),
    ], "LISTEN 만"
    assert [(s.address, s.port) for s in parse_proc_net(TCP6, "tcp", True)] == [
        ("::", 22),
        ("::1", 631),
        ("::ffff:127.0.0.1", 8080),
    ]
    assert [(s.address, s.port, s.protocol) for s in parse_proc_net(UDP, "udp", False)] == [
        ("127.0.0.53", 53, "udp")
    ], "상대가 있는 UDP 소켓은 듣는 것이 아니다"
    assert list(parse_proc_net(HEAD + "garbage line\n", "tcp", False)) == []


def test_read_listen_ports_and_owners(tmp_path):
    net = tmp_path / "net"
    net.mkdir()
    (net / "tcp").write_text(
        TCP + TCP.splitlines(keepends=True)[1]
    )  # 같은 소켓 두 번 (SO_REUSEPORT)
    (net / "tcp6").write_text(TCP6)
    (net / "udp").write_text(UDP)
    # udp6 가 없다: IPv6 를 끈 커널. 오류가 아니다
    pid = tmp_path / "4242"
    (pid / "fd").mkdir(parents=True)
    os.symlink("socket:[1111]", pid / "fd" / "3")
    os.symlink("/dev/null", pid / "fd" / "0")
    (pid / "comm").write_text("sshd\n")
    (pid / "cgroup").write_text("0::/system.slice/ssh.service\n")
    other = tmp_path / "77"
    (other / "fd").mkdir(parents=True)
    os.symlink("socket:[2222]", other / "fd" / "9")
    (other / "comm").write_text("postgres\n")
    cid = "c" * 64
    (other / "cgroup").write_text(f"0::/system.slice/docker-{cid}.scope\n")
    (tmp_path / "self").mkdir()  # 숫자가 아닌 항목은 건너뛴다

    ports, failed = read_listen_ports(str(tmp_path), resolve=False)
    assert failed == []
    assert [(p["address"], p["port"], p["protocol"]) for p in ports] == [
        ("0.0.0.0", 22, "tcp"),
        ("::", 22, "tcp"),
        ("127.0.0.53", 53, "udp"),
        ("::1", 631, "tcp"),
        ("127.0.0.1", 5432, "tcp"),
        ("::ffff:127.0.0.1", 8080, "tcp"),
    ], "포트·프로토콜·주소 순, 같은 소켓은 한 번"
    assert "pid" not in ports[0] and ports[0]["user"] == "root"

    resolved, _ = read_listen_ports(str(tmp_path), resolve=True)
    by_port = {(p["port"], p["address"]): p for p in resolved}
    assert (by_port[22, "0.0.0.0"]["pid"], by_port[22, "0.0.0.0"]["command"]) == (4242, "sshd")
    assert by_port[22, "0.0.0.0"]["container_id"] is None
    assert by_port[5432, "127.0.0.1"]["container_id"] == cid, "컨테이너 안의 프로세스"
    assert "pid" not in by_port[631, "::1"], "주인을 못 찾은 소켓"
    assert socket_owners(str(tmp_path), set()) == {}

    (net / "tcp").unlink()
    _, failed = read_listen_ports(str(tmp_path), resolve=False)
    assert failed == [str(net / "tcp")]


def test_container_of():
    cid = "a" * 64
    assert container_of(f"0::/system.slice/docker-{cid}.scope\n") == cid
    assert container_of(f"12:memory:/docker/{cid}\n") == cid
    assert container_of("0::/user.slice/user-1000.slice\n") is None


def test_brief_entry_keeps_only_what_the_report_needs():
    item = {
        "Id": "d" * 64,
        "Names": ["/web"],
        "Image": "nginx:1.27",
        "State": "exited",
        "Ports": [],
        "Labels": {
            "com.docker.compose.project": "site",
            "com.docker.compose.service": "web",
            "runboard.owner": "minsu",
            "maintainer": "x",
        },
        "HostConfig": {"NetworkMode": "site_default"},
    }
    detail = {
        "State": {"Status": "exited"},
        "HostConfig": {
            "NetworkMode": "site_default",
            "PortBindings": {"80/tcp": [{"HostIp": "", "HostPort": "18080"}]},
        },
        "Config": {"Env": ["SECRET=1"]},
    }
    entry = brief_entry(item, detail)
    assert entry == {
        "id": "d" * 64,
        "name": "web",
        "image": "nginx:1.27",
        "state": "exited",
        "network_mode": "site_default",
        "compose_project": "site",
        "compose_service": "web",
        "labels": {"runboard.owner": "minsu"},
        "ports": [
            {"host_ip": "0.0.0.0", "host_port": 18080, "container_port": 80, "protocol": "tcp"}
        ],
    }
    assert state_of({"State": "Running"}, None) == "running"
    assert brief_entry({"Id": "e" * 64, "State": "running"})["name"] == "e" * 12, (
        "이름이 없으면 ID 앞 12자"
    )


def test_report_port_total_is_capped():
    node = NodeInfo(name="n1", boot_id="b", agent_version="t", measured_ts=0.0)
    port = {"host_ip": "0.0.0.0", "host_port": 1, "container_port": 1, "protocol": "tcp"}
    containers = [
        {
            "id": f"{i:064x}",
            "name": f"c{i}",
            "image": "x",
            "state": "running",
            "ports": [port] * 200,
        }
        for i in range(10)
    ]
    listen = [{"address": "0.0.0.0", "port": 2, "protocol": "tcp"}] * 48
    NodeReport(node=node, containers=containers, listen_ports=listen)  # 2048 개는 된다
    with pytest.raises(ValidationError, match="포트가"):
        NodeReport(node=node, containers=containers, listen_ports=listen + listen[:1])
    assert MAX_PORTS == 2048
    old = NodeReport(node=node)
    assert (old.containers, old.listen_ports) == (None, None), "옛 에이전트는 없다"
