import json
import time

import pytest

from runboard_storage_agent import workers
from runboard_storage_agent.collector.smart import SMART_TIMEOUT_S
from runboard_storage_agent.collector.system import SystemCollector
from runboard_storage_agent.collector.zfs import ZPOOL_TIMEOUT_S
from runboard_storage_agent.commands import CommandResult, command_env, run_command
from runboard_storage_agent.config import AgentConfig
from runboard_storage_agent.workers import Worker

ZPOOL_STATUS = """\
  pool: tank
 state: ONLINE
config:

\tNAME        STATE     READ WRITE CKSUM
\ttank        ONLINE       0     0     0
\t  sdc       ONLINE       0     0     0
"""


def _no_response(report):
    return [e for e in report.errors if e.message == "응답 없음"]


def test_hung_command_does_not_block_the_loop(tree, helpers):
    tree.write("proc/self/mountinfo", "")
    tree.write("proc/diskstats", "")
    runner = helpers.CannedRunner(
        {
            ("zpool", "list"): helpers.ok("tank\tONLINE\n"),
            ("zfs", "list"): helpers.ok("tank\t1\t2\n"),
            ("zpool", "status"): helpers.ok(ZPOOL_STATUS),
        }
    )
    clock = {"t": 50.0}
    collector = SystemCollector(
        AgentConfig(node_name="nas01", interval=0.02, smart=False, containers=False, ports=False),
        proc_root=tree.proc,
        sys_root=tree.sys,
        etc_root=tree.etc,
        runner=runner,
        clock=lambda: clock["t"],
    )
    collector.start()
    try:
        assert helpers.wait_until(lambda: collector.zpool.passes >= 1)
        runner.block = ("zpool", "status")  # 다음 바퀴의 zpool status 가 멈춘다
        assert runner.blocked.wait(5)

        started = time.monotonic()
        report = collector.collect()
        assert time.monotonic() - started < 1.0, "루프는 멈춘 명령을 기다리지 않는다"
        assert _no_response(report) == [], "시간 제한의 3배가 지나기 전에는 오류가 없다"

        clock["t"] += 3 * ZPOOL_TIMEOUT_S + 1
        report = collector.collect()
        assert [(e.scope, e.item, e.code) for e in _no_response(report)] == [
            ("node", "zpool", "ERROR")
        ]
        assert [a.name for a in report.arrays] == ["tank"], "지난 값은 그대로 보낸다"
        assert report.arrays[0].devices == ["sdc"]
    finally:
        runner.release.set()
    try:
        assert helpers.wait_until(lambda: not collector.zpool.hung(clock["t"]))
        assert _no_response(collector.collect()) == []
    finally:
        collector.close()


def test_hung_smartctl_reports_no_response_and_keeps_values(tree, helpers):
    tree.write("proc/self/mountinfo", "")
    tree.write("proc/diskstats", "")
    tree.block_disk("sda", 100)
    passed = json.dumps({"smartctl": {"exit_status": 0}, "smart_status": {"passed": True}})
    runner = helpers.CannedRunner(
        {
            ("smartctl", "--version"): helpers.ok("smartctl 7.4 2023-08-01 r5530"),
            ("smartctl", "-j"): helpers.ok(passed),
        }
    )
    clock = {"t": 0.0}
    collector = SystemCollector(
        AgentConfig(node_name="nas01", smart_interval=0.02, containers=False, ports=False),
        proc_root=tree.proc,
        sys_root=tree.sys,
        etc_root=tree.etc,
        runner=runner,
        clock=lambda: clock["t"],
    )
    collector.start()
    try:
        assert helpers.wait_until(lambda: collector.smart.passes >= 1)
        runner.block = ("smartctl", "-j")
        assert runner.blocked.wait(5)
        clock["t"] += 3 * SMART_TIMEOUT_S + 1
        report = collector.collect()
        assert [(e.scope, e.item, e.code) for e in _no_response(report)] == [
            ("node", "smart", "ERROR")
        ]
        assert report.disks[0].smart_health == "passed", "지난 SMART 값은 그대로"
    finally:
        runner.release.set()
        collector.close()


class _Lingering:
    """죽였는데도 끝나지 않는 프로세스 흉내. polls 번째 poll() 에서 끝난다."""

    def __init__(self, polls):
        self.polls = polls

    def poll(self):
        self.polls -= 1
        return 0 if self.polls <= 0 else None


class _OneCommand(Worker):
    name = "test"

    def __init__(self, result, **kw):
        super().__init__(60, runner=lambda argv, timeout: result, **kw)
        self.result = None

    def run_pass(self):
        self.result = self.run(["x"], 1.0)


def test_lingering_process_keeps_worker_busy_until_it_ends(helpers, monkeypatch):
    monkeypatch.setattr(workers, "LINGER_POLL_S", 0.01)
    proc = _Lingering(polls=50)
    clock = {"t": 0.0}
    worker = _OneCommand(
        CommandResult(timed_out=True, error="시간 초과", lingering=proc), clock=lambda: clock["t"]
    )
    worker.start()
    try:
        assert helpers.wait_until(lambda: proc.polls < 45)
        clock["t"] = 10.0
        assert worker.hung(10.0), "죽지 않은 프로세스가 남아 있는 동안은 명령이 도는 것으로 본다"
        assert helpers.wait_until(lambda: worker.passes == 1)
        assert not worker.hung(10.0)
    finally:
        worker.stop()


def test_lingering_is_not_awaited_outside_the_worker_thread():
    proc = _Lingering(polls=10**9)
    worker = _OneCommand(CommandResult(timed_out=True, lingering=proc))
    started = time.monotonic()
    worker.run_once()  # --once 처럼 루프 스레드에서 직접
    assert time.monotonic() - started < 1.0 and worker.result.timed_out


def test_worker_survives_a_failing_pass(helpers):
    class Boom(Worker):
        name = "boom"

        def run_pass(self):
            raise RuntimeError("boom")

    worker = Boom(0.01)
    worker.start()
    try:
        assert helpers.wait_until(lambda: worker.passes >= 2), "예외가 나도 다음 바퀴를 돈다"
    finally:
        worker.stop()


def test_run_command_output_and_environment():
    result = run_command(["sh", "-c", 'echo out; echo err >&2; printf %s "$LC_ALL" >&2; exit 3'], 5)
    assert (result.returncode, result.stdout, result.stderr) == (3, "out\n", "err\nC")
    assert not result.timed_out and result.first_line() == "err"
    assert "/usr/sbin" in command_env({"PATH": "/usr/bin"})["PATH"].split(":")


def test_run_command_missing_binary():
    result = run_command(["runboard-no-such-command"], 5)
    assert result.missing and result.returncode is None


def test_run_command_kills_on_timeout():
    started = time.monotonic()
    result = run_command(["sleep", "5"], 0.2)
    assert result.timed_out and result.returncode is None and result.error == "시간 초과"
    assert time.monotonic() - started < 2.0


@pytest.mark.parametrize("script", ["sleep 3 & sleep 3"])
def test_kill_wait_is_bounded(script):
    # 죽인 뒤에도 자식(백그라운드 sleep)이 출력 파이프를 잡고 있다. subprocess.run 이면 3초를 기다린다
    started = time.monotonic()
    result = run_command(["sh", "-c", script], 0.2, kill_wait=0.3)
    assert result.timed_out and result.lingering is None, "sh 자신은 죽었다"
    assert time.monotonic() - started < 2.0
