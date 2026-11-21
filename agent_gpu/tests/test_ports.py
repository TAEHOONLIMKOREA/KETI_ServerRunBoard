"""GPU 에이전트의 포트 현황 (collector/ports.py·containers.py): 한도, 스냅숏을 보낼 보고에 한 번 싣기, Docker 읽기."""

import json
import threading

import pytest

from runboard_agent.collector.containers import list_containers
from runboard_agent.collector.fake import FakeCollector, FakePortSource
from runboard_agent.collector.ports import CONTAINER_BUDGET, PortWorker, SystemPortSource, fit_ports
from runboard_agent.config import AgentConfig, FakeOptions, load_config
from runboard_agent.main import run_loop
from runboard_common.schemas import MAX_PORTS, ReportError


def _container(i: int, **extra) -> dict:
    return {"id": f"{i:064x}", "name": f"c{i}", "image": "busybox", "state": "running", **extra}


def _port(n: int) -> dict:
    return {"host_ip": "0.0.0.0", "host_port": n, "container_port": 80, "protocol": "tcp"}


def test_fit_ports_caps():
    errors: list[ReportError] = []
    labels = {f"runboard.k{i:02d}": "v" * 300 for i in range(20)}
    containers, listen = fit_ports(
        [
            _container(1, labels=labels, ports=[_port(1 + i) for i in range(300)], name="n" * 200),
            {"id": "short", "name": "bad", "image": "x", "state": "running"},
        ],
        [
            {"address": "0.0.0.0", "port": 22, "protocol": "tcp"},
            {"address": "x", "port": 0, "protocol": "tcp"},
        ],
        errors,
    )
    c = containers[0]
    assert (len(containers), len(c.name), len(c.labels), len(c.ports)) == (1, 128, 16, 256)
    assert all(len(v) == 256 for v in c.labels.values())
    assert [lp.port for lp in listen] == [22]
    assert {e.item for e in errors} == {"ports"}, (
        "포트 현황의 오류는 item ports 다 (서버가 GPU 건강에 넣지 않는다)"
    )
    assert fit_ports(None, None, []) == (None, None), "None 은 읽지 못함 그대로"


def test_fit_ports_total_and_budget():
    errors: list[ReportError] = []
    many = [_container(i, ports=[_port(1 + j) for j in range(200)]) for i in range(11)]
    containers, listen = fit_ports(many, [{"address": "::", "port": 22, "protocol": "tcp"}], errors)
    assert sum(len(c.ports) for c in containers) == MAX_PORTS and listen == []
    assert any("듣는 포트 1개" in e.message for e in errors)

    errors = []
    labels = {f"runboard.{i:03d}" + "k" * 100: "v" * 256 for i in range(16)}
    fat = [_container(i, labels=labels, name="n" * 128, image="i" * 256) for i in range(256)]
    containers, _ = fit_ports(fat, [], errors)
    size = sum(len(c.model_dump_json()) for c in containers)
    assert size < 2 * 1024 * 1024 and len(containers) == 256
    assert containers[0].labels and not containers[-1].labels
    assert size > CONTAINER_BUDGET / 2


def test_worker_hands_a_snapshot_to_one_sent_report():
    calls = {"n": 0}

    def source():
        calls["n"] += 1
        return (
            [_container(1, ports=[_port(8080)])],
            [{"address": "0.0.0.0", "port": 22, "protocol": "tcp"}],
            [],
        )

    worker = PortWorker(source, period=30)
    report = FakeCollector("fake01", clock=lambda: 1_760_600_000.0).collect()
    same, snap = worker.attach(report)
    assert snap is None and same is report, "읽기 전에는 싣지 않는다"
    worker.run_once()
    with_ports, snap = worker.attach(report)
    assert [c.name for c in with_ports.containers] == ["c1"] and with_ports.listen_ports[
        0
    ].port == 22
    assert report.containers is None, "원래 보고는 그대로"
    _, snap2 = worker.attach(report)
    assert snap2 is snap, "보내지 못했으면 다음 보고에 다시 싣는다"
    worker.delivered(snap)
    assert worker.attach(report)[1] is None, "보낸 스냅숏은 다시 싣지 않는다"
    worker.run_once()
    assert worker.attach(report)[1].seq == 2


def test_worker_survives_a_failing_source(caplog):
    def source():
        raise RuntimeError("boom")

    worker = PortWorker(source, period=30)
    worker.run_once()
    assert worker.pending() is None and "포트 읽기 실패" in caplog.text


class _NotFound(Exception):
    pass


_NotFound.__name__ = "NotFound"


class _Api:
    def __init__(self, items, details):
        self.items, self.details, self.inspected = items, details, []

    def containers(self, all):
        assert all is True
        return self.items

    def inspect_container(self, cid):
        self.inspected.append(cid)
        if cid not in self.details:
            raise _NotFound(cid)
        return self.details[cid]


class _Client:
    def __init__(self, api):
        self.api = api


def test_list_containers_reads_details_only_for_stopped_ones():
    running = {
        "Id": "a" * 64,
        "Names": ["/web"],
        "Image": "nginx",
        "State": "running",
        "Ports": [{"IP": "0.0.0.0", "PrivatePort": 80, "PublicPort": 18080, "Type": "tcp"}],
        "Labels": {},
        "HostConfig": {"NetworkMode": "bridge"},
    }
    stopped = {**running, "Id": "b" * 64, "Names": ["/old"], "State": "exited", "Ports": []}
    gone = {**stopped, "Id": "c" * 64, "Names": ["/gone"]}
    details = {
        "b" * 64: {
            "State": {"Status": "exited"},
            "HostConfig": {"PortBindings": {"80/tcp": [{"HostPort": "18081"}]}},
        }
    }
    api = _Api([running, stopped, gone], details)
    out = list_containers(_Client(api))
    assert [(c["name"], [p["host_port"] for p in c["ports"]]) for c in out] == [
        ("web", [18080]),
        ("old", [18081]),
    ], "지워진 컨테이너는 뺀다"
    assert api.inspected == ["b" * 64, "c" * 64]


def test_system_source_without_docker_sends_listen_ports_only(tmp_path):
    source = SystemPortSource(socket_path=str(tmp_path / "docker.sock"))
    containers, listen, errors = source()
    assert containers is None and isinstance(listen, list)
    assert not [e for e in errors if e.item == "docker"], "Docker 가 없는 노드는 오류가 아니다"


def test_system_source_reports_docker_failures(tmp_path, monkeypatch):
    sock = tmp_path / "docker.sock"
    sock.touch()
    import docker

    def refuse(**kw):
        raise docker.errors.DockerException(
            "Error while fetching server API version: Permission denied"
        )

    monkeypatch.setattr(docker, "from_env", refuse)
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    containers, _, errors = SystemPortSource(socket_path=str(sock))()
    assert containers is None
    assert [(e.item, e.code) for e in errors] == [("docker", "NO_PERMISSION")]


def test_fake_port_source():
    containers, listen, errors = FakePortSource("fake01")()
    states = {c["name"]: c["state"] for c in containers}
    assert states["minsu_lab"] == "exited" and states["dcgm-exporter"] == "running"
    triton = next(c for c in containers if c["name"] == "triton-bench")
    assert [(p["host_port"], p["container_port"]) for p in triton["ports"]] == [
        (8001, 8000),
        (8002, 8001),
        (8003, 8002),
    ]
    proxies = {(lp["address"], lp["port"]) for lp in listen if lp["uid"] == 0}
    assert ("0.0.0.0", 6006) in proxies and ("0.0.0.0", 8888) not in proxies, (
        "멈춘 컨테이너의 포트는 아무도 듣지 않는다"
    )
    assert errors == []
    other, _, _ = FakePortSource("fake02")()
    assert other[0]["id"] != containers[0]["id"], "노드마다 ID 가 다르다"


def test_run_loop_once_carries_ports(capsys):
    cfg = AgentConfig(collector="fake", node_name="fake01", fake=FakeOptions(gpu_count=1))
    assert run_loop(cfg, once=True, print_json=True, stop=threading.Event()) == 0
    out = json.loads(capsys.readouterr().out)
    assert {c["name"] for c in out["containers"]} >= {"taehoon_torch", "minsu_lab"}
    assert any(lp["port"] == 22 for lp in out["listen_ports"])
    off = AgentConfig(collector="fake", ports=False, fake=FakeOptions(gpu_count=1))
    assert run_loop(off, once=True, print_json=True, stop=threading.Event()) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["containers"], out["listen_ports"]) == (None, None)


def test_port_settings(tmp_path):
    path = tmp_path / "agent.toml"
    path.write_text("ports = false\nports_interval = 60\n", encoding="utf-8")
    cfg = load_config(path, env={})
    assert (cfg.ports, cfg.ports_interval) == (False, 60.0)
    assert AgentConfig().ports is True and AgentConfig().ports_interval == 30.0
    for bad in ({"ports_interval": 0}, {"ports_interval": "nan"}):
        with pytest.raises(ValueError):
            AgentConfig.from_dict(bad)
