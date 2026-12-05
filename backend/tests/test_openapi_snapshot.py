"""OpenAPI schema 快照契约测试（N-05）。

生成 FastAPI 应用的 OpenAPI schema，与仓库内快照文件比对。
接口字段或路由变更时，测试失败并提示更新快照。

更新快照：pytest --snapshot-update tests/test_openapi_snapshot.py
"""

import json
from pathlib import Path

import pytest

from app.main import app


SNAPSHOT_PATH = Path(__file__).resolve().parents[1] / "tests" / "snapshots" / "openapi_schema.json"


def _generate_schema() -> dict:
    """从 FastAPI 应用直接生成 OpenAPI schema（无需启动服务/lifespan）。"""
    return app.openapi()


def _canonical(schema: dict) -> str:
    """规范化 JSON 字符串：排序键、去除空白，确保稳定比对。"""
    return json.dumps(schema, sort_keys=True, ensure_ascii=False, indent=2)


@pytest.fixture(scope="module")
def current_schema() -> dict:
    return _generate_schema()


@pytest.fixture(scope="module")
def snapshot_schema() -> dict | None:
    if not SNAPSHOT_PATH.exists():
        return None
    return json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))


def test_openapi_schema_snapshot(current_schema: dict, snapshot_schema: dict | None) -> None:
    """OpenAPI schema 与快照一致；无快照时自动创建并跳过。"""
    if snapshot_schema is None:
        SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT_PATH.write_text(_canonical(current_schema), encoding="utf-8")
        pytest.skip("首次运行，已创建快照；请提交 tests/snapshots/openapi_schema.json")


    actual = _canonical(current_schema)
    expected = _canonical(snapshot_schema)
    assert actual == expected, (
        f"OpenAPI schema 与快照不一致。\n"
        f"如有意变更接口，请更新快照：\n"
        f"  pytest --snapshot-update tests/test_openapi_snapshot.py\n"
        f"快照路径：{SNAPSHOT_PATH}"
    )


def test_openapi_schema_has_paths(current_schema: dict) -> None:
    """schema 必须包含 paths 且非空。"""
    assert current_schema.get("paths"), "OpenAPI schema 缺少 paths"
    assert len(current_schema["paths"]) > 0, "OpenAPI schema paths 为空"


def test_openapi_schema_has_components(current_schema: dict) -> None:
    """schema 必须包含 components.schemas。"""
    components = current_schema.get("components", {})
    assert components.get("schemas"), "OpenAPI schema 缺少 components.schemas"


def test_openapi_schema_auth_paths(current_schema: dict) -> None:
    """认证相关路径必须存在。"""
    paths = current_schema["paths"]
    assert "/api/v1/auth/login" in paths or "/auth/login" in paths, "缺少登录路径"
    assert "/api/v1/auth/refresh" in paths or "/auth/refresh" in paths, "缺少刷新路径"
