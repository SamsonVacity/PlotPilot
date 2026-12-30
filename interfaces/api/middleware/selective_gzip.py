"""按需 gzip —— 压缩体积大的 JSON 响应，但放行 SSE 流与导出下载。

写作页一次性要拉结构树、知识库、章节列表，裸传可以到 30MB 以上（结构树
12.7MB、knowledge 10MB、chapters 4MB），在公网链路上表现为「一直转圈」。

Starlette 1.10 的 ``GZipMiddleware`` 已经按 content-type 排除了
``text/event-stream`` 和各类二进制；这里再加一层路径闸门作为第二道保险，
避免以后出现以 ``text/plain`` 等类型输出的流式端点被压缩、卡住界面。
"""
from __future__ import annotations

from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

# 流式 / 导出端点：压缩要么破坏增量语义，要么白费 CPU（文件本身已是压缩格式）
_STREAM_MARKERS = ("stream", "/events", "/export", "/download", "/sse")


def skip_compression(path: str) -> bool:
    """判断该路径是否应跳过压缩。"""
    lowered = (path or "").lower()
    return any(marker in lowered for marker in _STREAM_MARKERS)


class SelectiveGZipMiddleware:
    """只对非流式响应启用 gzip。"""

    def __init__(self, app: ASGIApp, *, minimum_size: int = 1024, compresslevel: int = 5) -> None:
        self.app = app
        self._gzip = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or skip_compression(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        await self._gzip(scope, receive, send)
