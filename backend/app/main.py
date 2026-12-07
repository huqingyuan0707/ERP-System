"""FastAPI 应用入口。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.context import TRACE_ID_HEADER, TracedFastAPI
from app.core.exceptions import register_exception_handlers
from app.core.logging import setup_logging
from app.core.metrics import render_metrics, sample_db_pool_metrics, update_db_pool_metrics
from app.core.middleware.metrics import MetricsMiddleware
from app.core.middleware.security_headers import SecurityHeadersMiddleware
from app.core.sentry import init_sentry
from app.core.simulator import connection_manager
from app.core.slow_query import install_slow_query_logging
from app.db.init_db import init_db
from app.db.session import engine
from app.services.audit import AuditMiddleware
from app.services.simulator import run_simulator


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用启动与关闭流程。"""
    setup_logging()
    # N-06：只有在配置了 SENTRY_DSN 时才初始化 Sentry，未配置直接跳过
    init_sentry()
    install_slow_query_logging(engine)
    await init_db()
    update_db_pool_metrics()
    pool_sampler = asyncio.create_task(sample_db_pool_metrics())
    # 实时数据流：配置开启且非测试环境时，启动即常驻自动跑业务并广播事件；
    # 测试用 ASGITransport 不跑 lifespan，此处显式排除避免 pytest 里自动动数据
    simulator_task: asyncio.Task[None] | None = None
    heartbeat_task: asyncio.Task[None] | None = None
    if settings.SIMULATOR_ENABLED and not settings.TESTING:
        simulator_task = asyncio.create_task(run_simulator())
        heartbeat_task = asyncio.create_task(connection_manager.heartbeat_loop())
    try:
        yield
    finally:
        # 先停模拟器再停心跳，保证关闭期间不再产生新广播
        for task in (simulator_task, heartbeat_task):
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        pool_sampler.cancel()
        with suppress(asyncio.CancelledError):
            await pool_sampler


app = TracedFastAPI(
    title=settings.PROJECT_NAME,
    version=settings.APP_VERSION,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    # 开发环境 Vite 端口可能自动跳变（5173/5174/5175...），放行所有 localhost 端口
    allow_origin_regex=r"http://localhost:\d+",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[TRACE_ID_HEADER],
)

app.add_middleware(AuditMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
# 记录整个业务中间件栈，包括异常请求。
app.add_middleware(MetricsMiddleware)

register_exception_handlers(app)

app.include_router(api_router, prefix=settings.API_V1_PREFIX)


@app.get("/metrics", include_in_schema=False)
def prometheus_metrics() -> Response:
    """Prometheus 指标端点（N-06）：请求量、延迟、错误数、连接池与队列指标。"""
    # Celery 含同步 I/O，使用 FastAPI 线程池而不是阻塞业务事件循环。
    return Response(render_metrics(), headers={"Content-Type": CONTENT_TYPE_LATEST})
