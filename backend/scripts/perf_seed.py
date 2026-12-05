"""N-04 压测造数：生成 10 万库存流水、1 万商品与 1 万销售/采购订单。

只用于性能验收，不参与业务；所有数据都带固定前缀 `PERF`，便于压测后清理
（见 --cleanup）。默认写入 DATABASE_URL 指向的库，**不要在生产库执行**。

用法：

    # 造数（幂等：已存在 PERF 数据时先清理再重建）
    python scripts/perf_seed.py --flows 100000 --goods 10000 --orders 10000

    # 只清理
    python scripts/perf_seed.py --cleanup

验收对应：N-04「10 万条库存流水、1 万商品/订单数据下，列表/报表仍满足指标」。
"""

from __future__ import annotations

import argparse
import asyncio
import random
import sys
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

# 允许直接从 backend 目录或仓库根执行
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, func, select  # noqa: E402

from app.db.session import AsyncSessionLocal  # noqa: E402
from app.models.base_data import (  # noqa: E402
    BdCustomer,
    BdGoods,
    BdSupplier,
    BdUnit,
    BdWarehouse,
)
from app.models.finance import FinPayable, FinReceivable  # noqa: E402
from app.models.inventory import InvStock, InvStockFlow  # noqa: E402
from app.models.pur import PurOrder, PurOrderItem  # noqa: E402
from app.models.sal import SalOrder, SalOrderItem  # noqa: E402

TENANT_ID = 1
PREFIX = "PERF"
BATCH_SIZE = 5000
BASE_DATE = date(2026, 1, 1)
FLOW_TYPES = ["purchase_in", "sale_out", "transfer_in", "transfer_out", "check_gain"]


async def _cleanup(session) -> None:  # noqa: ANN001
    """按外键从子表到主表的顺序删除全部 PERF 数据。"""
    like = f"{PREFIX}%"
    order_ids = list(
        (await session.execute(select(SalOrder.id).where(SalOrder.order_no.like(like)))).scalars()
    )
    pur_ids = list(
        (await session.execute(select(PurOrder.id).where(PurOrder.order_no.like(like)))).scalars()
    )
    goods_ids = list(
        (await session.execute(select(BdGoods.id).where(BdGoods.code.like(like)))).scalars()
    )
    if order_ids:
        await session.execute(delete(SalOrderItem).where(SalOrderItem.order_id.in_(order_ids)))
        await session.execute(delete(SalOrder).where(SalOrder.id.in_(order_ids)))
    if pur_ids:
        await session.execute(delete(PurOrderItem).where(PurOrderItem.order_id.in_(pur_ids)))
        await session.execute(delete(PurOrder).where(PurOrder.id.in_(pur_ids)))
    await session.execute(delete(FinReceivable).where(FinReceivable.source_no.like(like)))
    await session.execute(delete(FinPayable).where(FinPayable.source_no.like(like)))
    await session.execute(delete(InvStockFlow).where(InvStockFlow.source_no.like(like)))
    if goods_ids:
        await session.execute(delete(InvStock).where(InvStock.goods_id.in_(goods_ids)))
        await session.execute(delete(BdGoods).where(BdGoods.id.in_(goods_ids)))
    await session.execute(delete(BdCustomer).where(BdCustomer.code.like(like)))
    await session.execute(delete(BdSupplier).where(BdSupplier.code.like(like)))
    await session.execute(delete(BdWarehouse).where(BdWarehouse.code.like(like)))
    await session.execute(delete(BdUnit).where(BdUnit.name.like(like)))
    await session.commit()


async def _ensure_base(session) -> dict[str, int]:  # noqa: ANN001
    """准备压测所需的仓库、单位、供应商、客户，返回各自 id。"""
    warehouse = BdWarehouse(
        tenant_id=TENANT_ID, code=f"{PREFIX}WH1", name=f"{PREFIX}主仓", status=1
    )
    warehouse2 = BdWarehouse(
        tenant_id=TENANT_ID, code=f"{PREFIX}WH2", name=f"{PREFIX}次仓", status=1
    )
    unit = BdUnit(tenant_id=TENANT_ID, name=f"{PREFIX}件", precision=0)
    supplier = BdSupplier(
        tenant_id=TENANT_ID,
        code=f"{PREFIX}SUP1",
        name=f"{PREFIX}供应商",
        credit_days=30,
        status=1,
    )
    customer = BdCustomer(
        tenant_id=TENANT_ID,
        code=f"{PREFIX}CUS1",
        name=f"{PREFIX}客户",
        credit_limit=Decimal("0"),
        credit_days=30,
        status=1,
    )
    session.add_all([warehouse, warehouse2, unit, supplier, customer])
    await session.flush()
    return {
        "warehouse_id": int(warehouse.id),
        "warehouse2_id": int(warehouse2.id),
        "unit_id": int(unit.id),
        "supplier_id": int(supplier.id),
        "customer_id": int(customer.id),
    }


async def _seed_goods(session, count: int, base: dict[str, int]) -> list[int]:  # noqa: ANN001
    ids: list[int] = []
    for start in range(0, count, BATCH_SIZE):
        batch = [
            BdGoods(
                tenant_id=TENANT_ID,
                code=f"{PREFIX}G{index:07d}",
                name=f"{PREFIX}商品{index}",
                spec="规格A",
                unit_id=base["unit_id"],
                cost_price=Decimal("10.00"),
                sale_price=Decimal("15.00"),
                stock_lower=Decimal("0"),
                stock_upper=Decimal("0"),
                status=1,
            )
            for index in range(start, min(start + BATCH_SIZE, count))
        ]
        session.add_all(batch)
        await session.flush()
        ids.extend(int(item.id) for item in batch)
        await session.commit()
        print(f"  商品 {len(ids)}/{count}", flush=True)
    return ids


async def _seed_stocks(session, goods_ids: list[int], base: dict[str, int]) -> None:  # noqa: ANN001
    for start in range(0, len(goods_ids), BATCH_SIZE):
        batch = [
            InvStock(
                tenant_id=TENANT_ID,
                warehouse_id=base["warehouse_id"],
                goods_id=goods_id,
                qty=Decimal("100.0000"),
                locked_qty=Decimal("0"),
                available_qty=Decimal("100.0000"),
                avg_cost=Decimal("10.00"),
            )
            for goods_id in goods_ids[start : start + BATCH_SIZE]
        ]
        session.add_all(batch)
        await session.commit()
        print(f"  库存行 {min(start + BATCH_SIZE, len(goods_ids))}/{len(goods_ids)}", flush=True)


async def _seed_flows(  # noqa: ANN001
    session, count: int, goods_ids: list[int], base: dict[str, int]
) -> None:
    """流水按 biz_time 倒序分页是压测重点，因此时间要跨足够长的区间。"""
    random.seed(20261205)
    for start in range(0, count, BATCH_SIZE):
        batch = []
        for index in range(start, min(start + BATCH_SIZE, count)):
            qty = Decimal(random.randint(1, 50))
            direction = 1 if index % 2 == 0 else -1
            batch.append(
                InvStockFlow(
                    tenant_id=TENANT_ID,
                    warehouse_id=base["warehouse_id"],
                    goods_id=goods_ids[index % len(goods_ids)],
                    flow_type=FLOW_TYPES[index % len(FLOW_TYPES)],
                    direction=direction,
                    qty=qty,
                    before_qty=Decimal("100.0000"),
                    after_qty=Decimal("100.0000") + qty * direction,
                    unit_cost=Decimal("10.00"),
                    source_type="perf",
                    source_no=f"{PREFIX}F{index:08d}",
                    biz_time=datetime.combine(
                        BASE_DATE + timedelta(days=index % 360), datetime.min.time()
                    ).replace(tzinfo=UTC),
                    remark=None,
                )
            )
        session.add_all(batch)
        await session.commit()
        print(f"  流水 {min(start + BATCH_SIZE, count)}/{count}", flush=True)


async def _seed_orders(  # noqa: ANN001
    session, count: int, goods_ids: list[int], base: dict[str, int]
) -> None:
    for start in range(0, count, BATCH_SIZE):
        orders: list[SalOrder] = []
        purchase_orders: list[PurOrder] = []
        for index in range(start, min(start + BATCH_SIZE, count)):
            orders.append(
                SalOrder(
                    tenant_id=TENANT_ID,
                    order_no=f"{PREFIX}SO{index:07d}",
                    customer_id=base["customer_id"],
                    order_date=BASE_DATE + timedelta(days=index % 360),
                    status=index % 6,
                    total_amount=Decimal("1000.00"),
                    tax_amount=Decimal("115.04"),
                    discount=Decimal("0"),
                )
            )
            purchase_orders.append(
                PurOrder(
                    tenant_id=TENANT_ID,
                    order_no=f"{PREFIX}PO{index:07d}",
                    supplier_id=base["supplier_id"],
                    order_date=BASE_DATE + timedelta(days=index % 360),
                    status=index % 6,
                    total_amount=Decimal("1000.00"),
                    tax_amount=Decimal("115.04"),
                )
            )
        session.add_all(orders + purchase_orders)
        await session.flush()

        items: list[SalOrderItem] = []
        pur_items: list[PurOrderItem] = []
        for offset, order in enumerate(orders):
            goods_id = goods_ids[(start + offset) % len(goods_ids)]
            items.append(
                SalOrderItem(
                    tenant_id=TENANT_ID,
                    order_id=int(order.id),
                    goods_id=goods_id,
                    unit_id=base["unit_id"],
                    qty=Decimal("10.0000"),
                    price=Decimal("100.00"),
                    amount=Decimal("1000.00"),
                    tax_rate=Decimal("0.13"),
                    outbound_qty=Decimal("0"),
                )
            )
        for offset, order in enumerate(purchase_orders):
            goods_id = goods_ids[(start + offset) % len(goods_ids)]
            pur_items.append(
                PurOrderItem(
                    tenant_id=TENANT_ID,
                    order_id=int(order.id),
                    goods_id=goods_id,
                    unit_id=base["unit_id"],
                    qty=Decimal("10.0000"),
                    price=Decimal("100.00"),
                    amount=Decimal("1000.00"),
                    tax_rate=Decimal("0.13"),
                    inbound_qty=Decimal("0"),
                )
            )
        session.add_all(items + pur_items)
        await session.commit()
        print(f"  订单 {min(start + BATCH_SIZE, count)}/{count}", flush=True)


async def _seed_finance(session, count: int, base: dict[str, int]) -> None:  # noqa: ANN001
    for start in range(0, count, BATCH_SIZE):
        batch = []
        for index in range(start, min(start + BATCH_SIZE, count)):
            bill_date = BASE_DATE + timedelta(days=index % 360)
            amount = Decimal("1000.00")
            batch.append(
                FinReceivable(
                    tenant_id=TENANT_ID,
                    customer_id=base["customer_id"],
                    source_type="sales_outbound",
                    source_no=f"{PREFIX}SO{index:07d}",
                    bill_date=bill_date,
                    due_date=bill_date + timedelta(days=30),
                    amount=amount,
                    received_amount=Decimal("0"),
                    unreceived_amount=amount,
                    status=0,
                )
            )
            batch.append(
                FinPayable(
                    tenant_id=TENANT_ID,
                    supplier_id=base["supplier_id"],
                    source_type="purchase_inbound",
                    source_no=f"{PREFIX}PO{index:07d}",
                    bill_date=bill_date,
                    due_date=bill_date + timedelta(days=30),
                    amount=amount,
                    paid_amount=Decimal("0"),
                    unpaid_amount=amount,
                    status=0,
                )
            )
        session.add_all(batch)
        await session.commit()
        print(f"  应收应付 {min(start + BATCH_SIZE, count)}/{count}", flush=True)


async def _report(session) -> None:  # noqa: ANN001
    counts = {
        "商品": BdGoods,
        "库存行": InvStock,
        "库存流水": InvStockFlow,
        "销售订单": SalOrder,
        "采购订单": PurOrder,
        "应收": FinReceivable,
        "应付": FinPayable,
    }
    print("\n当前 PERF 数据量：")
    for label, model in counts.items():
        total = await session.scalar(select(func.count()).select_from(model))
        print(f"  {label}: {total}")


async def main() -> None:
    parser = argparse.ArgumentParser(description="N-04 压测造数")
    parser.add_argument("--flows", type=int, default=100_000, help="库存流水条数")
    parser.add_argument("--goods", type=int, default=10_000, help="商品数")
    parser.add_argument("--orders", type=int, default=10_000, help="销售/采购订单数（各）")
    parser.add_argument("--cleanup", action="store_true", help="只清理 PERF 数据")
    args = parser.parse_args()

    async with AsyncSessionLocal() as session:
        print("清理既有 PERF 数据…", flush=True)
        await _cleanup(session)
        if args.cleanup:
            print("清理完成。")
            return

        print("准备基础档案…", flush=True)
        base = await _ensure_base(session)
        await session.commit()

        print(f"生成商品 {args.goods} 条…", flush=True)
        goods_ids = await _seed_goods(session, args.goods, base)

        print(f"生成库存行 {len(goods_ids)} 条…", flush=True)
        await _seed_stocks(session, goods_ids, base)

        print(f"生成库存流水 {args.flows} 条…", flush=True)
        await _seed_flows(session, args.flows, goods_ids, base)

        print(f"生成订单 {args.orders} × 2 条…", flush=True)
        await _seed_orders(session, args.orders, goods_ids, base)

        print(f"生成应收应付 {args.orders} × 2 条…", flush=True)
        await _seed_finance(session, args.orders, base)

        await _report(session)
        print("\n造数完成。压测后请执行：python scripts/perf_seed.py --cleanup")


if __name__ == "__main__":
    asyncio.run(main())
