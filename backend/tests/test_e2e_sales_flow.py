"""E2E-2 销售闭环端到端验收测试（需求条目拆分 E2E-2）。

全链路走真实 HTTP 接口：采购备货 100 → 销售订单 20×20（额度足够）→ 提交 → 审核
→ 出库 8 → 出库 12 → 收款 250 核销 → 退货 2，逐步断言三账一致：
  1. 出库 8：草稿锁定 8，确认后库存 92、应收 160、订单「部分出库」；
  2. 出库 12：库存 80、应收累计 400、订单「完成」；
  3. 收款 250 核销（160 + 90）：R1 结清、R2 未收 150；
  4. 按出库单 2 退货 2：库存 +2、应收 360 / 已收 250 / 未收 110，
     订单出库进度同步回退为「部分出库」；
  5. 幂等：出库单重复确认 409，三账不重复记账。

注意：测试间共享同一个 SQLite 库，结束时必须物理清理库存/财务/采购/销售数据。
"""

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select

from app.db.session import AsyncSessionLocal
from app.models.base_data import BdCustomer, BdSupplier
from app.models.finance import (
    FinPayable,
    FinReceipt,
    FinReceiptItem,
    FinReceivable,
)
from app.models.inventory import InvStock, InvStockFlow
from app.models.pur import PurInbound, PurInboundItem, PurOrder, PurOrderItem
from app.models.sal import (
    SalOrder,
    SalOrderItem,
    SalOutbound,
    SalOutboundItem,
    SalReturn,
    SalReturnItem,
)
from tests.test_purchase_order import (
    ADMIN,
    API,
    _auth,
    _client,
    _login_token,
    _pick_seed,
    _run,
)


async def _create_customer(name: str) -> int:
    """ORM 直建启用客户（信用额度 10000，覆盖本用例全部订单金额）。"""
    async with AsyncSessionLocal() as session:
        customer = BdCustomer(
            code=f"CUS{uuid.uuid4().hex[:8]}",
            name=name,
            status=1,
            credit_limit=Decimal("10000"),
            credit_days=0,
            tenant_id=1,
        )
        session.add(customer)
        await session.commit()
        return int(customer.id)


async def _cleanup(
    order_ids: list[int],
    outbound_ids: list[int],
    return_ids: list[int],
    receipt_ids: list[int],
    pur_order_ids: list[int],
    inbound_ids: list[int],
    supplier_ids: list[int],
    customer_ids: list[int],
) -> None:
    """物理清理本测试数据：流水/库存/应收应付/收款 → 销售/采购单据 → 客户/供应商。"""
    async with AsyncSessionLocal() as session:
        await session.execute(delete(InvStockFlow))
        await session.execute(delete(InvStock))
        # 先删核销明细（fin_receipt_item 外键引用 fin_receivable），再删应收/应付主表
        if receipt_ids:
            await session.execute(
                delete(FinReceiptItem).where(FinReceiptItem.receipt_id.in_(receipt_ids))
            )
            await session.execute(delete(FinReceipt).where(FinReceipt.id.in_(receipt_ids)))
        await session.execute(delete(FinReceivable))
        await session.execute(delete(FinPayable))
        if return_ids:
            await session.execute(
                delete(SalReturnItem).where(SalReturnItem.return_id.in_(return_ids))
            )
            await session.execute(delete(SalReturn).where(SalReturn.id.in_(return_ids)))
        if outbound_ids:
            await session.execute(
                delete(SalOutboundItem).where(SalOutboundItem.outbound_id.in_(outbound_ids))
            )
            await session.execute(delete(SalOutbound).where(SalOutbound.id.in_(outbound_ids)))
        if order_ids:
            await session.execute(delete(SalOrderItem).where(SalOrderItem.order_id.in_(order_ids)))
            await session.execute(delete(SalOrder).where(SalOrder.id.in_(order_ids)))
        if inbound_ids:
            await session.execute(
                delete(PurInboundItem).where(PurInboundItem.inbound_id.in_(inbound_ids))
            )
            await session.execute(delete(PurInbound).where(PurInbound.id.in_(inbound_ids)))
        if pur_order_ids:
            await session.execute(
                delete(PurOrderItem).where(PurOrderItem.order_id.in_(pur_order_ids))
            )
            await session.execute(delete(PurOrder).where(PurOrder.id.in_(pur_order_ids)))
        if supplier_ids:
            await session.execute(delete(BdSupplier).where(BdSupplier.id.in_(supplier_ids)))
        if customer_ids:
            await session.execute(delete(BdCustomer).where(BdCustomer.id.in_(customer_ids)))
        await session.commit()


async def _stock_row(goods_id: int) -> tuple[Decimal, Decimal]:
    """取主仓库存行 (qty, locked_qty)，验证出库草稿锁定与确认扣减。"""
    async with AsyncSessionLocal() as session:
        # 多列查询用 execute().first()：scalar() 只会返回第一列
        row = (
            await session.execute(
                select(InvStock.qty, InvStock.locked_qty).where(
                    InvStock.goods_id == goods_id, InvStock.warehouse_id == 1
                )
            )
        ).first()
    if row is None:
        return Decimal("0"), Decimal("0")
    return Decimal(str(row[0])), Decimal(str(row[1]))


async def _list_receivables(customer_id: int) -> list[dict[str, Any]]:
    """通过应收列表接口取该客户全部应收（走 API，贴近真实链路）。"""
    async with _client() as client:
        headers = _auth(await _login_token(client, *ADMIN))
        resp = await client.get(
            f"{API}/finance/receivables",
            params={"customerId": customer_id, "pageSize": 50},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        return list(resp.json()["data"]["items"])


async def _create_approved_sale_order(
    client: Any, headers: dict[str, str], customer_id: int, goods_id: int, unit_id: int
) -> tuple[int, int]:
    """建销售订单 20 件 × 20 元并提交、审核通过；返回 (order_id, order_item_id)。"""
    today = date.today().isoformat()
    resp = await client.post(
        f"{API}/sales/orders",
        headers=headers,
        json={
            "customerId": customer_id,
            "orderDate": today,
            "items": [{"goodsId": goods_id, "unitId": unit_id, "qty": "20", "price": "20"}],
        },
    )
    assert resp.status_code == 200, resp.text
    order_id = int(resp.json()["data"]["id"])
    item_id = int(resp.json()["data"]["items"][0]["id"])
    resp = await client.post(f"{API}/sales/orders/{order_id}/submit", headers=headers)
    assert resp.status_code == 200, resp.text
    resp = await client.post(
        f"{API}/sales/orders/{order_id}/audit",
        headers=headers,
        json={"result": "approved"},
    )
    assert resp.status_code == 200, resp.text
    assert int(resp.json()["data"]["status"]) == 2, "审核后应为已审"
    return order_id, item_id


async def _create_and_confirm_outbound(
    client: Any, headers: dict[str, str], order_id: int, item_id: int, qty: str
) -> dict[str, Any]:
    """建出库草稿并确认；返回出库单数据（含 outboundNo）。"""
    resp = await client.post(
        f"{API}/sales/outbounds",
        headers=headers,
        json={
            "orderId": order_id,
            "warehouseId": 1,
            "outboundDate": date.today().isoformat(),
            "items": [{"orderItemId": item_id, "qty": qty}],
        },
    )
    assert resp.status_code == 200, resp.text
    outbound = resp.json()["data"]
    resp = await client.post(f"{API}/sales/outbounds/{outbound['id']}/confirm", headers=headers)
    assert resp.status_code == 200, resp.text
    return outbound


async def _e2e_sales_scenario() -> None:
    """E2E-2 主流程：备货 → 订单 → 两次出库 → 收款核销 → 退货 → 幂等。"""
    goods_a, _goods_b, unit_id, supplier_id = await _pick_seed()
    customer_id = await _create_customer("E2E-2销售客户")
    pur_order_ids: list[int] = []
    inbound_ids: list[int] = []
    order_ids: list[int] = []
    outbound_ids: list[int] = []
    return_ids: list[int] = []
    receipt_ids: list[int] = []
    today = date.today().isoformat()
    async with _client() as client:
        headers = _auth(await _login_token(client, *ADMIN))
        try:
            # ========== 0. 采购备货 100 件（主仓库存起点，贴近真实业务链路） ==========
            resp = await client.post(
                f"{API}/purchase/orders",
                headers=headers,
                json={
                    "supplierId": supplier_id,
                    "orderDate": today,
                    "items": [
                        {
                            "goodsId": goods_a,
                            "unitId": unit_id,
                            "qty": "100",
                            "price": "10",
                        }
                    ],
                },
            )
            assert resp.status_code == 200, resp.text
            pur_order_id = int(resp.json()["data"]["id"])
            pur_order_ids.append(pur_order_id)
            pur_item_id = int(resp.json()["data"]["items"][0]["id"])
            resp = await client.post(
                f"{API}/purchase/orders/{pur_order_id}/submit", headers=headers
            )
            assert resp.status_code == 200, resp.text
            resp = await client.post(
                f"{API}/purchase/orders/{pur_order_id}/audit",
                headers=headers,
                json={"result": "approved"},
            )
            assert resp.status_code == 200, resp.text
            resp = await client.post(
                f"{API}/purchase/inbounds",
                headers=headers,
                json={
                    "orderId": pur_order_id,
                    "warehouseId": 1,
                    "inboundDate": today,
                    "items": [{"orderItemId": pur_item_id, "qty": "100"}],
                },
            )
            assert resp.status_code == 200, resp.text
            inbound_id = int(resp.json()["data"]["id"])
            inbound_ids.append(inbound_id)
            resp = await client.post(
                f"{API}/purchase/inbounds/{inbound_id}/confirm", headers=headers
            )
            assert resp.status_code == 200, resp.text
            qty, locked = await _stock_row(goods_a)
            assert qty == Decimal("100") and locked == Decimal("0"), "备货后主仓应为 100 无锁定"

            # ========== 1. 销售订单 20×20 → 提交 → 审核（额度足够） ==========
            order_id, item_id = await _create_approved_sale_order(
                client, headers, customer_id, goods_a, unit_id
            )
            order_ids.append(order_id)

            # ========== 2. 出库 8：草稿锁定 8 → 确认后库存 92、应收 160、部分出库 ==========
            resp = await client.post(
                f"{API}/sales/outbounds",
                headers=headers,
                json={
                    "orderId": order_id,
                    "warehouseId": 1,
                    "outboundDate": today,
                    "items": [{"orderItemId": item_id, "qty": "8"}],
                },
            )
            assert resp.status_code == 200, resp.text
            ob1 = resp.json()["data"]
            outbound_ids.append(int(ob1["id"]))
            qty, locked = await _stock_row(goods_a)
            assert qty == Decimal("100") and locked == Decimal("8"), "草稿应锁定 8 且不动账面"
            resp = await client.post(f"{API}/sales/outbounds/{ob1['id']}/confirm", headers=headers)
            assert resp.status_code == 200, resp.text
            qty, locked = await _stock_row(goods_a)
            assert qty == Decimal("92") and locked == Decimal("0"), "确认后库存 92、锁定释放"
            async with AsyncSessionLocal() as session:
                status = await session.scalar(
                    select(SalOrder.status).where(SalOrder.id == order_id)
                )
            assert int(status) == 3, "出库 8/20 后订单应为部分出库"
            receivables = await _list_receivables(customer_id)
            assert len(receivables) == 1
            r1 = receivables[0]
            assert r1["sourceNo"] == ob1["outboundNo"]
            assert Decimal(str(r1["amount"])) == Decimal("160.00")
            # 应收口径字段为 unreceivedAmount（未收），与应付的 unpaidAmount 不同名
            assert Decimal(str(r1["unreceivedAmount"])) == Decimal("160.00")

            # ========== 3. 再出库 12：库存 80、应收累计 400、订单完成 ==========
            ob2 = await _create_and_confirm_outbound(client, headers, order_id, item_id, "12")
            outbound_ids.append(int(ob2["id"]))
            qty, _locked = await _stock_row(goods_a)
            assert qty == Decimal("80")
            async with AsyncSessionLocal() as session:
                status = await session.scalar(
                    select(SalOrder.status).where(SalOrder.id == order_id)
                )
            assert int(status) == 4, "出库 20/20 后订单应完成"
            receivables = await _list_receivables(customer_id)
            assert len(receivables) == 2
            r2 = next(r for r in receivables if r["sourceNo"] == ob2["outboundNo"])
            assert Decimal(str(r2["amount"])) == Decimal("240.00")
            assert sum(Decimal(str(r["amount"])) for r in receivables) == Decimal("400.00")

            # ========== 4. 收款 250 核销 R1 160 + R2 90 → R1 结清、R2 未收 150 ==========
            resp = await client.post(
                f"{API}/finance/receipts",
                headers=headers,
                json={
                    "customerId": customer_id,
                    "receiptDate": today,
                    "amount": "250",
                    "method": "cash",
                    "remark": "E2E-2 收款",
                },
            )
            assert resp.status_code == 200, resp.text
            receipt_id = int(resp.json()["data"]["id"])
            receipt_ids.append(receipt_id)
            resp = await client.post(
                f"{API}/finance/receipts/{receipt_id}/writeoff",
                headers=headers,
                json={
                    "items": [
                        {"receivableId": int(r1["id"]), "writeoffAmount": "160.00"},
                        {"receivableId": int(r2["id"]), "writeoffAmount": "90.00"},
                    ]
                },
            )
            assert resp.status_code == 200, resp.text
            written = resp.json()["data"]
            assert Decimal(str(written["allocatedAmount"])) == Decimal("250.00")
            receivables = await _list_receivables(customer_id)
            r1 = next(r for r in receivables if r["sourceNo"] == ob1["outboundNo"])
            r2 = next(r for r in receivables if r["sourceNo"] == ob2["outboundNo"])
            assert int(r1["status"]) == 2
            assert Decimal(str(r1["unreceivedAmount"])) == Decimal("0.00")
            assert int(r2["status"]) == 1
            assert Decimal(str(r2["unreceivedAmount"])) == Decimal("150.00")

            # ========== 5. 按出库单 2 退货 2 → 库存 82、应收 360/250/110 ==========
            resp = await client.post(
                f"{API}/sales/returns",
                headers=headers,
                json={
                    "sourceNo": ob2["outboundNo"],
                    "warehouseId": 1,
                    "returnDate": today,
                    "items": [{"goodsId": goods_a, "qty": "2"}],
                },
            )
            assert resp.status_code == 200, resp.text
            ret = resp.json()["data"]
            return_id = int(ret["id"])
            return_ids.append(return_id)
            assert Decimal(str(ret["totalAmount"])) == Decimal("40.00"), "退货单价应取出库单价 20"
            resp = await client.post(f"{API}/sales/returns/{return_id}/confirm", headers=headers)
            assert resp.status_code == 200, resp.text
            qty, _locked = await _stock_row(goods_a)
            assert qty == Decimal("82"), "退货回补后库存应为 82"
            receivables = await _list_receivables(customer_id)
            r2 = next(r for r in receivables if r["sourceNo"] == ob2["outboundNo"])
            assert Decimal(str(r2["amount"])) == Decimal("200.00")
            assert Decimal(str(r2["receivedAmount"])) == Decimal("90.00")
            assert Decimal(str(r2["unreceivedAmount"])) == Decimal("110.00")
            assert sum(Decimal(str(r["amount"])) for r in receivables) == Decimal("360.00")
            assert sum(Decimal(str(r["receivedAmount"])) for r in receivables) == Decimal("250.00")
            assert sum(Decimal(str(r["unreceivedAmount"])) for r in receivables) == Decimal(
                "110.00"
            )
            # 订单出库进度同步回退：18/20 → 部分出库
            async with AsyncSessionLocal() as session:
                row = (
                    await session.execute(
                        select(SalOrder.status, SalOrderItem.outbound_qty)
                        .select_from(SalOrder)
                        .join(SalOrderItem, SalOrderItem.order_id == SalOrder.id)
                        .where(SalOrder.id == order_id)
                    )
                ).first()
            assert int(row[0]) == 3, "退货后订单应回退为部分出库"
            assert Decimal(str(row[1])) == Decimal("18")

            # ========== 6. 幂等：出库单 1 重复确认 409，三账不变 ==========
            before = await _stock_row(goods_a)
            resp = await client.post(f"{API}/sales/outbounds/{ob1['id']}/confirm", headers=headers)
            assert resp.status_code == 409, resp.text
            resp = await client.post(f"{API}/sales/returns/{return_id}/confirm", headers=headers)
            assert resp.status_code == 409, resp.text
            assert await _stock_row(goods_a) == before, "重复确认不得改变库存"
        finally:
            await _cleanup(
                order_ids,
                outbound_ids,
                return_ids,
                receipt_ids,
                pur_order_ids,
                inbound_ids,
                [supplier_id],
                [customer_id],
            )


def test_e2e_sales_flow() -> None:
    """E2E-2：销售订单 → 出库 → 收款核销 → 退货全链路三账一致。"""
    _run(_e2e_sales_scenario())
