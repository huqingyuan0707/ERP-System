"""I-03/I-04/I-05 库存调拨、盘点、预警：补齐按钮权限与呆滞天数配置

Revision ID: d3f7a9c1e5b8
Revises: b7d2e9f4a6c1
Create Date: 2026-11-28 12:00:00.000000

变更内容（纯数据，无表结构变更）：
  1. sys_config 新增 inventory.alert.stale_days = "90"（呆滞预警天数，可配置）；
  2. 补齐 inv:transfer:add/edit/confirm、inv:check:add/edit/confirm、
     inv:alert:handle 按钮权限（挂到各自菜单下）并授权所有租户的 admin 角色。

inv_transfer / inv_check / inv_alert 表结构已在基线迁移建好，无需再动。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "d3f7a9c1e5b8"
down_revision: str | None = "b7d2e9f4a6c1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 参数配置：(键, 值, 说明)
_CONFIGS: list[tuple[str, str, str]] = [
    ("inventory.alert.stale_days", "90", "库存呆滞预警天数"),
]

# (按钮名称, 权限码, 父菜单权限码, 排序)
_BUTTONS: list[tuple[str, str, str, int]] = [
    ("新增库存调拨", "inv:transfer:add", "inv:transfer:list", 1),
    ("修改库存调拨", "inv:transfer:edit", "inv:transfer:list", 2),
    ("确认库存调拨", "inv:transfer:confirm", "inv:transfer:list", 3),
    ("新增库存盘点", "inv:check:add", "inv:check:list", 1),
    ("修改库存盘点", "inv:check:edit", "inv:check:list", 2),
    ("确认库存盘点", "inv:check:confirm", "inv:check:list", 3),
    ("处理库存预警", "inv:alert:handle", "inv:alert:list", 1),
]


def _perm_exists(conn: sa.Connection, perm_code: str) -> bool:
    """判断权限码是否已存在，避免重复插入。"""
    return (
        conn.execute(
            sa.text("SELECT 1 FROM sys_permission WHERE perm_code = :code"),
            {"code": perm_code},
        ).first()
        is not None
    )


def _config_exists(conn: sa.Connection, key: str) -> bool:
    """判断参数键是否已存在，避免重复插入。"""
    return (
        conn.execute(
            sa.text("SELECT 1 FROM sys_config WHERE key = :key"),
            {"key": key},
        ).first()
        is not None
    )


def _grant(conn: sa.Connection, perm_code: str) -> None:
    """把权限码授予所有 admin 角色（角色按租户隔离，不能只取一个）。"""
    conn.execute(
        sa.text(
            "INSERT INTO sys_role_permission (role_id, permission_id)"
            " SELECT r.id, p.id FROM sys_role r, sys_permission p"
            " WHERE r.code = 'admin' AND p.perm_code = :code"
            " AND NOT EXISTS (SELECT 1 FROM sys_role_permission rp"
            "   WHERE rp.role_id = r.id AND rp.permission_id = p.id)"
        ),
        {"code": perm_code},
    )


def upgrade() -> None:
    conn = op.get_bind()

    # 1. 呆滞预警天数：默认 90 天
    for key, value, name in _CONFIGS:
        if not _config_exists(conn, key):
            conn.execute(
                sa.text(
                    "INSERT INTO sys_config (key, value, name, is_deleted)"
                    " VALUES (:key, :v, :name, false)"
                ),
                {"key": key, "v": value, "name": name},
            )

    # 2. 按钮权限：先补齐权限项，再授予 admin
    for button_name, perm_code, parent_code, sort in _BUTTONS:
        if not _perm_exists(conn, perm_code):
            conn.execute(
                sa.text(
                    "INSERT INTO sys_permission (name, type, perm_code, parent_id, sort)"
                    " VALUES (:name, 3, :code,"
                    " (SELECT id FROM sys_permission WHERE perm_code = :parent), :sort)"
                ),
                {
                    "name": button_name,
                    "code": perm_code,
                    "parent": parent_code,
                    "sort": sort,
                },
            )
        _grant(conn, perm_code)


def downgrade() -> None:
    conn = op.get_bind()

    # 反向：先撤销授权并删除权限项，再删除参数配置
    for _, perm_code, _, _ in _BUTTONS:
        conn.execute(
            sa.text(
                "DELETE FROM sys_role_permission WHERE permission_id IN"
                " (SELECT id FROM sys_permission WHERE perm_code = :code)"
            ),
            {"code": perm_code},
        )
        conn.execute(
            sa.text("DELETE FROM sys_permission WHERE perm_code = :code"),
            {"code": perm_code},
        )

    for key, _, _ in _CONFIGS:
        conn.execute(sa.text("DELETE FROM sys_config WHERE key = :key"), {"key": key})
