"""N-06 监控指标测试：/metrics 端点输出 Prometheus 格式，指标采集与 Sentry 接入可用。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import types
from pathlib import Path

import httpx
from fastapi import FastAPI
from prometheus_client.parser import text_string_to_metric_families

from app.core import sentry as sentry_module
from app.core.config import settings
from app.core.metrics import (
    normalize_path,
    record_request,
    render_metrics,
    route_template,
)
from app.core.middleware.metrics import MetricsMiddleware
from app.main import app


def _samples(name: str, payload: str | None = None):
    if payload is None:
        payload = render_metrics().decode()
    return [
        sample
        for family in text_string_to_metric_families(payload)
        for sample in family.samples
        if sample.name == name
    ]


def _request_count(metric: str, path: str, status: str) -> float:
    return next(
        (
            sample.value
            for sample in _samples(metric)
            if sample.labels
            == {
                "method": "GET",
                "path": path,
                "status": status,
            }
        ),
        0.0,
    )


def test_render_metrics_returns_prometheus_format() -> None:
    assert _samples("app_info")[0].labels["environment"] == settings.ENVIRONMENT
    assert len(_samples("app_info")) == 1
    assert _samples("http_requests_in_flight")[0].value == 0


def test_db_pool_is_omitted_with_null_pool() -> None:
    from app.core.metrics import update_db_pool_metrics

    update_db_pool_metrics()
    assert _samples("db_pool_size") == []


def test_record_request_increments_counter() -> None:
    before = _request_count("http_requests_total", "/test", "200")
    record_request("GET", "/test", 200, 0.01)
    assert _request_count("http_requests_total", "/test", "200") == before + 1


def test_record_request_counts_errors() -> None:
    before = _request_count("http_errors_total", "/test", "500")
    record_request("GET", "/test", 500, 0.01)
    assert _request_count("http_errors_total", "/test", "500") == before + 1


def test_record_request_4xx_not_counted_as_error() -> None:
    record_request("GET", "/test", 404, 0.01)
    assert not any(s.labels["status"] == "404" for s in _samples("http_errors_total"))


def test_histogram_buckets_are_cumulative() -> None:
    record_request("GET", "/n06-histogram", 200, 0.03)
    record_request("GET", "/n06-histogram", 200, 2.01)
    buckets = {
        sample.labels["le"]: sample.value
        for sample in _samples("http_request_duration_seconds_bucket")
        if sample.labels["path"] == "/n06-histogram"
    }
    assert buckets["0.025"] == 0
    assert buckets["2.0"] == 1
    assert buckets["+Inf"] == 2
    assert list(buckets.values()) == sorted(buckets.values())


def test_four_worker_metrics_and_dead_worker_cleanup(tmp_path: Path) -> None:
    env = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(tmp_path), "REDIS_URL": ""}
    writer = """
import os
from app.core.metrics import begin_request, record_request
record_request('GET', '/four-workers', 503, 2.1)
begin_request()
print(os.getpid())
"""
    reader = """
import sys
from prometheus_client.multiprocess import mark_process_dead
from app.core.metrics import render_metrics
if len(sys.argv) > 1:
    mark_process_dead(int(sys.argv[1]))
sys.stdout.buffer.write(render_metrics())
"""
    processes = []
    try:
        for _ in range(4):
            processes.append(
                subprocess.Popen(
                    [sys.executable, "-c", writer],
                    env=env,
                    text=True,
                    stdout=subprocess.PIPE,
                )
            )
        pids = []
        for process in processes:
            stdout, _ = process.communicate(timeout=120)
            assert process.returncode == 0
            pids.append(stdout.strip())
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
    assert len(set(pids)) == 4

    def read(*args: str) -> str:
        return subprocess.check_output([sys.executable, "-c", reader, *args], env=env).decode()

    for payload, in_flight in ((read(), 4), (read(pids[0]), 3)):
        assert _samples("http_requests_total", payload)[0].value == 4
        assert _samples("http_errors_total", payload)[0].value == 4
        assert _samples("http_request_duration_seconds_count", payload)[0].value == 4
        assert _samples("http_requests_in_flight", payload)[0].value == in_flight
        assert _samples("app_info", payload)[0].value == 1


def test_normalize_path_replaces_id_segments() -> None:
    """资源 ID 段被归一为 {id}，避免标签基数爆炸。"""
    assert normalize_path("/api/v1/purchase/orders/1024") == "/api/v1/purchase/orders/{id}"
    assert (
        normalize_path("/api/v1/purchase/orders/8f2c1d3e-1111-2222-3333-444455556666")
        == "/api/v1/purchase/orders/{id}"
    )
    # 非 ID 段保持原样，保证不同接口仍是不同时间序列
    assert normalize_path("/api/v1/purchase/orders") == "/api/v1/purchase/orders"


def test_route_template_prefers_route_path_format() -> None:
    """路由匹配成功时使用 FastAPI 的 path_format 作为标签。"""

    class _Route:
        path_format = "/api/v1/purchase/orders/{order_id}"

    scope = {"path": "/api/v1/purchase/orders/1024", "route": _Route()}
    assert route_template(scope) == "/api/v1/purchase/orders/{order_id}"


def test_route_template_falls_back_to_normalized_path() -> None:
    """没有路由模板时（404 等）退化为归一化后的原始路径。"""
    scope = {"path": "/api/v1/purchase/orders/1024"}
    assert route_template(scope) == "/api/v1/purchase/orders/{id}"


def test_inflight_gauge_returns_to_zero() -> None:
    """在途请求数在请求结束后回到 0。"""
    assert _samples("http_requests_in_flight")[0].value == 0


def test_celery_metrics_degrade_without_redis() -> None:
    """未配置 Redis 时 Celery 指标降级为不输出，/metrics 仍然可用。"""
    output = render_metrics().decode()
    # 采集不应抛异常，指标文本依然完整
    assert "# TYPE celery_queue_depth gauge" in output
    assert _samples("celery_queue_depth", output) == []


def test_metrics_middleware_records_route_template() -> None:
    """中间件按路由模板记录指标，而不是按带 ID 的原始路径。"""
    probe = FastAPI()
    probe.add_middleware(MetricsMiddleware)

    @probe.get("/probe/{item_id}")
    async def read_item(item_id: int) -> dict[str, int]:
        """探针接口：返回固定数据，用于验证指标标签。"""
        return {"id": item_id}

    async def _request() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=probe), base_url="http://test"
        ) as client:
            return await client.get("/probe/42")

    response = asyncio.run(_request())
    assert response.status_code == 200
    assert _request_count("http_requests_total", "/probe/{item_id}", "200") >= 1
    # 原始带 ID 的路径不应成为独立标签
    assert _request_count("http_requests_total", "/probe/42", "200") == 0


def test_metrics_endpoint_returns_prometheus_payload() -> None:
    """/metrics 返回 Prometheus 文本并带上正确的 Content-Type。"""

    async def _request() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.get("/metrics")

    response = asyncio.run(_request())
    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    assert "http_requests_total" in response.text


def test_metrics_endpoint_does_not_count_itself() -> None:
    """指标端点自身不计入请求量，避免抓取动作污染统计。"""

    async def _request() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.get("/metrics")

    response = asyncio.run(_request())
    assert not any(s.labels["path"] == "/metrics" for s in _samples("http_requests_total"))
    assert _samples("http_requests_in_flight", response.text)[0].value == 0


def test_init_sentry_disabled_without_dsn(monkeypatch) -> None:
    """未配置 DSN 时 Sentry 不启用，且不抛异常。"""
    monkeypatch.setattr(sentry_module.settings, "SENTRY_DSN", "")
    monkeypatch.setattr(sentry_module, "_sentry_module", None)
    assert sentry_module.init_sentry() is False
    assert sentry_module.is_enabled() is False


def test_init_sentry_enabled_with_dsn(monkeypatch) -> None:
    """配置 DSN 后初始化 Sentry，且不采集用户隐私字段。"""
    captured: dict[str, object] = {}

    def _fake_init(**kwargs: object) -> None:
        """模拟 sentry_sdk.init：记录调用参数以便断言。"""
        captured.update(kwargs)

    stub = types.ModuleType("sentry_sdk")
    stub.init = _fake_init  # type: ignore[attr-defined]
    stub.set_tag = lambda *args, **kwargs: None  # type: ignore[attr-defined]
    stub.capture_exception = lambda *args, **kwargs: None  # type: ignore[attr-defined]

    integrations = types.ModuleType("sentry_sdk.integrations")
    fastapi_module = types.ModuleType("sentry_sdk.integrations.fastapi")
    fastapi_module.FastApiIntegration = lambda: object()  # type: ignore[attr-defined]
    logging_module = types.ModuleType("sentry_sdk.integrations.logging")
    logging_module.LoggingIntegration = lambda **kwargs: object()  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "sentry_sdk", stub)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations", integrations)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations.fastapi", fastapi_module)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations.logging", logging_module)
    monkeypatch.setattr(sentry_module.settings, "SENTRY_DSN", "https://key@example.invalid/1")
    monkeypatch.setattr(sentry_module, "_sentry_module", None)

    assert sentry_module.init_sentry() is True
    assert sentry_module.is_enabled() is True
    # 不上报用户隐私信息，是 N-06 的硬性验收项
    assert captured["send_default_pii"] is False
    assert captured["include_local_variables"] is False
    assert captured["release"] == sentry_module.settings.APP_VERSION
    assert captured["environment"] == sentry_module.settings.ENVIRONMENT


def test_capture_exception_is_safe_when_disabled(monkeypatch) -> None:
    """未启用 Sentry 时上报调用是空操作，不会影响主流程。"""
    monkeypatch.setattr(sentry_module, "_sentry_module", None)
    sentry_module.capture_exception(RuntimeError("boom"))


def test_sentry_request_scrubber_drops_raw_request_data() -> None:
    event = {
        "request": {
            "url": "/erp?token=synthetic-n06#fragment",
            "method": "POST",
            "headers": {"Authorization": "synthetic-n06"},
            "data": "password=synthetic-n06",
            "query_string": "token=synthetic-n06",
            "cookies": "sid=synthetic-n06",
        },
        "tags": {"trace_id": "probe-id"},
    }
    assert sentry_module._scrub_request(event, {}) == {
        "request": {"method": "POST", "url": "/erp"},
        "tags": {"trace_id": "probe-id"},
    }
