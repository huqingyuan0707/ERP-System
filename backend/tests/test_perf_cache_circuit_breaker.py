"""N-04 Redis 熔断测试：Redis 不可用时不得让每个请求都等满 socket_timeout。

背景：实测 Redis 未启动时每次缓存读写耗时约 2s（socket_timeout），看板接口
一次请求读缓存 3 次即退化到 6s。熔断后冷却期内直接走内存缓存。
"""

import asyncio
import time

import pytest

import app.core.cache as cache_mod
from app.core.cache import cache_get, cache_set, clear_memory_cache, get_or_load


class _FailingRedis:
    """模拟连不上的 Redis：每次操作都抛错，并记录调用次数。"""

    def __init__(self) -> None:
        self.calls = 0

    async def get(self, _key: str):
        self.calls += 1
        raise ConnectionError("connection refused")

    async def set(self, _key: str, _value: str, ex: int = 0):
        self.calls += 1
        raise ConnectionError("connection refused")

    async def delete(self, *_keys: str):
        self.calls += 1
        raise ConnectionError("connection refused")


class _WorkingRedis:
    """模拟正常 Redis。"""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.calls = 0

    async def get(self, key: str):
        self.calls += 1
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int = 0):
        self.calls += 1
        self.store[key] = value

    async def delete(self, *keys: str):
        self.calls += 1
        for key in keys:
            self.store.pop(key, None)


@pytest.fixture(autouse=True)
def _clean() -> None:
    clear_memory_cache()
    cache_mod.reset_redis_circuit()
    yield
    clear_memory_cache()
    cache_mod.reset_redis_circuit()


def _use_redis(client) -> None:
    """把模块内的 Redis 客户端替换为测试替身，并强制认为已初始化。"""
    cache_mod._redis_client = client
    cache_mod._redis_checked = True


def test_circuit_opens_after_repeated_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_mod.settings, "REDIS_URL", "redis://127.0.0.1:6379/0")
    failing = _FailingRedis()
    _use_redis(failing)

    async def _case() -> None:
        # 触发失败次数达到阈值
        for index in range(cache_mod._REDIS_FAILURE_THRESHOLD):
            await cache_get(f"k{index}")
        calls_after_open = failing.calls
        # 熔断已打开：后续调用不应再触碰 Redis
        for index in range(20):
            await cache_get(f"x{index}")
            await cache_set(f"x{index}", "v")
        assert failing.calls == calls_after_open, "熔断期内不应再重试 Redis"

    asyncio.run(_case())
    assert cache_mod._circuit_open()


def test_circuit_open_path_still_serves_from_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_mod.settings, "REDIS_URL", "redis://127.0.0.1:6379/0")
    failing = _FailingRedis()
    _use_redis(failing)

    async def _case() -> None:
        for index in range(cache_mod._REDIS_FAILURE_THRESHOLD):
            await cache_get(f"k{index}")
        # 熔断后写内存缓存并能读回
        await cache_set("mem", "value")
        assert await cache_get("mem") == "value"

    asyncio.run(_case())


def test_circuit_open_path_is_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    """熔断后缓存读写不应再承担 Redis 超时开销。"""
    monkeypatch.setattr(cache_mod.settings, "REDIS_URL", "redis://127.0.0.1:6379/0")
    failing = _FailingRedis()
    _use_redis(failing)

    async def _case() -> None:
        for index in range(cache_mod._REDIS_FAILURE_THRESHOLD):
            await cache_get(f"k{index}")

        started = time.perf_counter()
        for index in range(100):
            await cache_set(f"k{index}", "v")
            await cache_get(f"k{index}")
        elapsed = time.perf_counter() - started
        # 200 次操作若每次都等 2s 超时会是 400s；熔断后应在毫秒级
        assert elapsed < 1.0, f"熔断后缓存操作应很快，实际 {elapsed:.2f}s"

    asyncio.run(_case())


def test_success_resets_failure_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_mod.settings, "REDIS_URL", "redis://127.0.0.1:6379/0")
    working = _WorkingRedis()
    _use_redis(working)

    async def _case() -> None:
        await cache_set("k", "v")
        assert await cache_get("k") == "v"
        assert cache_mod._redis_failures == 0
        assert not cache_mod._circuit_open()

    asyncio.run(_case())


def test_circuit_recovers_after_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    """冷却期过后应重新尝试 Redis，而不是永久降级。"""
    monkeypatch.setattr(cache_mod.settings, "REDIS_URL", "redis://127.0.0.1:6379/0")
    failing = _FailingRedis()
    _use_redis(failing)

    async def _case() -> None:
        for index in range(cache_mod._REDIS_FAILURE_THRESHOLD):
            await cache_get(f"k{index}")
        assert cache_mod._circuit_open()

        # 手动把冷却期拨到已过期
        cache_mod._redis_circuit_open_until = time.monotonic() - 1
        assert not cache_mod._circuit_open()

        calls_before = failing.calls
        await cache_get("after-cooldown")
        assert failing.calls == calls_before + 1, "冷却期后应重新尝试 Redis"

    asyncio.run(_case())


def test_get_or_load_falls_back_to_memory_under_open_circuit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cache_mod.settings, "REDIS_URL", "redis://127.0.0.1:6379/0")
    failing = _FailingRedis()
    _use_redis(failing)
    loads = 0

    async def loader() -> str:
        nonlocal loads
        loads += 1
        return "computed"

    async def _case() -> None:
        assert await get_or_load("k", loader, ttl=60) == "computed"
        # 第二次应命中内存缓存
        assert await get_or_load("k", loader, ttl=60) == "computed"

    asyncio.run(_case())
    assert loads == 1
