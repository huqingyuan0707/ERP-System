"""FastAPI 应用入口。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.context import TraceIdMiddleware
from app.core.exceptions import register_exception_handlers
from app.core.logging import setup_logging
from app.core.middleware.security_headers import SecurityHeadersMiddleware
from app.core.slow_query import install_slow_query_logging
from app.db.init_db import init_db
from app.db.session import engine
from app.services.audit import AuditMiddleware


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    setup_logging()
    install_slow_query_logging(engine)
    await init_db()
    yield


app = FastAPI(
    title=settings.PROJECT_NAME,
    version="1.0.0",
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
)

app.add_middleware(AuditMiddleware)
# trace_id 需在审计中间件之外，保证审计与慢查询日志都能拿到同一个 ID
app.add_middleware(TraceIdMiddleware)
# 最后注册 → 最外层，确保异常响应也带安全头
app.add_middleware(SecurityHeadersMiddleware)
register_exception_handlers(app)

app.include_router(api_router, prefix=settings.API_V1_PREFIX)
