"""I-03 库存调拨：inv_transfer 补齐 total_qty 调拨总数量列

Revision ID: e5a7c1d9b4f2
Revises: c4f8b2d6a1e3
Create Date: 2026-12-06 10:00:00.000000

背景：调拨 Service（create/update/_to_out_list）一直按列读写 total_qty，
但模型与迁移漏建该列，导致确认接口之外新建调拨单直接 TypeError。
本迁移补列并用明细汇总回填历史单据，保证列表页总数量口径正确。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e5a7c1d9b4f2"
down_revision: str | None = "c4f8b2d6a1e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    columns = {col["name"] for col in inspector.get_columns("inv_transfer")}
    if "total_qty" not in columns:
        # 先带 server_default 建非空列，兼容存量行
        op.add_column(
            "inv_transfer",
            sa.Column(
                "total_qty", sa.Numeric(18, 4), nullable=False, server_default="0"
            ),
        )
    # 回填历史单据：总数量 = 未删除明细 qty 之和
    conn.execute(
        sa.text(
            "UPDATE inv_transfer t SET total_qty = COALESCE(("
            " SELECT SUM(i.qty) FROM inv_transfer_item i"
            "   WHERE i.transfer_id = t.id AND i.is_deleted = FALSE), 0)"
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    columns = {col["name"] for col in inspector.get_columns("inv_transfer")}
    if "total_qty" in columns:
        op.drop_column("inv_transfer", "total_qty")
