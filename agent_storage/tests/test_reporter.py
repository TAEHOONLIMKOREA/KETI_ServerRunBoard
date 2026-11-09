import httpx

from runboard_storage_agent import __version__
from runboard_storage_agent.collector.fake import FakeCollector
from runboard_storage_agent.reporter import REPORT_PATH, Reporter


def _report():
    return FakeCollector("nas01", clock=lambda: 1_760_600_000.0).collect()


def test_sends_bearer_token_and_json_to_the_storage_path():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization")
        seen["ua"] = request.headers.get("user-agent")
        seen["ctype"] = request.headers.get("content-type")
        seen["body"] = request.read()
        return httpx.Response(204)

    reporter = Reporter("http://srv/", "tok-1", transport=httpx.MockTransport(handler))
    assert reporter.ready()
    assert reporter.send(_report()) is True
    assert seen["path"] == REPORT_PATH == "/api/v1/storage/report"
    assert seen["auth"] == "Bearer tok-1"
    assert seen["ua"] == f"runboard-storage-agent/{__version__}"
    assert seen["ctype"] == "application/json"
    assert b'"name":"nas01"' in seen["body"]


def test_backoff_grows_then_resets():
    calls = {"n": 0}
    clock = {"now": 100.0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 3:
            raise httpx.ConnectError("refused")
        return httpx.Response(204)

    reporter = Reporter(
        "http://srv", "t", transport=httpx.MockTransport(handler), clock=lambda: clock["now"]
    )
    backoffs = []
    for _ in range(3):
        assert reporter.send(_report()) is False
        backoffs.append(reporter.backoff)
    assert backoffs == [2.0, 4.0, 8.0]
    assert not reporter.ready(107.9) and reporter.ready(108.0), "마지막 실패 + 8초 뒤부터"
    assert reporter.send(_report()) is True
    assert reporter.failures == 0 and reporter.backoff == 0.0 and reporter.ready(0.0)


def test_backoff_caps_at_max():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    reporter = Reporter("http://srv", "t", transport=httpx.MockTransport(handler))
    for _ in range(12):
        reporter.send(_report())
    assert reporter.backoff == 60.0


def test_auth_failure_is_reported_as_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "bad token"})

    reporter = Reporter("http://srv", "t", transport=httpx.MockTransport(handler))
    assert reporter.send(_report()) is False
    assert reporter.failures == 1
