"""请求级上下文：trace_id 的生成、传播与日志注入。

trace_id 用于把一次请求的访问日志、慢查询日志和异常日志串起来，便于在
Loki / ELK 中按同一个 ID 检索。实现只依赖标准库 contextvars，不引入第三方依赖。
"""

from __future__ import annotations

import logging
import uuid
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.types import ASGIApp

TRACE_ID_HEADER = "X-Trace-Id"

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


class TraceIdMiddleware(BaseHTTPMiddleware):
    """为每个请求分配 trace_id，并回写到响应头。

    客户端已携带 X-Trace-Id 时沿用（便于网关/前端串联），否则新生成。
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        incoming = request.headers.get(TRACE_ID_HEADER, "").strip()
        trace_id = incoming[:64] if incoming else new_trace_id()
        token = _trace_id.set(trace_id)
        try:
            response = await call_next(request)
        finally:
            _trace_id.reset(token)
        response.headers[TRACE_ID_HEADER] = trace_id
        return response
