"""Docker 컨테이너 수집기 (collector/containers.py): Docker API 응답 읽기, 워커, cgroup, 보고 한도."""

from __future__ import annotations

import os
import socket

import httpx
import pytest

from runboard_common.dockerjson import bound_ports, parse_rfc3339, published_ports
from runboard_common.schemas import MAX_PORTS
from runboard_storage_agent.collector.containers import (
    PASS_DEADLINE_S,
    ContainerEntry,
    ContainerStats,
    ContainerWorker,
    DockerClient,
    DockerDfWorker,
    cgroup_dir,
    container_entry,
    parse_io_stat,
    parse_system_df,
    read_cgroup,
)
from runboard_storage_agent.collector.fake import FakeCollector
from runboard_storage_agent.collector.system import SystemCollector
from runboard_storage_agent.config import AgentConfig
from runboard_storage_agent.limits import CONTAINER_BUDGET, build_report

CID = "a" * 64
CID2 = "b" * 64
NODE = {
    "name": "nas01",
    "boot_id": "boot",
    "agent_version": "test",
    "measured_ts": 1_760_600_000.0,
}

LIST = [
    {
        "Id": CID,
        "Names": ["/nextcloud-app"],
        "Image": "nextcloud:29-apache",
        "Created": 1_760_000_000,
        "State": "running",
        "Ports": [
            {"IP": "0.0.0.0", "PrivatePort": 80, "PublicPort": 8080, "Type": "tcp"},
            {"IP": "::", "PrivatePort": 80, "PublicPort": 8080, "Type": "tcp"},
            {"PrivatePort": 443, "Type": "tcp"},  # EXPOSE 만 있다
        ],
        "Labels": {
            "com.docker.compose.project": "nextcloud",
            "com.docker.compose.service": "app",
            "runboard.launcher": "jihye",
            "org.opencontainers.image.version": "29",
        },
        "HostConfig": {"NetworkMode": "nextcloud_default"},
        "Mounts": [
            {
                "Type": "bind",
                "Source": "/tank/data/nextcloud",
                "Destination": "/var/www/html",
                "RW": True,
            },
            {
                "Type": "volume",
                "Name": "nc_config",
                "Source": "/var/lib/docker/volumes/nc_config/_data",
                "Destination": "/config",
                "RW": False,
            },
        ],
    },
    {
        "Id": CID2,
        "Names": ["/syncthing"],
        "Image": "syncthing/syncthing:1.27",
        "Created": 1_759_000_000,
        "State": "exited",
        "Ports": [],
        "Labels": {},
        "HostConfig": {"NetworkMode": "bridge"},
        "Mounts": [],
    },
]

DETAIL = {
    CID: {
        "Id": CID,
        "RestartCount": 2,
        "State": {
            "Status": "running",
            "Pid": 4242,
            "ExitCode": 0,
            "OOMKilled": False,
            "StartedAt": "2025-10-16T03:12:45.123456789Z",
            "FinishedAt": "2025-10-16T03:12:40Z",
            "Health": {"Status": "healthy"},
        },
        "HostConfig": {"NetworkMode": "nextcloud_default", "RestartPolicy": {"Name": "always"}},
        "Config": {"Env": ["POSTGRES_PASSWORD=secret"], "Cmd": ["apache2-foreground"]},
    },
    CID2: {
        "Id": CID2,
        "RestartCount": 0,
        "State": {
            "Status": "exited",
            "Pid": 0,
            "ExitCode": 137,
            "OOMKilled": True,
            "StartedAt": "2025-10-10T00:00:00Z",
            "FinishedAt": "2025-10-14T09:00:00+09:00",
        },
        "HostConfig": {
            "NetworkMode": "bridge",
            "RestartPolicy": {"Name": "unless-stopped"},
            "PortBindings": {
                "8384/tcp": [{"HostIp": "", "HostPort": "8384"}],
                "22000/udp": [{"HostIp": "127.0.0.1", "HostPort": "22000"}],
                "9999/tcp": [{"HostIp": "", "HostPort": ""}],  # Docker 가 고른다
            },
        },
    },
}


class FakeDocker:
    """httpx.MockTransport 로 흉내 낸 Docker 데몬. fail[경로] 가 있으면 그 응답(또는 예외)을 낸다."""

    def __init__(self) -> None:
        self.containers = list(LIST)
        self.details = dict(DETAIL)
        self.fail: dict[str, object] = {}
        self.calls: list[str] = []
        self.df = {
            "LayersSize": 1000,
            "Containers": [{"SizeRw": 10}, {"SizeRw": 5}],
            "Volumes": [{"UsageData": {"Size": 300}}, {"UsageData": {"Size": -1}}],
            "BuildCache": [{"Size": 70, "Shared": False}, {"Size": 30, "Shared": True}],
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(path)
        failure = self.fail.get(path)
        if isinstance(failure, Exception):
            raise failure
        if isinstance(failure, int):
            return httpx.Response(failure, json={"message": "boom"})
        if path == "/version":
            return httpx.Response(200, json={"Version": "27.3.1", "ApiVersion": "1.47"})
        if path == "/containers/json":
            assert request.url.params.get("all") == "1"
            return httpx.Response(200, json=self.containers)
        if path == "/system/df":
            return httpx.Response(200, json=self.df)
        if path.startswith("/containers/") and path.endswith("/json"):
            cid = path.split("/")[2]
            if cid in self.details:
                return httpx.Response(200, json=self.details[cid])
            return httpx.Response(404, json={"message": "No such container"})
        return httpx.Response(404, json={"message": "page not found"})

    def client(self) -> DockerClient:
        return DockerClient("/var/run/docker.sock", transport=httpx.MockTransport(self.handler))


def test_parse_rfc3339():
    assert parse_rfc3339("2025-10-16T03:12:45Z") == 1_760_584_365.0
    assert parse_rfc3339("2025-10-16T03:12:45.5Z") == 1_760_584_365.5
    assert parse_rfc3339("2025-10-16T12:12:45.123456789+09:00") == pytest.approx(
        1_760_584_365.123456789
    )
    assert parse_rfc3339("0001-01-01T00:00:00Z") is None, "아직 없음"
    assert parse_rfc3339("어제") is None and parse_rfc3339(None) is None


def test_ports_from_list_and_bindings():
    assert published_ports(LIST[0]["Ports"]) == [
        {"host_ip": "0.0.0.0", "host_port": 8080, "container_port": 80, "protocol": "tcp"},
        {"host_ip": "::", "host_port": 8080, "container_port": 80, "protocol": "tcp"},
    ], "호스트 포트가 없는 EXPOSE 는 뺀다"
    assert bound_ports(DETAIL[CID2]["HostConfig"]["PortBindings"]) == [
        {"host_ip": "127.0.0.1", "host_port": 22000, "container_port": 22000, "protocol": "udp"},
        {"host_ip": "0.0.0.0", "host_port": 8384, "container_port": 8384, "protocol": "tcp"},
    ], "주소가 비면 0.0.0.0, 호스트 포트가 비면 뺀다"
    assert bound_ports({"80/tcp": [{"HostPort": "8000-8010"}]}) == [], (
        "범위는 어느 것을 쓸지 모른다"
    )
    assert bound_ports(None) == []


def test_container_entry_running_and_stopped():
    running = container_entry(LIST[0], DETAIL[CID])
    assert running == {
        "id": CID,
        "name": "nextcloud-app",
        "image": "nextcloud:29-apache",
        "state": "running",
        "network_mode": "nextcloud_default",
        "compose_project": "nextcloud",
        "compose_service": "app",
        "labels": {"runboard.launcher": "jihye"},
        "ports": published_ports(LIST[0]["Ports"]),
        "health": "healthy",
        "created_ts": 1_760_000_000.0,
        "started_ts": pytest.approx(1_760_584_365.123456789),
        "finished_ts": 1_760_584_360.0,
        "exit_code": None,
        "oom_killed": False,
        "restart_count": 2,
        "restart_policy": "always",
        "mounts": [
            {
                "type": "bind",
                "source": "/tank/data/nextcloud",
                "destination": "/var/www/html",
                "name": None,
                "readonly": False,
            },
            {
                "type": "volume",
                "source": "/var/lib/docker/volumes/nc_config/_data",
                "destination": "/config",
                "name": "nc_config",
                "readonly": True,
            },
        ],
    }
    assert "secret" not in repr(running), "환경변수는 싣지 않는다"
    stopped = container_entry(LIST[1], DETAIL[CID2])
    assert (stopped["state"], stopped["exit_code"], stopped["oom_killed"]) == ("exited", 137, True)
    assert stopped["finished_ts"] == parse_rfc3339("2025-10-14T00:00:00Z")
    assert [p["host_port"] for p in stopped["ports"]] == [22000, 8384], "멈춘 컨테이너는 바인딩"
    assert container_entry(LIST[1], None)["state"] == "exited", "상세가 없으면 목록의 상태"


def test_worker_reads_list_and_details():
    docker = FakeDocker()
    worker = ContainerWorker(docker.client(), period=30)
    worker.run_once()
    snap = worker.snapshot
    assert (snap.version, snap.api_version, snap.errors) == ("27.3.1", "1.47", ())
    assert [e.values["name"] for e in snap.containers] == ["nextcloud-app", "syncthing"]
    assert docker.calls == [
        "/version",
        "/containers/json",
        f"/containers/{CID}/json",
        f"/containers/{CID2}/json",
    ]


def test_worker_skips_removed_and_keeps_list_values_on_detail_error():
    docker = FakeDocker()
    del docker.details[CID2]  # 목록과 상세 사이에 지워졌다
    docker.fail[f"/containers/{CID}/json"] = 500
    worker = ContainerWorker(docker.client(), period=30)
    worker.run_once()
    snap = worker.snapshot
    assert [e.values["name"] for e in snap.containers] == ["nextcloud-app"]
    assert snap.containers[0].values["state"] == "running", "목록의 상태"
    assert [(e.item, e.code) for e in snap.errors] == [("docker", "ERROR")]
    assert "HTTP 500 boom" in snap.errors[0].message


@pytest.mark.parametrize(
    "path, failure",
    [
        ("/containers/json", httpx.ReadTimeout("slow")),
        (f"/containers/{CID}/json", httpx.ReadTimeout("slow")),
        ("/version", httpx.ConnectError("Connection refused")),
        ("/containers/json", 500),
    ],
)
def test_worker_drops_the_list_when_docker_fails(path, failure):
    docker = FakeDocker()
    worker = ContainerWorker(docker.client(), period=30)
    worker.run_once()
    assert worker.snapshot.containers is not None
    docker.fail[path] = failure
    worker.run_once()
    assert worker.snapshot.containers is None, "멈춘 데몬의 지난 목록을 보내지 않는다"
    assert [(e.scope, e.item, e.code) for e in worker.snapshot.errors] == [
        ("node", "docker", "ERROR")
    ]


def test_worker_gives_up_a_slow_pass():
    docker = FakeDocker()
    clock = {"t": 0.0}

    def handler(request):
        clock["t"] += PASS_DEADLINE_S / 2
        return docker.handler(request)

    client = DockerClient("/x", transport=httpx.MockTransport(handler))
    worker = ContainerWorker(client, period=30, clock=lambda: clock["t"])
    worker.run_once()
    assert worker.snapshot.containers is None
    assert "응답이 느리다" in worker.snapshot.errors[0].message


def test_no_socket_is_no_docker_until_it_disappears(tmp_path):
    path = tmp_path / "docker.sock"
    worker = ContainerWorker(DockerClient(str(path)), period=30)
    worker.run_once()
    assert (worker.snapshot.containers, worker.snapshot.errors) == (None, ()), "Docker 가 없는 서버"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.close()  # 소켓 파일만 남는다. 붙으면 거절된다
    worker.run_once()
    assert worker.snapshot.containers is None and worker.snapshot.errors[0].code == "ERROR"
    path.unlink()
    worker.run_once()
    assert "없어졌다" in worker.snapshot.errors[0].message, "있던 소켓이 없어지면 오류"


@pytest.mark.skipif(os.geteuid() == 0, reason="root 는 권한 검사를 건너뛴다")
def test_socket_without_permission(tmp_path):
    path = tmp_path / "docker.sock"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen()
    try:
        os.chmod(path, 0)
        worker = ContainerWorker(DockerClient(str(path)), period=30)
        worker.run_once()
        error = worker.snapshot.errors[0]
        assert (error.code, worker.snapshot.containers) == ("NO_PERMISSION", None)
    finally:
        server.close()


def test_df_worker_sums_and_keeps_last_values_on_failure():
    docker = FakeDocker()
    worker = DockerDfWorker(docker.client(), period=3600, wall_clock=lambda: 123.0)
    worker.run_once()
    assert worker.snapshot.values == {
        "images_bytes": 1000,
        "containers_bytes": 15,
        "volumes_bytes": 300,
        "build_cache_bytes": 70,
        "df_measured_ts": 123.0,
    }
    docker.fail["/system/df"] = httpx.ReadTimeout("slow")
    worker.run_once()
    assert worker.snapshot.values["images_bytes"] == 1000
    assert worker.snapshot.errors[0].item == "docker_df"
    assert parse_system_df({"LayersSize": 0})["volumes_bytes"] == 0, "볼륨이 없으면 0"


# ---------------------------------------------------------------------- cgroup


def _cgroup(tree, rel: str, *, usec: int, rbytes: int, wbytes: int, current: int, limit: str):
    tree.write(f"{rel}/cgroup.procs", "4242\n")
    tree.write(f"{rel}/cpu.stat", f"usage_usec {usec}\nuser_usec 1\nsystem_usec 2\n")
    tree.write(
        f"{rel}/io.stat",
        f"8:0 rbytes={rbytes} wbytes={wbytes} rios=1 wios=2 dbytes=0 dios=0\n"
        "259:0 rbytes=100 wbytes=50 rios=1 wios=1 dbytes=0 dios=0\n",
    )
    tree.write(f"{rel}/memory.current", f"{current}\n")
    tree.write(f"{rel}/memory.stat", "anon 1\nfile 9\ninactive_file 1000\n")
    tree.write(f"{rel}/memory.max", f"{limit}\n")


def test_cgroup_dir_drivers_and_pid(tree):
    assert cgroup_dir(tree.sys, tree.proc, CID, None) is None
    tree.write(f"sys/fs/cgroup/docker/{CID}/cgroup.procs", "1\n")
    assert cgroup_dir(tree.sys, tree.proc, CID, None).endswith(f"fs/cgroup/docker/{CID}")
    tree.write(f"sys/fs/cgroup/system.slice/docker-{CID}.scope/cgroup.procs", "1\n")
    assert cgroup_dir(tree.sys, tree.proc, CID, None).endswith(f"docker-{CID}.scope"), (
        "systemd 먼저"
    )
    other = "c" * 64
    tree.write(f"sys/fs/cgroup/custom.slice/ctr-{other}/cgroup.procs", "1\n")
    tree.write("proc/77/cgroup", f"0::/custom.slice/ctr-{other}/init.scope\n")
    assert cgroup_dir(tree.sys, tree.proc, other, 77).endswith(f"custom.slice/ctr-{other}"), (
        "주 프로세스의 cgroup 에서 ID 가 든 마디까지"
    )


def test_read_cgroup_and_rates(tree):
    rel = f"sys/fs/cgroup/system.slice/docker-{CID}.scope"
    _cgroup(tree, rel, usec=1_000_000, rbytes=1000, wbytes=500, current=5000, limit="max")
    path = str(tree.root / rel)
    counters, used, limit = read_cgroup(path)
    assert (counters.cpu_usec, counters.read_bytes, counters.write_bytes) == (1_000_000, 1100, 550)
    assert (used, limit) == (4000, None), "inactive_file 을 빼고, max 는 한도 없음"
    assert parse_io_stat(None) == (None, None) and parse_io_stat("") == (0, 0)

    stats = ContainerStats()
    entry = ContainerEntry({"id": CID, "name": "x"}, path)
    first = stats.apply([entry], 100.0)[0]
    assert (first["mem_used_bytes"], "cpu_pct" in first) == (4000, False), "첫 보고는 속도가 없다"
    _cgroup(tree, rel, usec=3_000_000, rbytes=21_000, wbytes=500, current=5000, limit="1048576")
    second = stats.apply([entry], 110.0)[0]
    assert (second["cpu_pct"], second["read_bps"], second["write_bps"]) == (20.0, 2000.0, 0.0)
    assert second["mem_limit_bytes"] == 1_048_576
    _cgroup(tree, rel, usec=10, rbytes=0, wbytes=0, current=1, limit="max")
    third = stats.apply([entry], 120.0)[0]
    assert third["cpu_pct"] is None, "카운터가 줄면(다시 띄웠다) 속도를 모른다"
    assert stats.apply([ContainerEntry({"id": CID2}, None)], 130.0) == [{"id": CID2}]


def test_system_collector_reports_containers(tree, helpers):
    docker = FakeDocker()
    rel = f"sys/fs/cgroup/system.slice/docker-{CID}.scope"
    _cgroup(tree, rel, usec=1_000_000, rbytes=0, wbytes=0, current=5000, limit="max")
    clock = {"t": 0.0}
    collector = SystemCollector(
        AgentConfig(node_name="nas01", smart=False),
        proc_root=tree.proc,
        sys_root=tree.sys,
        etc_root=tree.etc,
        runner=helpers.CannedRunner({}),  # 명령은 모두 없다 (zpool 없음)
        statvfs=lambda path: helpers.FakeStat(blocks=10, bfree=5, bavail=5),
        clock=lambda: clock["t"],
        docker=docker.client(),
    )
    report = collector.collect()
    assert report.containers is None and report.docker is None, "첫 바퀴 전에는 수집하지 않음"
    collector.prime()
    collector.docker_df.run_once()
    report = collector.collect()
    names = {c.name: c for c in report.containers}
    assert set(names) == {"nextcloud-app", "syncthing"}
    assert (
        names["nextcloud-app"].mem_used_bytes == 4000 and names["syncthing"].mem_used_bytes is None
    )
    assert (report.docker.version, report.docker.images_bytes) == ("27.3.1", 1000)
    clock["t"] = 10.0
    _cgroup(tree, rel, usec=2_000_000, rbytes=0, wbytes=0, current=5000, limit="max")
    report = collector.collect()
    assert next(c for c in report.containers if c.name == "nextcloud-app").cpu_pct == 10.0
    docker.fail["/containers/json"] = 500
    collector.containers.run_once()
    report = collector.collect()
    assert report.containers is None and report.docker is None
    assert any(e.item == "docker" for e in report.errors)
    collector.close()


def test_containers_off_reads_nothing(tree):
    collector = SystemCollector(
        AgentConfig(node_name="nas01", smart=False, containers=False),
        proc_root=tree.proc,
        sys_root=tree.sys,
        etc_root=tree.etc,
    )
    assert collector.containers is None and collector.docker is None
    report = collector.collect()
    assert report.containers is None and report.docker is None


# ---------------------------------------------------------------------- 보고 한도


def _container(i: int, **extra) -> dict:
    return {
        "id": f"{i:064x}",
        "name": f"c{i}",
        "image": "busybox",
        "state": "running",
        **extra,
    }


def test_limits_clip_labels_mounts_and_ports():
    labels = {f"runboard.k{i:02d}": "v" * 300 for i in range(20)}
    labels["runboard." + "x" * 200] = "too long key"
    mounts = [{"destination": f"/m{i}", "source": "/s"} for i in range(40)]
    mounts.insert(0, {"destination": "/long", "source": "/" + "p" * 300})
    ports = [
        {"host_ip": "0.0.0.0", "host_port": 1000 + i, "container_port": 80, "protocol": "tcp"}
        for i in range(300)
    ]
    report = build_report(
        NODE,
        containers=[_container(1, labels=labels, mounts=mounts, ports=ports, name="n" * 200)],
    )
    c = report.containers[0]
    assert len(c.name) == 128
    assert len(c.labels) == 16 and all(len(v) == 256 for v in c.labels.values())
    assert len(c.mounts) == 32 and c.mounts[0].destination == "/m0", "긴 경로의 마운트는 뺀다"
    assert len(c.ports) == 256
    assert all(e.item == "limit" and e.code == "NOT_SUPPORTED" for e in report.errors)
    assert len(report.errors) == 4


def test_limits_total_ports_and_bad_container():
    ports = [
        {"host_ip": "0.0.0.0", "host_port": 1 + i, "container_port": 80, "protocol": "tcp"}
        for i in range(200)
    ]
    items = [_container(i, ports=ports) for i in range(12)]
    items.append({"id": "short", "name": "bad", "image": "x", "state": "running"})
    report = build_report(NODE, containers=items)
    assert len(report.containers) == 12
    assert sum(len(c.ports) for c in report.containers) == MAX_PORTS
    assert [c.ports for c in report.containers][-1] == [], "포트 한도를 넘은 컨테이너는 포트 없이"
    assert any(e.scope == "container:bad" and e.item == "validation" for e in report.errors)
    assert build_report(NODE, containers=[]).containers == [], "빈 목록은 컨테이너 없음"
    assert build_report(NODE).containers is None, "None 은 수집하지 않음"


def test_limits_budget_slims_then_cuts():
    mount = {"type": "bind", "source": "/" + "s" * 250, "destination": "/" + "d" * 250}
    labels = {f"runboard.{i:03d}" + "k" * 100: "v" * 256 for i in range(16)}
    items = [_container(i, mounts=[mount] * 32, labels=labels) for i in range(256)]
    report = build_report(NODE, containers=items)
    size = len(report.model_dump_json())
    assert size < 2 * 1024 * 1024, "보고 본문 상한 안"
    assert len(report.containers) == 256
    assert report.containers[0].mounts and not report.containers[-1].mounts
    assert any("마운트·라벨을 뺐다" in e.message for e in report.errors)
    assert len(report.model_dump_json(include={"containers"})) > CONTAINER_BUDGET / 2


def test_fake_collector_containers():
    ok = FakeCollector("nas01", clock=lambda: 1_760_600_000.0).collect()
    states = {c.name: c.state for c in ok.containers}
    assert states["syncthing"] == "exited" and states["nextcloud-app"] == "running"
    assert {c.name for c in ok.containers if c.network_mode == "host"} == {"node-exporter"}
    db = next(c for c in ok.containers if c.name == "nextcloud-db")
    assert {p.host_ip for p in db.ports} == {"127.0.0.1"}
    ftp = next(c for c in ok.containers if c.name == "ftp")
    assert [p.host_port for p in ftp.ports] == [21, *range(21000, 21011)]
    bad = FakeCollector("nas01", degraded=True, clock=lambda: 1_760_600_000.0).collect()
    app = next(c for c in bad.containers if c.name == "nextcloud-app")
    assert (app.state, app.oom_killed, app.exit_code) == ("restarting", True, 137)
    later = FakeCollector("nas01", degraded=True, clock=lambda: 1_760_600_600.0).collect()
    again = next(c for c in later.containers if c.name == "nextcloud-app")
    assert again.restart_count - app.restart_count == 5, "10분에 다섯 번"


# ---------------------------------------------------------------------- 듣는 포트 (collector/ports.py)

TCP = (
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    "   0: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1111 1\n"
)


def test_listen_worker_and_report(tree):
    from runboard_storage_agent.collector.ports import ListenWorker

    worker = ListenWorker(period=30, proc_root=tree.proc, resolve=False)
    assert worker.snapshot.ports is None, "첫 바퀴 전에는 읽지 않음"
    worker.run_once()
    assert worker.snapshot.ports == () and worker.snapshot.errors[0].item == "ports", (
        "/proc/net/tcp 가 없으면 오류"
    )
    tree.write("proc/net/tcp", TCP)
    tree.write("proc/net/udp", TCP.splitlines()[0] + "\n")
    worker.run_once()
    assert [(p["address"], p["port"]) for p in worker.snapshot.ports] == [("0.0.0.0", 22)]
    assert worker.snapshot.errors == ()


def test_system_collector_sends_listen_ports(tree, helpers):
    tree.write("proc/net/tcp", TCP)
    tree.write("proc/net/udp", TCP.splitlines()[0] + "\n")
    collector = SystemCollector(
        AgentConfig(node_name="nas01", smart=False, containers=False),
        proc_root=tree.proc,
        sys_root=tree.sys,
        etc_root=tree.etc,
        runner=helpers.CannedRunner({}),
        statvfs=lambda path: helpers.FakeStat(blocks=10, bfree=5, bavail=5),
    )
    assert collector.collect().listen_ports is None, "첫 바퀴 전"
    collector.prime()
    report = collector.collect()
    assert [(p.address, p.port, p.protocol) for p in report.listen_ports] == [
        ("0.0.0.0", 22, "tcp")
    ]
    off = SystemCollector(
        AgentConfig(node_name="nas01", smart=False, containers=False, ports=False),
        proc_root=tree.proc,
        sys_root=tree.sys,
        etc_root=tree.etc,
    )
    assert off.ports is None and off.collect().listen_ports is None


def test_limits_listen_ports_take_what_containers_leave():
    port = {"host_ip": "0.0.0.0", "host_port": 1, "container_port": 1, "protocol": "tcp"}
    items = [_container(i, ports=[port] * 200) for i in range(10)]  # 2000 개
    listen = [{"address": "0.0.0.0", "port": 1 + i, "protocol": "tcp"} for i in range(60)]
    listen.append({"address": "0.0.0.0", "port": 0, "protocol": "tcp"})  # 형식에 맞지 않는다
    report = build_report(NODE, containers=items, listen_ports=listen)
    assert len(report.listen_ports) == MAX_PORTS - 2000
    assert any("듣는 포트 12개를 뺐다" in e.message for e in report.errors)
    assert any("듣는 포트 1개가 보고 형식에 맞지 않아" in e.message for e in report.errors)
    assert build_report(NODE, listen_ports=[]).listen_ports == []


def test_fake_listen_ports_follow_running_containers():
    ok = FakeCollector("nas01", clock=lambda: 1_760_600_000.0).collect()
    by_port = {(lp.address, lp.port, lp.protocol): lp for lp in ok.listen_ports}
    assert by_port["0.0.0.0", 8080, "tcp"].command == "docker-proxy"
    assert ("0.0.0.0", 8384, "tcp") not in by_port, "멈춘 syncthing 의 포트는 아무도 듣지 않는다"
    exporter = by_port["::", 9100, "tcp"]
    node_exporter = next(c for c in ok.containers if c.name == "node-exporter")
    assert exporter.container_id == node_exporter.id, "호스트 네트워크 컨테이너의 프로세스"
    bad = FakeCollector("nas01", degraded=True, clock=lambda: 1_760_600_000.0).collect()
    assert ("0.0.0.0", 8080, "tcp") not in {
        (lp.address, lp.port, lp.protocol) for lp in bad.listen_ports
    }, "재시작 중인 컨테이너는 포트를 듣지 않는다"
