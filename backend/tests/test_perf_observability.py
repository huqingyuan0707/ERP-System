"""N-04 性能可观测性测试：trace_id 传播与慢查询日志。"""

import asyncio
import logging

import httpx
import pytest
from sqlalchemy import text

from app.core.config import settings
from app.core.context import TracedFastAPI, TraceIdFilter, get_trace_id, new_trace_id, set_trace_id
from app.core.exceptions import register_exception_handlers
from app.core.slow_query import _summarize, install_slow_query_logging
from app.db.session import engine
from app.main import app


def _request(path: str, headers: dict[str, str] | None = None) -> httpx.Response:
    async def _call() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(path, headers=headers or {})

    return asyncio.run(_call())


def test_health_response_carries_generated_trace_id() -> None:
    response = _request("/api/v1/health")
    assert response.status_code == 200
    trace_id = response.headers.get("X-Trace-Id")
    assert trace_id
    assert len(trace_id) >= 16


def test_incoming_trace_id_is_reused() -> None:
    incoming = "frontend-abc123"
    response = _request("/api/v1/health", {"X-Trace-Id": incoming})
    assert response.headers.get("X-Trace-Id") == incoming


def test_trace_id_context_is_isolated_per_request() -> None:
    assert get_trace_id() is None
    first = _request("/api/v1/health").headers["X-Trace-Id"]
    second = _request("/api/v1/health").headers["X-Trace-Id"]
    assert first != second
    # 请求结束后上下文必须复位，避免串号
    assert get_trace_id() is None


def test_set_trace_id_roundtrip() -> None:
    token = new_trace_id()
    set_trace_id(token)
    assert get_trace_id() == token
    set_trace_id(None)
    assert get_trace_id() is None


@pytest.mark.parametrize("incoming", ["frontend-500-probe", None])
def test_unhandled_500_keeps_one_trace_id(
    incoming: str | None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    probe = TracedFastAPI()
    register_exception_handlers(probe)
    sentry_ids = []
    monkeypatch.setattr(
        "app.core.exceptions.capture_exception", lambda exc: sentry_ids.append(get_trace_id())
    )

    @probe.get("/failure")
    async def fail() -> None:
        raise RuntimeError("synthetic failure")

    async def call() -> httpx.Response:
        transport = httpx.ASGITransport(app=probe, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"X-Trace-Id": incoming} if incoming else {}
            response = await client.get("/failure", headers=headers)
        assert get_trace_id() is None
        return response

    trace_filter = TraceIdFilter()
    caplog.handler.addFilter(trace_filter)
    try:
        response = asyncio.run(call())
    finally:
        caplog.handler.removeFilter(trace_filter)

    assert response.status_code == 500
    trace_id = response.headers["X-Trace-Id"]
    assert trace_id == incoming if incoming else len(trace_id) == 32
    assert [r.trace_id for r in caplog.records if r.name == "app.exception"] == [trace_id]
    assert sentry_ids == [trace_id]


def test_summarize_extracts_operation_and_table() -> None:
    assert _summarize("SELECT * FROM inv_stock WHERE id = ?") == ("SELECT", "inv_stock")
    assert _summarize("UPDATE fin_receivable SET amount = ?") == ("UPDATE", "fin_receivable")
    assert _summarize("INSERT INTO inv_flow (id) VALUES (?)") == ("INSERT", "inv_flow")
    assert _summarize("   ") == ("UNKNOWN", "")


def test_slow_query_logged_when_over_threshold(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """把阈值调到 0ms，任何语句都应被记录，且日志含 trace_id 与耗时。"""
    monkeypatch.setattr(settings, "SLOW_QUERY_THRESHOLD_MS", 0)
    install_slow_query_logging(engine)

    async def _run() -> None:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    with caplog.at_level(logging.WARNING, logger="app.slow_query"):
        asyncio.run(_run())

    records = [r for r in caplog.records if r.name == "app.slow_query"]
    assert records, "超过阈值的语句应写入慢查询日志"
    message = records[0].getMessage()
    assert "slow_query" in message
    assert "elapsed_ms=" in message
    assert "operation=SELECT" in message


def test_slow_query_not_logged_under_threshold(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(settings, "SLOW_QUERY_THRESHOLD_MS", 60_000)
    install_slow_query_logging(engine)

    async def _run() -> None:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    with caplog.at_level(logging.WARNING, logger="app.slow_query"):
        asyncio.run(_run())

    assert not [r for r in caplog.records if r.name == "app.slow_query"]


def test_slow_query_log_never_contains_parameters(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """参数值不得落盘：日志只记录参数个数。"""
    monkeypatch.setattr(settings, "SLOW_QUERY_THRESHOLD_MS", 0)
    install_slow_query_logging(engine)

    async def _run() -> None:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT :secret"), {"secret": "plain-text-secret"})

    with caplog.at_level(logging.WARNING, logger="app.slow_query"):
        asyncio.run(_run())

    records = [r for r in caplog.records if r.name == "app.slow_query"]
    assert records
    assert "plain-text-secret" not in records[0].getMessage()
