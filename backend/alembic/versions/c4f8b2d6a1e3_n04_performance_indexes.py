"""N-04 性能：为大表补齐列表分页与报表所需的复合索引

Revision ID: c4f8b2d6a1e3
Revises: b7e1c9a3d5f2
Create Date: 2026-12-05 14:30:00.000000

背景（N-04「性能与兼容」验收：10 万条库存流水、1 万商品/订单下 P95 <2s）：
现有索引均以业务外键（goods_id / warehouse_id / customer_id / supplier_id /
source_no）打头，无法支撑「仅租户 + 软删过滤后按时间或单号倒序分页」这一
列表默认路径，大数据量下会退化为全表扫描 + 排序。本次只新增索引，不改列、
不改约束、不动任何业务数据，回滚安全。

新增索引：
  inv_stock_flow  idx_flow_tenant_time / idx_flow_tenant_wh_time
                  / idx_flow_tenant_goods_time
  inv_stock       idx_inv_stock_tenant_alive / idx_inv_stock_tenant_wh
                  / idx_inv_stock_tenant_goods（部分索引）
  pur_order       idx_pur_order_tenant_alive / idx_pur_order_tenant_status_date（部分索引）
  sal_order       idx_sal_order_tenant_alive / idx_sal_order_tenant_status_date（部分索引）
  fin_receivable  idx_receivable_tenant_alive / idx_receivable_tenant_due（部分索引）
  fin_payable     idx_payable_tenant_alive / idx_payable_tenant_due（部分索引）
  sys_oper_log    idx_oper_log_created / idx_oper_log_tenant_created / idx_oper_log_user_created
  sys_login_log   idx_login_log_created / idx_login_log_username_created
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "c4f8b2d6a1e3"
down_revision: str | None = "b7e1c9a3d5f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (索引名, 表名, 列, 是否部分索引)。部分索引只覆盖未软删的行，减小索引体积。
_INDEXES: list[tuple[str, str, list[str], bool]] = [
    ("idx_flow_tenant_time", "inv_stock_flow", ["tenant_id", "biz_time", "id"], False),
    ("idx_flow_tenant_wh_time", "inv_stock_flow", ["tenant_id", "warehouse_id", "biz_time"], False),
    ("idx_flow_tenant_goods_time", "inv_stock_flow", ["tenant_id", "goods_id", "biz_time"], False),
    ("idx_inv_stock_tenant_alive", "inv_stock", ["tenant_id", "id"], True),
    ("idx_inv_stock_tenant_wh", "inv_stock", ["tenant_id", "warehouse_id"], True),
    ("idx_inv_stock_tenant_goods", "inv_stock", ["tenant_id", "goods_id"], True),
    ("idx_pur_order_tenant_alive", "pur_order", ["tenant_id", "order_no", "id"], True),
    ("idx_pur_order_tenant_status_date", "pur_order", ["tenant_id", "status", "order_date"], True),
    ("idx_sal_order_tenant_alive", "sal_order", ["tenant_id", "order_no", "id"], True),
    ("idx_sal_order_tenant_status_date", "sal_order", ["tenant_id", "status", "order_date"], True),
    ("idx_receivable_tenant_alive", "fin_receivable", ["tenant_id", "bill_date", "id"], True),
    ("idx_receivable_tenant_due", "fin_receivable", ["tenant_id", "due_date"], True),
    ("idx_payable_tenant_alive", "fin_payable", ["tenant_id", "bill_date", "id"], True),
    ("idx_payable_tenant_due", "fin_payable", ["tenant_id", "due_date"], True),
    ("idx_oper_log_created", "sys_oper_log", ["created_at", "id"], False),
    ("idx_oper_log_tenant_created", "sys_oper_log", ["tenant_id", "created_at", "id"], False),
    ("idx_oper_log_user_created", "sys_oper_log", ["user_id", "created_at", "id"], False),
    ("idx_login_log_created", "sys_login_log", ["created_at", "id"], False),
    ("idx_login_log_username_created", "sys_login_log", ["username", "created_at"], False),
]


def _index_exists(conn: sa.Connection, index_name: str) -> bool:
    """按方言判断索引是否已存在，重复执行迁移时保持幂等。"""
    if conn.dialect.name == "postgresql":
        sql = "SELECT 1 FROM pg_indexes WHERE indexname = :name"
    else:
        sql = "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = :name"
    return conn.execute(sa.text(sql), {"name": index_name}).first() is not None


def upgrade() -> None:
    conn = op.get_bind()
    for name, table, columns, partial in _INDEXES:
        if _index_exists(conn, name):
            continue
        kwargs: dict[str, object] = {}
        if partial:
            if conn.dialect.name == "postgresql":
                kwargs["postgresql_where"] = sa.text("is_deleted = false")
            else:
                kwargs["sqlite_where"] = sa.text("is_deleted = 0")
        op.create_index(name, table, columns, unique=False, **kwargs)


def downgrade() -> None:
    conn = op.get_bind()
    for name, table, _columns, _partial in _INDEXES:
        if not _index_exists(conn, name):
            continue
        op.drop_index(name, table_name=table)
