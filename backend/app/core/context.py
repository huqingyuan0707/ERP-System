"""请求级上下文：trace_id 的生成、传播与日志注入。

trace_id 用于把一次请求的访问日志、慢查询日志和异常日志串起来，便于在
Loki / ELK 中按同一个 ID 检索。实现只依赖标准库 contextvars，不引入第三方依赖。
"""

from __future__ import annotations

import logging
import re
import uuid
from contextvars import ContextVar

from fastapi import FastAPI
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

TRACE_ID_HEADER = "X-Trace-Id"
_SAFE_TRACE_ID = re.compile(r"[A-Za-z0-9._:-]{1,64}")

_trace_id: ContextVar[str | None] = ContextVar("trace_id", default=None)


def get_trace_id() -> str | None:
    """返回当前请求的 trace_id；非请求上下文（启动、Celery）返回 None。"""
    return _trace_id.get()


def set_trace_id(trace_id: str | None) -> None:
    """显式设置 trace_id，供 Celery 任务等非 HTTP 场景复用。"""
    _trace_id.set(trace_id)


def new_trace_id() -> str:
    return uuid.uuid4().hex


class TraceIdFilter(logging.Filter):
    """把当前上下文的 trace_id 注入 LogRecord，供 StructuredFormatter 读取。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = get_trace_id() or "-"
        return True


class TraceIdMiddleware:
    """为每个请求分配 trace_id，并回写到响应头。

    客户端已携带 X-Trace-Id 时沿用（便于网关/前端串联），否则新生成。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get(TRACE_ID_HEADER, "").strip()[:64]
        trace_id = incoming if _SAFE_TRACE_ID.fullmatch(incoming) else new_trace_id()

        async def send_with_trace_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[TRACE_ID_HEADER] = trace_id
            await send(message)

        token = _trace_id.set(trace_id)
        try:
            await self.app(scope, receive, send_with_trace_id)
        finally:
            _trace_id.reset(token)


class TracedFastAPI(FastAPI):

    def build_middleware_stack(self) -> ASGIApp:
        # 必须包在 Starlette 的 ServerErrorMiddleware 外面，才能覆盖兜底 500。
        return TraceIdMiddleware(super().build_middleware_stack())
