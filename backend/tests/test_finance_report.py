"""R-05 财务报表验收：利润示例 1000-100-600+60-100 → 260，且应收汇总可查。"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import delete, select

from app.db.session import AsyncSessionLocal
from app.main import app
from app.models.base_data import BdCustomer, BdGoods, BdUnit, BdWarehouse
from app.models.finance import FinExpense, FinReceivable
from app.models.inventory import InvStockFlow
from app.models.sal import (
    SalOrder,
    SalOrderItem,
    SalOutbound,
    SalOutboundItem,
    SalReturn,
    SalReturnItem,
)
from app.models.sys import SysDept, SysUser

API = "/api/v1"
TODAY = date.today()


def _run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


@asynccontextmanager
async def _client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _login(client: httpx.AsyncClient) -> str:
    resp = await client.post(
        f"{API}/auth/login", json={"username": "admin", "password": "admin123"}
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["data"]["accessToken"])


async def _seed() -> dict[str, Any]:
    suffix = uuid.uuid4().hex[:6]
    prefix = f"RPTFIN{suffix}"
    async with AsyncSessionLocal() as session:
        dept_id = (await session.execute(select(SysDept.id).limit(1))).scalar_one()
        applicant_id = (await session.execute(select(SysUser.id).limit(1))).scalar_one()
        customer = BdCustomer(tenant_id=1, code=f"C{prefix}", name="报表测试客户", status=1)
        goods = BdGoods(tenant_id=1, code=f"G{prefix}", name="报表测试商品", status=1)
        warehouse = BdWarehouse(tenant_id=1, code=f"W{prefix}", name="报表测试仓库", status=1)
        unit = BdUnit(tenant_id=1, name=f"U{prefix}")
        session.add_all([customer, goods, warehouse, unit])
        await session.flush()
        cid, gid, wid = int(customer.id), int(goods.id), int(warehouse.id)

        order = SalOrder(
            tenant_id=1,
            customer_id=cid,
            order_no=f"{prefix}-SO",
            order_date=TODAY - timedelta(days=5),
            total_amount=Decimal("1000"),
            tax_amount=Decimal("0"),
            discount=Decimal("0"),
            status=4,
            created_by=1,
        )
        session.add(order)
        await session.flush()
        order_item = SalOrderItem(
            tenant_id=1,
            order_id=order.id,
            goods_id=gid,
            unit_id=unit.id,
            qty=Decimal("100"),
            price=Decimal("10"),
            amount=Decimal("1000"),
            outbound_qty=Decimal("0"),
        )
        session.add(order_item)
        await session.flush()

        out_no = f"{prefix}-OUT"
        ret_no = f"{prefix}-RET"
        outbound = SalOutbound(
            tenant_id=1,
            outbound_no=out_no,
            customer_id=cid,
            warehouse_id=wid,
            order_id=order.id,
            outbound_date=TODAY - timedelta(days=4),
            total_amount=Decimal("1000"),
            tax_amount=Decimal("0"),
            status=1,
            created_by=1,
        )
        returned = SalReturn(
            tenant_id=1,
            return_no=ret_no,
            customer_id=cid,
            warehouse_id=wid,
            source_no=out_no,
            return_date=TODAY - timedelta(days=3),
            total_amount=Decimal("100"),
            status=1,
            created_by=1,
        )
        session.add_all([outbound, returned])
        await session.flush()
        session.add_all(
            [
                SalOutboundItem(
                    tenant_id=1,
                    outbound_id=outbound.id,
                    order_item_id=order_item.id,
                    goods_id=gid,
                    qty=Decimal("100"),
                    price=Decimal("10"),
                    amount=Decimal("1000"),
                ),
                SalReturnItem(
                    tenant_id=1,
                    return_id=returned.id,
                    goods_id=gid,
                    qty=Decimal("10"),
                    price=Decimal("10"),
                    amount=Decimal("100"),
                ),
            ]
        )
        now = datetime.now(UTC)
        session.add_all(
            [
                InvStockFlow(
                    tenant_id=1,
                    warehouse_id=wid,
                    goods_id=gid,
                    flow_type="sale_out",
                    direction=-1,
                    qty=Decimal("100"),
                    before_qty=Decimal("100"),
                    after_qty=Decimal("0"),
                    unit_cost=Decimal("6"),
                    source_no=out_no,
                    biz_time=now - timedelta(days=4),
                    operator_id=1,
                ),
                InvStockFlow(
                    tenant_id=1,
                    warehouse_id=wid,
                    goods_id=gid,
                    flow_type="sale_return",
                    direction=1,
                    qty=Decimal("10"),
                    before_qty=Decimal("0"),
                    after_qty=Decimal("10"),
                    unit_cost=Decimal("6"),
                    source_no=ret_no,
                    biz_time=now - timedelta(days=3),
                    operator_id=1,
                ),
            ]
        )
        session.add(
            FinExpense(
                tenant_id=1,
                expense_no=f"{prefix}-EX",
                type="测试费用",
                amount=Decimal("100"),
                expense_date=TODAY - timedelta(days=2),
                dept_id=int(dept_id),
                applicant_id=int(applicant_id),
                status=1,
                created_by=1,
            )
        )
        session.add(
            FinReceivable(
                tenant_id=1,
                customer_id=cid,
                source_type="sales_outbound",
                source_no=out_no,
                bill_date=TODAY - timedelta(days=4),
                amount=Decimal("1000"),
                received_amount=Decimal("0"),
                unreceived_amount=Decimal("1000"),
                status=0,
                created_by=1,
            )
        )
        await session.commit()
        return {
            "prefix": prefix,
            "cid": cid,
            "gid": gid,
            "wid": wid,
            "out_no": out_no,
            "ret_no": ret_no,
        }


async def _clean(seed: dict[str, Any]) -> None:
    prefix = seed["prefix"]
    async with AsyncSessionLocal() as session:
        await session.execute(delete(InvStockFlow).where(InvStockFlow.source_no.like(f"{prefix}%")))
        await session.execute(delete(FinExpense).where(FinExpense.expense_no.like(f"{prefix}%")))
        await session.execute(
            delete(FinReceivable).where(FinReceivable.source_no.like(f"{prefix}%"))
        )
        out_ids = (
            (
                await session.execute(
                    select(SalOutbound.id).where(SalOutbound.outbound_no.like(f"{prefix}%"))
                )
            )
            .scalars()
            .all()
        )
        for oid in out_ids:
            await session.execute(delete(SalOutboundItem).where(SalOutboundItem.outbound_id == oid))
        ret_ids = (
            (
                await session.execute(
                    select(SalReturn.id).where(SalReturn.return_no.like(f"{prefix}%"))
                )
            )
            .scalars()
            .all()
        )
        for rid in ret_ids:
            await session.execute(delete(SalReturnItem).where(SalReturnItem.return_id == rid))
        await session.execute(delete(SalReturn).where(SalReturn.return_no.like(f"{prefix}%")))
        await session.execute(delete(SalOutbound).where(SalOutbound.outbound_no.like(f"{prefix}%")))
        order_ids = (
            (await session.execute(select(SalOrder.id).where(SalOrder.order_no.like(f"{prefix}%"))))
            .scalars()
            .all()
        )
        for oid in order_ids:
            await session.execute(delete(SalOrderItem).where(SalOrderItem.order_id == oid))
        await session.execute(delete(SalOrder).where(SalOrder.order_no.like(f"{prefix}%")))
        await session.execute(delete(BdCustomer).where(BdCustomer.id == seed["cid"]))
        await session.execute(delete(BdGoods).where(BdGoods.id == seed["gid"]))
        await session.execute(delete(BdWarehouse).where(BdWarehouse.id == seed["wid"]))
        await session.execute(delete(BdUnit).where(BdUnit.name == f"U{prefix}"))
        await session.commit()


def test_finance_report_profit_and_receivable() -> None:
    """利润=收入1000-退货100-成本(600-60)-费用100=260；应收汇总可对账。"""
    seed = _run(_seed())
    try:

        async def scenario() -> None:
            async with _client() as client:
                headers = _auth(await _login(client))

                profit = await client.get(
                    f"{API}/reports/finance",
                    params={"reportType": "profit", "keyword": seed["prefix"]},
                    headers=headers,
                )
                assert profit.status_code == 200, profit.text
                body = profit.json()["data"]
                totals = body["totals"]
                assert Decimal(str(totals["revenue"])) == Decimal("900")
                assert Decimal(str(totals["cost"])) == Decimal("540")
                assert Decimal(str(totals["expense"])) == Decimal("100")
                assert Decimal(str(totals["profit"])) == Decimal("260")
                assert "含税简化口径" in body["items"][0]["note"]

                receivable = await client.get(
                    f"{API}/reports/finance",
                    params={"reportType": "receivable", "keyword": seed["out_no"]},
                    headers=headers,
                )
                assert receivable.status_code == 200, receivable.text
                receivable_body = receivable.json()["data"]
                assert receivable_body["total"] == 1
                assert Decimal(str(receivable_body["totals"]["totalAmount"])) == Decimal("1000")

                bad = await client.get(
                    f"{API}/reports/finance",
                    params={"reportType": "unknown"},
                    headers=headers,
                )
                assert bad.status_code == 422
                no_auth = await client.get(f"{API}/reports/finance")
                assert no_auth.status_code == 401

        _run(scenario())
    finally:
        _run(_clean(seed))
