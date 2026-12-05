"""N-04 索引回归测试：防止列表分页所需的复合索引被后续改动误删。

不连接数据库，只校验模型元数据；迁移脚本与模型保持一致由 alembic check 之外的
人工评审保证，这里覆盖「模型上必须存在这些索引」这一侧。
"""

import app.models  # noqa: F401  确保全部模型已注册到 Base.metadata
from app.db.base import Base

# 表名 -> 必须存在的索引名（对应 N-04 验收：10 万流水 / 1 万商品订单下 P95 <2s）
_REQUIRED_INDEXES: dict[str, set[str]] = {
    "inv_stock_flow": {
        "idx_flow_tenant_time",
        "idx_flow_tenant_wh_time",
        "idx_flow_tenant_goods_time",
    },
    "inv_stock": {
        "idx_inv_stock_tenant_alive",
        "idx_inv_stock_tenant_wh",
        "idx_inv_stock_tenant_goods",
    },
    "pur_order": {"idx_pur_order_tenant_alive", "idx_pur_order_tenant_status_date"},
    "sal_order": {"idx_sal_order_tenant_alive", "idx_sal_order_tenant_status_date"},
    "fin_receivable": {"idx_receivable_tenant_alive", "idx_receivable_tenant_due"},
    "fin_payable": {"idx_payable_tenant_alive", "idx_payable_tenant_due"},
    "sys_oper_log": {
        "idx_oper_log_created",
        "idx_oper_log_tenant_created",
        "idx_oper_log_user_created",
    },
    "sys_login_log": {"idx_login_log_created", "idx_login_log_username_created"},
}


def test_required_indexes_exist_on_models() -> None:
    missing: list[str] = []
    for table_name, expected in _REQUIRED_INDEXES.items():
        table = Base.metadata.tables[table_name]
        actual = {index.name for index in table.indexes}
        for name in expected:
            if name not in actual:
                missing.append(f"{table_name}.{name}")
    assert not missing, f"缺失性能索引：{missing}"


def test_tenant_leading_indexes_lead_with_tenant_id() -> None:
    """租户/操作人/时间列必须打头，否则单租户数据量下选择性不足。

    日志表没有软删与业务外键组合，按 created_at、tenant_id 或 user_id 打头均可。
    """
    allowed_leading = {"tenant_id", "created_at", "username", "user_id"}
    for table_name, expected in _REQUIRED_INDEXES.items():
        table = Base.metadata.tables[table_name]
        for index in table.indexes:
            if index.name not in expected:
                continue
            first_column = list(index.columns)[0]
            assert first_column.name in allowed_leading, (
                f"{table_name}.{index.name} 首列应在 {sorted(allowed_leading)} 中，"
                f"实际为 {first_column.name}"
            )


def test_soft_delete_partial_indexes_are_partial() -> None:
    """带 is_deleted 条件的部分索引必须在两个方言下都声明 WHERE，否则迁移会漏条件。"""
    partial_names = {
        "idx_inv_stock_tenant_alive",
        "idx_inv_stock_tenant_wh",
        "idx_inv_stock_tenant_goods",
        "idx_pur_order_tenant_alive",
        "idx_pur_order_tenant_status_date",
        "idx_sal_order_tenant_alive",
        "idx_sal_order_tenant_status_date",
        "idx_receivable_tenant_alive",
        "idx_receivable_tenant_due",
        "idx_payable_tenant_alive",
        "idx_payable_tenant_due",
    }
    checked = 0
    for table in Base.metadata.tables.values():
        for index in table.indexes:
            if index.name not in partial_names:
                continue
            checked += 1
            assert index.dialect_options["sqlite"]["where"] is not None, index.name
            assert index.dialect_options["postgresql"]["where"] is not None, index.name
    assert checked == len(partial_names)
