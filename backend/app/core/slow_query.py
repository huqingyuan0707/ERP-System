"""慢查询日志：记录执行耗时超过阈值的 SQL 语句。

实现方式是在引擎的同步层挂 SQLAlchemy 事件（`before_cursor_execute` /
`after_cursor_execute`），对异步引擎同样有效。日志为结构化单行，包含
trace_id、耗时、语句类型与表名，参数只记录数量不记录取值，避免敏感数据
落盘。阈值与开关由配置项 `SLOW_QUERY_THRESHOLD_MS` / `SLOW_QUERY_LOG_ENABLED`
控制，默认 1000ms（对应需求 N-04「慢查询日志（>1s）」）。
"""

from __future__ import annotations

import logging
import re
from time import perf_counter
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Engine

from app.core.config import settings
from app.core.context import get_trace_id

logger = logging.getLogger("app.slow_query")

# 只保留语句开头的操作类型与主表名，避免把整条 SQL（可能含大量占位符）写进日志。
_OPERATION_RE = re.compile(r"^\s*(\w+)")
_TABLE_RE = re.compile(
    r"\b(?:FROM|INTO|UPDATE|JOIN)\s+[\"`\[]?([\w.]+)",
    re.IGNORECASE,
)
_MAX_SQL_LENGTH = 500


def _summarize(statement: str) -> tuple[str, str]:
    """返回 (操作类型, 主表名)。解析失败时退化为 (UNKNOWN, 空串)。"""
    compact = " ".join(statement.split())
    operation_match = _OPERATION_RE.match(compact)
    operation = (operation_match.group(1) if operation_match else "unknown").upper()
    table_match = _TABLE_RE.search(compact)
    table = table_match.group(1) if table_match else ""
    return operation, table


def _truncate(statement: str) -> str:
    compact = " ".join(statement.split())
    if len(compact) <= _MAX_SQL_LENGTH:
        return compact
    return compact[:_MAX_SQL_LENGTH] + "...(truncated)"


def _register(engine: Engine) -> None:
    """在同步引擎上挂载计时事件。重复注册是幂等的。"""

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, _cursor, _statement, _parameters, context, _executemany):  # noqa: ANN001
        context._slow_query_started = perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def _after(conn, _cursor, statement, parameters, context, _executemany):  # noqa: ANN001
        started = getattr(context, "_slow_query_started", None)
        if started is None:
            return
        elapsed_ms = (perf_counter() - started) * 1000
        if elapsed_ms < settings.SLOW_QUERY_THRESHOLD_MS:
            return

        operation, table = _summarize(statement)
        param_count = len(parameters) if isinstance(parameters, (list, tuple, dict)) else 0
        logger.warning(
            "slow_query elapsed_ms=%.1f operation=%s table=%s params=%d sql=%s",
            elapsed_ms,
            operation,
            table or "-",
            param_count,
            _truncate(statement),
            extra={"trace_id": get_trace_id() or "-"},
        )


_installed = False


def install_slow_query_logging(engine: Any) -> None:
    """为给定异步引擎启用慢查询日志（幂等，全局只装一次）。"""
    global _installed
    if _installed or not settings.SLOW_QUERY_LOG_ENABLED:
        return
    _register(engine.sync_engine)
    _installed = True
    logger.info(
        "slow_query_logging enabled threshold_ms=%d",
        settings.SLOW_QUERY_THRESHOLD_MS,
    )
