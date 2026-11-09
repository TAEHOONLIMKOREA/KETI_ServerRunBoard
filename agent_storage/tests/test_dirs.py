import os

from runboard_storage_agent.collector import dirs as dirs_module
from runboard_storage_agent.collector.dirs import (
    MAX_DIRS,
    DuWorker,
    du_command,
    expand_dir_paths,
    parse_du,
)
from runboard_storage_agent.commands import CommandResult


def test_du_command():
    assert du_command("/data/a b") == [
        "nice",
        "-n19",
        "ionice",
        "-c3",
        "du",
        "-sx",
        "-B1",
        "--",
        "/data/a b",
    ]


def test_parse_du_outcomes(helpers):
    ok = helpers.ok("123456789\t/data/projects\n")
    assert parse_du(ok) == (123456789, None)
    partial = helpers.ok(
        "110592\t/data/home\n",
        returncode=1,
        stderr="du: cannot read directory '/data/home/x': Permission denied\ndu: another\n",
    )
    assert parse_du(partial) == (
        110592,
        "du: cannot read directory '/data/home/x': Permission denied",
    ), "종료 코드 1 이어도 숫자는 쓴다"
    nothing = helpers.ok(
        "", returncode=1, stderr="du: cannot access '/nope': No such file or directory\n"
    )
    assert parse_du(nothing) == (None, "du: cannot access '/nope': No such file or directory")
    assert parse_du(helpers.ok("", returncode=1)) == (None, "du 가 크기를 내지 않았다")
    assert parse_du(CommandResult(timed_out=True, error="시간 초과")) == (None, "시간 초과")
    assert parse_du(CommandResult(missing=True, error="명령이 없다: nice")) == (
        None,
        "명령이 없다: nice",
    )
    long = helpers.ok("", returncode=1, stderr="x" * 500)
    assert len(parse_du(long)[1]) == 200


def test_glob_expands_to_real_directories_only(tmp_path):
    for name in ("b", "a", "c"):
        (tmp_path / "data" / name).mkdir(parents=True)
    (tmp_path / "data" / "file.txt").write_text("x")
    os.symlink(tmp_path / "data" / "a", tmp_path / "data" / "link")
    base = str(tmp_path / "data")
    paths, too_long, cut = expand_dir_paths([f"{base}/*", f"{base}/a", f"{base}/missing"])
    assert paths == [f"{base}/a", f"{base}/b", f"{base}/c", f"{base}/missing"], (
        "glob 은 실제 디렉터리만, glob 이 아닌 경로는 그대로"
    )
    assert (too_long, cut) == ([], [])


def test_long_paths_skipped_and_count_capped(tmp_path):
    long_dir = tmp_path / ("d" * 250)
    long_dir.mkdir()
    many = tmp_path / "many"
    for i in range(MAX_DIRS + 5):
        (many / f"{i:04d}").mkdir(parents=True)
    paths, too_long, cut = expand_dir_paths([str(long_dir), f"{many}/*"])
    assert too_long == [str(long_dir)]
    assert len(paths) == MAX_DIRS and cut == [(f"{many}/*", MAX_DIRS + 5, MAX_DIRS)]
    assert paths == sorted(paths)


def test_literal_paths_go_before_globs(tmp_path, monkeypatch):
    """glob 이 많이 펼쳐져도 직접 적은 경로는 빠지지 않는다. 설정에서 뒤에 적었어도."""
    monkeypatch.setattr(dirs_module, "MAX_DIRS", 4)
    for name in ("u1", "u2", "u3", "u4", "u5"):
        (tmp_path / "home" / name).mkdir(parents=True)
    (tmp_path / "srv" / "shared").mkdir(parents=True)
    home, shared = f"{tmp_path}/home", f"{tmp_path}/srv/shared"
    paths, _, cut = expand_dir_paths([f"{home}/*", shared, f"{home}/u5", shared])
    assert paths == [f"{home}/u1", f"{home}/u2", f"{home}/u5", shared], (
        "직접 적은 경로가 먼저, 남은 자리는 glob 을 정렬한 앞쪽부터"
    )
    assert cut == [(f"{home}/*", 5, 3)], "u5 는 직접 적어서 들어갔다"


def test_cut_glob_is_named_in_the_limit_error(tmp_path, helpers, monkeypatch):
    monkeypatch.setattr(dirs_module, "MAX_DIRS", 3)
    for name in ("a", "b", "c", "d"):
        (tmp_path / "data" / name).mkdir(parents=True)
    (tmp_path / "srv").mkdir()
    data, srv = f"{tmp_path}/data", f"{tmp_path}/srv"
    runner = helpers.CannedRunner({("nice",): helpers.ok("1\t.\n")})
    worker = DuWorker([f"{data}/*", srv], period=21600, runner=runner)
    worker.run_pass()
    assert [d["path"] for d in worker.snapshot.dirs] == [f"{data}/a", f"{data}/b", srv]
    assert [(e.scope, e.item, e.code, e.message) for e in worker.snapshot.errors] == [
        ("node", "limit", "NOT_SUPPORTED", f"{data}/*: 4개 중 2개만 잰다")
    ]


def test_glob_listed_twice_gives_one_limit_error(tmp_path, helpers, monkeypatch):
    monkeypatch.setattr(dirs_module, "MAX_DIRS", 2)
    for name in ("a", "b", "c"):
        (tmp_path / "data" / name).mkdir(parents=True)
    data = f"{tmp_path}/data"
    runner = helpers.CannedRunner({("nice",): helpers.ok("1\t.\n")})
    worker = DuWorker([f"{data}/*", f"{data}/*"], period=21600, runner=runner)
    worker.run_pass()
    assert [d["path"] for d in worker.snapshot.dirs] == [f"{data}/a", f"{data}/b"]
    assert [e.message for e in worker.snapshot.errors] == [f"{data}/*: 3개 중 2개만 잰다"], (
        "같은 glob 을 두 번 적어도 limit 오류는 하나"
    )


def test_worker_measures_one_at_a_time(tmp_path, helpers):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "f").write_text("x")
    a, b, f = (str(tmp_path / n) for n in "abf")
    runner = helpers.CannedRunner(
        {
            ("nice", "-n19", "ionice", "-c3", "du", "-sx", "-B1", "--", a): helpers.ok(
                f"4096\t{a}\n"
            ),
            ("nice", "-n19", "ionice", "-c3", "du", "-sx", "-B1", "--", b): CommandResult(
                timed_out=True, error="시간 초과"
            ),
        }
    )
    worker = DuWorker(
        [a, b, f, str(tmp_path / "gone")], period=21600, runner=runner, wall_clock=lambda: 5.0
    )
    worker.run_pass()
    dirs = {d["path"]: d for d in worker.snapshot.dirs}
    assert dirs[a] == {"path": a, "used_bytes": 4096, "measured_ts": 5.0, "error": None}
    assert dirs[b]["used_bytes"] is None and dirs[b]["error"] == "시간 초과"
    assert dirs[f]["error"] == "디렉터리가 아니다"
    assert dirs[str(tmp_path / "gone")]["error"] == "없는 경로다"
    assert [c[-1] for c in runner.calls] == [a, b], "디렉터리가 아니면 du 를 돌리지 않는다"
    assert worker.snapshot.errors == (), "du 의 문제는 보고의 errors 에 넣지 않는다"


def test_hung_du_marks_the_current_path(tmp_path, helpers):
    (tmp_path / "a").mkdir()
    a = str(tmp_path / "a")
    runner = helpers.CannedRunner({("nice",): helpers.ok(f"1\t{a}\n")})
    runner.block = ("nice",)
    now = {"t": 100.0}
    worker = DuWorker([a], period=21600, runner=runner, clock=lambda: now["t"])
    worker.start()
    try:
        assert runner.blocked.wait(5)
        assert helpers.wait_until(lambda: worker.snapshot.dirs != ())
        assert worker.current(100.0).dirs[0]["error"] is None
        now["t"] = 100.0 + 3 * 1800 + 1
        assert worker.current(now["t"]).dirs[0]["error"] == "응답 없음"
    finally:
        runner.release.set()
        worker.stop()
    assert helpers.wait_until(lambda: worker.passes == 1)
    assert worker.current(now["t"]).dirs[0]["used_bytes"] == 1
