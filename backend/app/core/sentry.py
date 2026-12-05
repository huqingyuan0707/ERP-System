"""N-06 Sentry 接入：把后端未处理异常上报到 Sentry。

未配置 SENTRY_DSN 或未安装 sentry-sdk 时整体降级为「不启用」，
本地开发与自动化测试完全不受影响；上报内容不包含请求体与用户隐私字段。
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.config import settings
from app.core.context import get_trace_id

logger = logging.getLogger("app.sentry")

# 初始化成功后缓存 sentry_sdk 模块，便于后续上报；为 None 表示未启用
_sentry_module: Any | None = None


def _scrub_request(event: dict[str, Any], _hint: dict[str, Any]) -> dict[str, Any]:
    request = event.get("request")
    if isinstance(request, dict):
        # 只保留方法与不含 query/fragment 的 URL，不依赖 SDK 对隐私字段的默认定义。
        clean = {}
        if isinstance(request.get("method"), str):
            clean["method"] = request["method"]
        if isinstance(request.get("url"), str):
            clean["url"] = request["url"].split("?", 1)[0].split("#", 1)[0]
        event["request"] = clean
    return event


def init_sentry() -> bool:
    """初始化 Sentry，返回是否真正启用。"""
    global _sentry_module
    dsn = (settings.SENTRY_DSN or "").strip()
    if not dsn:
        # 未配置 DSN 属于正常场景（本地开发、测试环境），静默跳过
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.fastapi import FastApiIntegration
        from sentry_sdk.integrations.logging import LoggingIntegration
    except ImportError:
        # 装了 SDK 才有上报能力；缺少依赖时降级并提示安装命令
        logger.warning("已配置 SENTRY_DSN 但未安装 sentry-sdk，异常上报已跳过")
        return False
    sentry_sdk.init(
        dsn=dsn,
        # 环境名与版本号用于在 Sentry 中区分开发、测试与生产实例
        environment=settings.ENVIRONMENT,
        release=settings.APP_VERSION,
        # 采样率：默认只跟踪 10% 的请求性能，避免上报量过大
        traces_sample_rate=settings.SENTRY_TRACES_SAMPLE_RATE,
        # 关闭默认 PII 上报：手机号、请求体等敏感字段不会被采集
        send_default_pii=False,
        include_local_variables=False,
        max_request_body_size="never",
        before_send=_scrub_request,
        before_send_transaction=_scrub_request,
        integrations=[
            FastApiIntegration(),
            LoggingIntegration(level=logging.INFO, event_level=None),
        ],
    )
    _sentry_module = sentry_sdk
    logger.info(
        "Sentry 已启用：environment=%s release=%s",
        settings.ENVIRONMENT,
        settings.APP_VERSION,
    )
    return True


def is_enabled() -> bool:
    """返回 Sentry 是否处于启用状态。"""
    return _sentry_module is not None


def capture_exception(exc: BaseException) -> None:
    """上报一个异常；未启用时静默跳过，绝不影响主流程。"""
    if _sentry_module is None:
        return
    try:
        with _sentry_module.new_scope() as scope:
            if trace_id := get_trace_id():
                scope.set_tag("trace_id", trace_id)
            _sentry_module.capture_exception(exc)
    except Exception:  # noqa: BLE001
        # 上报失败只记日志，不能因为监控问题让业务请求报错
        logger.warning("Sentry 上报异常失败: %s", exc)
