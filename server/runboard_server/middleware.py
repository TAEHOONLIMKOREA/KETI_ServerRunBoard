"""순수 ASGI 미들웨어: 보안 헤더와 요청 본문 크기 제한.

BaseHTTPMiddleware 를 쓰지 않는다. scope 종류를 직접 보고 http 만 다룬다 (websocket 은 그대로 통과).
"""

from __future__ import annotations

import json

_REPORT_PATHS = frozenset({"/api/v1/report", "/api/v1/storage/report"})
_REPORT_MAX = 2 * 1024 * 1024  # 보고 본문 2 MiB
_DEFAULT_MAX = 64 * 1024  # 나머지 64 KiB
_TOO_LARGE = json.dumps({"detail": "요청 본문이 너무 크다"}, ensure_ascii=False).encode("utf-8")


class SecurityHeadersMiddleware:
    """모든 HTTP 응답에 X-Frame-Options·CSP frame-ancestors 를 붙인다 (클릭재킹 방지)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers.append((b"x-frame-options", b"DENY"))
                headers.append((b"content-security-policy", b"frame-ancestors 'none'"))
            await send(message)

        await self.app(scope, receive, send_wrapper)


class BodyLimitMiddleware:
    """본문이 한도를 넘으면 413. /report·/storage/report 는 2 MiB, 나머지는 64 KiB.

    Content-Length 를 먼저 보고, 없으면(청크 전송) 흘러오는 바이트를 세어 한도 안에서 모은 뒤 앱에 넘긴다.
    이 앱의 본문은 모두 작은 JSON 이라 모아도 무방하다.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = _REPORT_MAX if scope.get("path") in _REPORT_PATHS else _DEFAULT_MAX
        declared = _content_length(scope)
        if declared is not None and declared > limit:
            await _reject(send)
            return
        body = bytearray()
        over = False
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break  # http.disconnect
            body += message.get("body", b"")
            if len(body) > limit:
                over = True
                break
            if not message.get("more_body", False):
                break
        if over:
            await _reject(send)
            return
        await self.app(scope, _replay(bytes(body), receive), send)


def _content_length(scope) -> int | None:
    for name, value in scope.get("headers", []):
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


def _replay(body: bytes, receive):
    """모아 둔 본문을 한 번 돌려주고, 그 뒤는 원래 receive 로 넘긴다."""
    sent = False

    async def wrapped():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return wrapped


async def _reject(send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": _TOO_LARGE})
