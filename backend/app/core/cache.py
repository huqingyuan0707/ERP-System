"""轻量缓存：配置 REDIS_URL 时使用 Redis，否则退化为进程内 TTL 缓存。

字典按 ``dict:{type_code}``、参数按 ``cfg:{key}`` 分键；维护更新后调用
``cache_delete``/``cache_delete_prefix`` 失效对应键。

N-04：新增进程内单飞（single-flight）锁，避免缓存过期瞬间大量并发请求
同时回源执行同一条重聚合查询（缓存击穿）。锁只在进程内生效，跨进程仍靠
Redis 缓存本身与 TTL 兜底。
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.core.config import settings

logger = logging.getLogger("app.cache")

DEFAULT_TTL = 300

# 进程内缓存：key -> (过期时间戳, 值)
_memory_store: dict[str, tuple[float, str]] = {}

# 单飞锁：key -> asyncio.Lock，用于合并同一 key 的并发回源请求
_inflight: dict[str, asyncio.Lock] = {}

_redis_client: Any = None
_redis_checked = False

# Redis 熔断：连续失败达到阈值后，在冷却期内直接走内存缓存，不再每次重试。
# 不加熔断时 Redis 不可用会让每次缓存读写都等满 socket_timeout（默认 2s），
# 看板这类一次请求多次读缓存的接口会被放大成数秒延迟（N-04 实测 6s）。
_REDIS_FAILURE_THRESHOLD = 2
_REDIS_COOLDOWN_SECONDS = 30.0
_redis_failures = 0
_redis_circuit_open_until = 0.0


def _circuit_open() -> bool:
    return time.monotonic() < _redis_circuit_open_until


def _record_redis_success() -> None:
    global _redis_failures, _redis_circuit_open_until
    _redis_failures = 0
    _redis_circuit_open_until = 0.0


def _record_redis_failure(exc: Exception, action: str) -> None:
    """累计失败次数，达到阈值则打开熔断器并记录一次告警日志。"""
    global _redis_failures, _redis_circuit_open_until
    _redis_failures += 1
    if _redis_failures == _REDIS_FAILURE_THRESHOLD:
        _redis_circuit_open_until = time.monotonic() + _REDIS_COOLDOWN_SECONDS
        logger.warning(
            "Redis 连续失败 %d 次，熔断 %.0f 秒，期间使用内存缓存（%s 失败：%s）",
            _redis_failures,
            _REDIS_COOLDOWN_SECONDS,
            action,
            exc,
        )
    elif _redis_failures < _REDIS_FAILURE_THRESHOLD:
        logger.warning("Redis %s失败，退化为内存缓存: %s", action, exc)


def reset_redis_circuit() -> None:
    """重置熔断状态（测试辅助）。"""
    global _redis_failures, _redis_circuit_open_until, _redis_client, _redis_checked
    _redis_failures = 0
    _redis_circuit_open_until = 0.0
    _redis_client = None
    _redis_checked = False


async def _get_redis() -> Any | None:
    """懒加载 Redis 客户端；未配置、熔断中或连接失败时返回 None（退化为内存缓存）。"""
    global _redis_client, _redis_checked
    if not settings.REDIS_URL:
        return None
    if _circuit_open():
        return None
    if not _redis_checked:
        _redis_checked = True
        try:
            from redis.asyncio import Redis

            _redis_client = Redis.from_url(
                settings.REDIS_URL, socket_timeout=2, decode_responses=True
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis 初始化失败，使用内存缓存: %s", exc)
            _redis_client = None
    return _redis_client


async def cache_get(key: str) -> str | None:
    """读取缓存值，未命中返回 None。"""
    client = await _get_redis()
    if client is not None:
        try:
            value = await client.get(key)
            _record_redis_success()
            return str(value) if value is not None else None
        except Exception as exc:  # noqa: BLE001
            _record_redis_failure(exc, "读取")
    entry = _memory_store.get(key)
    if entry is None:
        return None
    expires_at, value = entry
    if expires_at < time.monotonic():
        _memory_store.pop(key, None)
        return None
    return value


async def cache_set(key: str, value: str, ttl: int = DEFAULT_TTL) -> None:
    """写入缓存值（带 TTL 秒）。"""
    client = await _get_redis()
    if client is not None:
        try:
            await client.set(key, value, ex=ttl)
            _record_redis_success()
            return
        except Exception as exc:  # noqa: BLE001
            _record_redis_failure(exc, "写入")
    _memory_store[key] = (time.monotonic() + ttl, value)


async def cache_delete(*keys: str) -> None:
    """按精确键删除缓存。"""
    client = await _get_redis()
    if client is not None:
        try:
            await client.delete(*keys)
            _record_redis_success()
        except Exception as exc:  # noqa: BLE001
            _record_redis_failure(exc, "删除")
    for key in keys:
        _memory_store.pop(key, None)


async def cache_delete_prefix(prefix: str) -> None:
    """按前缀删除缓存（如字典类型变更时失效该类型全部键）。"""
    client = await _get_redis()
    if client is not None:
        try:
            keys = [key async for key in client.scan_iter(match=f"{prefix}*")]
            if keys:
                await client.delete(*keys)
            _record_redis_success()
        except Exception as exc:  # noqa: BLE001
            _record_redis_failure(exc, "前缀删除")
    for key in [k for k in _memory_store if k.startswith(prefix)]:
        _memory_store.pop(key, None)


def clear_memory_cache() -> None:
    """清空进程内缓存（测试辅助）。"""
    _memory_store.clear()
    _inflight.clear()


async def get_or_load(
    key: str,
    loader: Callable[[], Awaitable[str]],
    ttl: int = DEFAULT_TTL,
) -> str:
    """读缓存；未命中时回源，且同一 key 的并发回源合并为一次。

    看板聚合这类重查询在缓存过期瞬间会被几十个并发请求同时击穿，
    这里用进程内 asyncio.Lock 让后续请求等待首个请求写完缓存后直接命中。
    """
    hit = await cache_get(key)
    if hit is not None:
        return hit

    lock = _inflight.setdefault(key, asyncio.Lock())
    try:
        async with lock:
            # 拿到锁后再读一次：可能已被前一个持锁请求填充
            hit = await cache_get(key)
            if hit is not None:
                return hit
            value = await loader()
            await cache_set(key, value, ttl=ttl)
            return value
    finally:
        _inflight.pop(key, None)
