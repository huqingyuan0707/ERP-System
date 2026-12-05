"""N-04 缓存单飞测试：并发未命中时只回源一次，避免看板聚合被缓存击穿。"""

import asyncio

import pytest

from app.core.cache import clear_memory_cache, get_or_load


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    clear_memory_cache()


def test_get_or_load_calls_loader_once_on_cold_cache() -> None:
    calls = 0

    async def loader() -> str:
        nonlocal calls
        calls += 1
        return "value"

    async def _case() -> None:
        assert await get_or_load("k1", loader, ttl=60) == "value"
        # 第二次直接命中缓存，不再回源
        assert await get_or_load("k1", loader, ttl=60) == "value"

    asyncio.run(_case())
    assert calls == 1


def test_get_or_load_collapses_concurrent_misses() -> None:
    """50 个并发未命中只应触发一次回源。"""
    calls = 0

    async def loader() -> str:
        nonlocal calls
        calls += 1
        # 模拟重聚合查询耗时，让并发请求真正重叠
        await asyncio.sleep(0.05)
        return "heavy"

    async def _case() -> None:
        results = await asyncio.gather(*(get_or_load("k2", loader, ttl=60) for _ in range(50)))
        assert all(item == "heavy" for item in results)

    asyncio.run(_case())
    assert calls == 1, f"并发未命中应只回源一次，实际 {calls} 次"


def test_get_or_load_isolates_different_keys() -> None:
    calls: dict[str, int] = {"a": 0, "b": 0}

    def make_loader(key: str):
        async def loader() -> str:
            calls[key] += 1
            await asyncio.sleep(0.02)
            return f"value-{key}"

        return loader

    async def _case() -> None:
        results = await asyncio.gather(
            get_or_load("a", make_loader("a"), ttl=60),
            get_or_load("b", make_loader("b"), ttl=60),
        )
        assert results == ["value-a", "value-b"]

    asyncio.run(_case())
    assert calls == {"a": 1, "b": 1}


def test_get_or_load_releases_lock_after_loader_error() -> None:
    """回源抛错后锁必须释放，否则该 key 会永久卡死。"""
    attempts = 0

    async def failing() -> str:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("boom")

    async def ok() -> str:
        return "recovered"

    async def _case() -> None:
        with pytest.raises(RuntimeError):
            await get_or_load("k3", failing, ttl=60)
        # 锁已释放，后续请求可以正常回源
        assert await get_or_load("k3", ok, ttl=60) == "recovered"

    asyncio.run(_case())
    assert attempts == 1
