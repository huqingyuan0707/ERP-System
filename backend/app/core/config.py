import logging
import os
import re
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

_INSECURE_PRODUCTION_SECRETS = {
    "change_me",
    "change-me",
    "changeme",
    "dev-secret",
    "dev-secret-key",
    "development-secret",
    "development-secret-key",
    "development-only-secret-key",
    "development-secret-key-change-me",
    "isolated-test-secret-not-for-deployment",
    "secret",
    "secret-key",
    "test-secret",
    "test-secret-key",
    "your-secret-key",
}


class Settings(BaseSettings):
    """全局配置，可通过环境变量或 backend/.env 覆盖。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    PROJECT_NAME: str = "企业ERP系统"
    API_V1_PREFIX: str = "/api/v1"
    ENVIRONMENT: Literal["development", "test", "production"] = "development"

    # 默认值仅用于开发；production 会在启动前拒绝占位值和不安全配置。
    DATABASE_URL: str = "postgresql+asyncpg://erp:change_me@127.0.0.1:5432/erp"

    SECRET_KEY: str = "change_me"
    INITIAL_ADMIN_PASSWORD: str | None = None
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 120
    REFRESH_TOKEN_EXPIRE_MINUTES: int = 10080
    JWT_ALGORITHM: str = "HS256"

    BACKEND_CORS_ORIGINS: list[str] = ["http://localhost:5173"]

    REDIS_URL: str | None = None

    LOG_LEVEL: str = "INFO"

    # 慢查询日志（N-04）：执行耗时超过阈值的 SQL 记 WARNING，参数不落盘
    SLOW_QUERY_LOG_ENABLED: bool = True
    SLOW_QUERY_THRESHOLD_MS: int = 1000

    # 应用版本号：用于 /metrics 的 app_info 标签与 Sentry 的 release 标识
    APP_VERSION: str = "1.0.0"

    # N-06 监控：Sentry 异常上报。DSN 留空表示不启用，不影响应用启动
    SENTRY_DSN: str | None = None
    # 性能采样率：只跟踪该比例的请求，控制上报量
    SENTRY_TRACES_SAMPLE_RATE: float = 0.1

    # 实时数据流模拟器：True 时后端启动即常驻自动跑业务（演示数据流动用），生产可关闭
    SIMULATOR_ENABLED: bool = True
    # 模拟器每轮间隔（秒），运行时会夹到下限 2 秒防止压库
    SIMULATOR_INTERVAL_SECONDS: int = 5

    # None 时按环境推导：production 开启 Secure Cookie，开发/测试关闭
    COOKIE_SECURE: bool | None = None

    DEBUG: bool | None = None

    # 测试环境开关：为 True 时数据库连接池使用 NullPool
    # （测试每个用例独立事件循环，池化连接跨循环复用会报 'NoneType' object has no attribute 'send'）
    TESTING: bool = False

    @model_validator(mode="after")
    def validate_environment_security(self) -> "Settings":
        """Set safe defaults and reject deployment placeholders in production."""
        if self.DEBUG is None:
            self.DEBUG = self.ENVIRONMENT == "development" and not self.TESTING
        if self.COOKIE_SECURE is None:
            self.COOKIE_SECURE = self.ENVIRONMENT == "production"

        if self.ENVIRONMENT != "production":
            return self

        secret = self.SECRET_KEY.strip()
        if len(secret) < 32 or secret.lower() in _INSECURE_PRODUCTION_SECRETS:
            raise ValueError(
                "生产环境 SECRET_KEY 必须是至少 32 个字符的强随机值，不能使用空值、"
                "change_me 或常见开发密钥"
            )

        database_url = self.DATABASE_URL.strip()
        if (
            not database_url
            or "change_me" in database_url.lower()
            or database_url.lower().startswith("sqlite")
        ):
            raise ValueError(
                "生产环境 DATABASE_URL 必须使用非空的非 SQLite 连接串，且不能包含 change_me"
            )

        admin_password = self.INITIAL_ADMIN_PASSWORD or ""
        if (
            len(admin_password) < 8
            or re.search(r"[A-Za-z]", admin_password) is None
            or re.search(r"\d", admin_password) is None
        ):
            raise ValueError(
                "生产环境 INITIAL_ADMIN_PASSWORD 必须显式配置，且至少 8 位并同时包含字母和数字"
            )

        return self


# 测试只使用显式环境配置，不读取开发机的 .env。
settings = (
    Settings(_env_file=None) if os.getenv("TESTING", "").lower() in {"1", "true"} else Settings()
)

if not settings.REDIS_URL:
    logger.warning("REDIS_URL not configured; using in-process fallback cache")
