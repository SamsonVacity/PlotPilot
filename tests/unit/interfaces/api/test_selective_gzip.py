"""SelectiveGZipMiddleware 行为测试（纯 ASGI，无需 httpx）"""
import gzip

import pytest

from interfaces.api.middleware.selective_gzip import SelectiveGZipMiddleware, skip_compression

BIG = (b'{"title":"' + b"abc" * 40000 + b'"}')


class _App:
    def __init__(self, body: bytes, content_type: bytes = b"application/json") -> None:
        self.body = body
        self.content_type = content_type
        self.calls = 0

    async def __call__(self, scope, receive, send):
        self.calls += 1
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", self.content_type)],
            }
        )
        await send({"type": "http.response.body", "body": self.body, "more_body": False})


async def _run(mw, path: str, accept_encoding: str = "gzip"):
    messages = []

    async def send(message):
        messages.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    headers = [(b"host", b"test")]
    if accept_encoding:
        headers.append((b"accept-encoding", accept_encoding.encode()))
    scope = {"type": "http", "method": "GET", "path": path, "headers": headers}
    await mw(scope, receive, send)
    return messages


def _header(messages, name: bytes):
    for message in messages:
        if message["type"] == "http.response.start":
            for key, value in message["headers"]:
                if key.lower() == name:
                    return value
    return None


def _body(messages) -> bytes:
    return b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")


@pytest.mark.asyncio
async def test_compresses_large_json_payload():
    app = _App(BIG)
    messages = await _run(SelectiveGZipMiddleware(app), "/api/v1/novels/novel-1/structure")

    assert _header(messages, b"content-encoding") == b"gzip"
    assert gzip.decompress(_body(messages)) == BIG
    assert app.calls == 1


@pytest.mark.asyncio
async def test_stream_endpoints_are_not_compressed():
    app = _App(b'data: {"tick":1}\n\n' * 200, content_type=b"text/event-stream")
    messages = await _run(SelectiveGZipMiddleware(app), "/api/v1/autopilot/novel-1/log-stream")

    assert _header(messages, b"content-encoding") is None
    assert _body(messages).startswith(b"data: ")


@pytest.mark.asyncio
async def test_export_endpoints_are_not_compressed():
    app = _App(BIG)
    messages = await _run(SelectiveGZipMiddleware(app), "/api/v1/novels/novel-1/export")

    assert _header(messages, b"content-encoding") is None
    assert _body(messages) == BIG


@pytest.mark.asyncio
async def test_small_bodies_are_left_alone():
    app = _App(b'{"ok":true}')
    messages = await _run(SelectiveGZipMiddleware(app), "/api/v1/novels/")

    assert _header(messages, b"content-encoding") is None
    assert _body(messages) == b'{"ok":true}'


@pytest.mark.asyncio
async def test_no_compression_when_client_does_not_accept_gzip():
    app = _App(BIG)
    messages = await _run(SelectiveGZipMiddleware(app), "/api/v1/novels/", accept_encoding="identity")

    assert _header(messages, b"content-encoding") is None
    assert _body(messages) == BIG


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/autopilot/novel-1/stream",
        "/api/v1/autopilot/novel-1/log-stream",
        "/api/v1/autopilot/novel-1/chapter-stream",
        "/api/v1/autopilot/novel-1/events",
        "/api/v1/novels/novel-1/export",
        "/api/v1/novels/novel-1/download",
    ],
)
def test_skip_compression_markers(path):
    assert skip_compression(path) is True


def test_normal_api_paths_are_compressible():
    assert skip_compression("/api/v1/novels/") is False
    assert skip_compression("/api/v1/novels/novel-1/knowledge") is False
