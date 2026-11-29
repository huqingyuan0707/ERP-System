"""F-05 费用管理：补齐按钮权限与 expense_type 字典种子。

Revision ID: b7e1c9a3d5f2
Revises: d3f7a9c1e5b8
Create Date: 2026-11-29 12:00:00.000000

纯数据迁移：
  - fin:expense:add/edit/delete 按钮挂到费用管理菜单并授权 admin；
  - sys_dict_type=expense_type 与常用费用类型字典项。
fin_expense 表结构与 billno.fin_expense 规则已在既有迁移建好。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7e1c9a3d5f2"
down_revision: str | None = "d3f7a9c1e5b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BUTTONS: list[tuple[str, str, str, int]] = [
    ("新增费用", "fin:expense:add", "fin:expense:list", 1),
    ("修改费用", "fin:expense:edit", "fin:expense:list", 2),
    ("删除费用", "fin:expense:delete", "fin:expense:list", 3),
]

_DICT_ITEMS: list[tuple[str, str, int]] = [
    ("办公费", "office", 1),
    ("差旅费", "travel", 2),
    ("交通费", "transport", 3),
    ("招待费", "entertainment", 4),
    ("通讯费", "communication", 5),
    ("其他", "other", 6),
]


def _exists(conn: sa.Connection, sql: str, params: dict[str, object]) -> bool:
    return conn.execute(sa.text(sql), params).first() is not None


def _grant(conn: sa.Connection, perm_code: str) -> None:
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

    for button_name, perm_code, parent_code, sort in _BUTTONS:
        if not _exists(
            conn,
            "SELECT 1 FROM sys_permission WHERE perm_code = :code",
            {"code": perm_code},
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO sys_permission (name, type, perm_code, parent_id, sort)"
                    " VALUES (:name, 3, :code,"
                    " (SELECT id FROM sys_permission WHERE perm_code = :parent), :sort)"
                ),
                {"name": button_name, "code": perm_code, "parent": parent_code, "sort": sort},
            )
        _grant(conn, perm_code)

    if not _exists(
        conn,
        "SELECT 1 FROM sys_dict_type WHERE code = 'expense_type'",
        {},
    ):
        conn.execute(
            sa.text(
                "INSERT INTO sys_dict_type (code, name, status, version, is_deleted)"
                " VALUES ('expense_type', '费用类型', 1, 1, false)"
            )
        )
    for label, value, sort in _DICT_ITEMS:
        if not _exists(
            conn,
            "SELECT 1 FROM sys_dict_item WHERE type_code = 'expense_type' AND value = :v",
            {"v": value},
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO sys_dict_item (type_code, label, value, sort, status, is_deleted)"
                    " VALUES ('expense_type', :label, :v, :sort, 1, false)"
                ),
                {"label": label, "v": value, "sort": sort},
            )


def downgrade() -> None:
    conn = op.get_bind()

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

    conn.execute(sa.text("DELETE FROM sys_dict_item WHERE type_code = 'expense_type'"))
    conn.execute(sa.text("DELETE FROM sys_dict_type WHERE code = 'expense_type'"))
