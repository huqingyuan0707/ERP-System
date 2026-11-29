"""N-03 全局安全响应头回归。"""

import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from app.core.config import settings
from app.main import app


def _run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


@asynccontextmanager
async def _client(base_url: str = "http://test") -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=base_url
    ) as client:
        yield client


async def _headers(base_url: str = "http://test") -> httpx.Headers:
    async with _client(base_url) as client:
        response = await client.get("/api/v1/health")
    assert response.status_code == 200
    return response.headers


def test_security_headers_present_on_public_endpoint() -> None:
    headers = _run(_headers())
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert "strict-origin-when-cross-origin" in headers["Referrer-Policy"]
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert "camera=()" in headers["Permissions-Policy"]


def test_hsts_only_on_production_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    http_headers = _run(_headers("http://test"))
    assert "Strict-Transport-Security" not in http_headers
    https_headers = _run(_headers("https://test"))
    assert "max-age=31536000" in https_headers["Strict-Transport-Security"]
