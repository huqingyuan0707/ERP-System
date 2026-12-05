"""N-06 Prometheus HTTP 指标与运行状态。"""

from __future__ import annotations

import asyncio
import os
import re
import threading
import time
from collections.abc import Iterator

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.multiprocess import MultiProcessCollector
from starlette.types import Scope

from app.core.config import settings
from app.db.session import get_pool_status

DEFAULT_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 2.5, 5.0, 10.0)
CELERY_QUEUE_NAME = "celery"
_CELERY_METRICS_TTL = 15.0
_ID_LIKE_PATTERN = re.compile(
    r"^\d+$|^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

_LABELS = ("method", "path", "status")
_REGISTRY = CollectorRegistry()
_requests_total = Counter(
    "http_requests_total", "Total HTTP requests.", _LABELS, registry=_REGISTRY
)
_errors_total = Counter("http_errors_total", "Total HTTP 5xx errors.", _LABELS, registry=_REGISTRY)
_request_duration = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds.",
    _LABELS,
    buckets=DEFAULT_BUCKETS,
    registry=_REGISTRY,
)
_requests_in_flight = Gauge(
    "http_requests_in_flight",
    "Current in-flight HTTP requests.",
    multiprocess_mode="livesum",
    registry=_REGISTRY,
)
_db_pool = Gauge(
    "db_pool_size",
    "Database connection pool gauges by state, summed across live workers.",
    ("state",),
    multiprocess_mode="livesum",
    registry=_REGISTRY,
)

_celery_metrics_cache: dict[str, float] = {}
_celery_metrics_cached_at: float | None = None
_celery_metrics_lock = threading.Lock()


def normalize_path(path: str) -> str:
    """把具体资源路径归一为低基数模板：ID 段统一替换成 {id}。

    没有路由模板可用时（例如 404 请求）走这里，避免把每个订单号
    都变成一个独立的时间序列，造成 Prometheus 标签基数爆炸。
    """
    if not path:
        return "/"
    segments = path.split("/")
    normalized = [
        "{id}" if segment and _ID_LIKE_PATTERN.match(segment) else segment for segment in segments
    ]
    result = "/".join(normalized)
    return result or "/"


def route_template(scope: Scope) -> str:
    """从 ASGI scope 解析路由模板，取不到时退化为归一化后的原始路径。

    FastAPI 在路由匹配成功后会写入 scope["route"]，其 path_format
    形如 /api/v1/purchase/orders/{id}，正是监控需要的低基数标签。
    """
    route = scope.get("route")
    template = getattr(route, "path_format", None)
    if isinstance(template, str) and template:
        return template
    return normalize_path(scope.get("path", ""))


def begin_request() -> None:
    _requests_in_flight.inc()


def end_request() -> None:
    _requests_in_flight.dec()


def record_request(method: str, path: str, status: int, duration: float) -> None:
    labels = (method, path, str(status))
    _requests_total.labels(*labels).inc()
    _request_duration.labels(*labels).observe(duration)
    if status >= 500:
        _errors_total.labels(*labels).inc()


def _celery_queue_depth() -> float | None:
    """读取 Redis 中 Celery 队列的积压长度；不可用时返回 None。"""
    if not settings.REDIS_URL:
        return None
    try:
        import redis

        # 只做一次 LLEN，不做任何写操作；超时设 1 秒避免拖慢抓取
        client = redis.Redis.from_url(
            settings.REDIS_URL,
            socket_timeout=1.0,
            socket_connect_timeout=1.0,
        )
        return float(client.llen(CELERY_QUEUE_NAME))
    except Exception:  # noqa: BLE001
        # Redis 未启动或网络异常时降级为「不暴露该指标」，不影响 /metrics 整体可用
        return None


def _celery_alive_workers() -> float | None:
    """统计在线 Celery worker 数量；不可用时返回 None。"""
    try:
        from app.tasks import celery_app

        # ping 超时 0.5 秒：worker 不在线时快速返回，不拖慢抓取
        replies = celery_app.control.ping(timeout=0.5)
    except Exception:  # noqa: BLE001
        return None
    return float(len(replies or {}))


def collect_celery_metrics() -> dict[str, float]:
    """采集 Celery 队列积压与在线 worker 数，结果缓存 15 秒。"""
    global _celery_metrics_cache, _celery_metrics_cached_at
    now = time.monotonic()
    with _celery_metrics_lock:
        if (
            _celery_metrics_cached_at is not None
            and now - _celery_metrics_cached_at < _CELERY_METRICS_TTL
        ):
            return dict(_celery_metrics_cache)
    metrics: dict[str, float] = {}
    depth = _celery_queue_depth()
    if depth is not None:
        metrics["queue_depth"] = depth
    workers = _celery_alive_workers()
    if workers is not None:
        metrics["workers"] = workers
    with _celery_metrics_lock:
        _celery_metrics_cache = metrics
        _celery_metrics_cached_at = time.monotonic()
    return dict(metrics)


def reset_celery_metrics_cache() -> None:
    """清空 Celery 指标缓存（测试辅助）。"""
    global _celery_metrics_cached_at
    with _celery_metrics_lock:
        _celery_metrics_cache.clear()
        _celery_metrics_cached_at = None


def update_db_pool_metrics() -> None:
    pool = get_pool_status()
    if pool.get("status") == "active":
        for state in ("size", "checked_in", "checked_out", "overflow", "max_overflow"):
            _db_pool.labels(state).set(pool[state])


async def sample_db_pool_metrics() -> None:
    """各 worker 独立更新本地池状态，不在业务请求路径上采样。"""
    while True:
        await asyncio.sleep(5)
        update_db_pool_metrics()


class _SharedMetrics:

    def collect(self) -> Iterator[GaugeMetricFamily]:
        # 应用信息与共享 Redis/Celery 状态只采集一次，不能按 worker 求和。
        app_info = GaugeMetricFamily(
            "app_info",
            "Application build information.",
            labels=(
                "version",
                "environment",
            ),
        )
        app_info.add_metric((settings.APP_VERSION, settings.ENVIRONMENT), 1)
        yield app_info

        celery = collect_celery_metrics()
        depth = GaugeMetricFamily("celery_queue_depth", "Pending Celery tasks.", labels=("queue",))
        if "queue_depth" in celery:
            depth.add_metric((CELERY_QUEUE_NAME,), celery["queue_depth"])
        yield depth

        workers = GaugeMetricFamily("celery_workers", "Live Celery workers.", labels=("state",))
        if "workers" in celery:
            workers.add_metric(("alive",), celery["workers"])
        yield workers


_shared_registry = CollectorRegistry()
_shared_registry.register(_SharedMetrics())


def render_metrics() -> bytes:
    """聚合 Gunicorn 全部 worker；单进程本地开发使用普通注册表。"""
    registry = _REGISTRY
    if "PROMETHEUS_MULTIPROC_DIR" in os.environ:
        registry = CollectorRegistry()
        MultiProcessCollector(registry)
    return generate_latest(registry) + generate_latest(_shared_registry)
