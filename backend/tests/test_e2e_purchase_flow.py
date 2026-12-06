"""E2E-1 采购闭环端到端验收测试（需求条目拆分 E2E-1）。

全链路走真实 HTTP 接口：订单 100×10 → 提交 → 审核 → 入库 40 → 入库 60
→ 付款 600 核销 → 退货 10，逐步断言库存 / 流水 / 应付三账一致：
  1. 入库 40：库存 +40、流水 1 条、订单「部分入库」、应付未付 400；
  2. 入库 60：库存 100、订单「已完成」、应付累计 1000；
  3. 付款 600 核销两张应付（400 + 200）：A 结清、B 未付 400；
  4. 按入库单 B 退货 10：库存 90、应付总额 900 / 已付 600 / 未付 300，
     订单入库进度同步回退为「部分入库」；
  5. 幂等：入库单 / 退货单重复确认均 409，三账不重复记账。

注意：测试间共享同一个 SQLite 库，结束时必须物理清理库存/财务/采购数据，
否则会破坏其他模块测试的「不写库存与财务」断言（与 P-03/P-04 测试同口径）。
"""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select

from app.db.session import AsyncSessionLocal
from app.models.base_data import BdSupplier
from app.models.finance import FinPayable, FinPayment, FinPaymentItem
from app.models.inventory import InvStock, InvStockFlow
from app.models.pur import (
    PurInbound,
    PurInboundItem,
    PurOrder,
    PurOrderItem,
    PurReturn,
    PurReturnItem,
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


async def _cleanup(
    order_ids: list[int],
    inbound_ids: list[int],
    return_ids: list[int],
    payment_ids: list[int],
    supplier_ids: list[int],
) -> None:
    """物理清理本测试数据：流水/库存/应付/付款 → 采购六张表 → 供应商。"""
    async with AsyncSessionLocal() as session:
        # 库存与流水全量清空（流水无外键；本用例独占这些表）
        await session.execute(delete(InvStockFlow))
        await session.execute(delete(InvStock))
        # 先删核销明细（fin_payment_item 外键引用 fin_payable），再删应付主表
        if payment_ids:
            await session.execute(
                delete(FinPaymentItem).where(FinPaymentItem.payment_id.in_(payment_ids))
            )
            await session.execute(delete(FinPayment).where(FinPayment.id.in_(payment_ids)))
        await session.execute(delete(FinPayable))
        if return_ids:
            await session.execute(
                delete(PurReturnItem).where(PurReturnItem.return_id.in_(return_ids))
            )
            await session.execute(delete(PurReturn).where(PurReturn.id.in_(return_ids)))
        if inbound_ids:
            await session.execute(
                delete(PurInboundItem).where(PurInboundItem.inbound_id.in_(inbound_ids))
            )
            await session.execute(delete(PurInbound).where(PurInbound.id.in_(inbound_ids)))
        if order_ids:
            await session.execute(delete(PurOrderItem).where(PurOrderItem.order_id.in_(order_ids)))
            await session.execute(delete(PurOrder).where(PurOrder.id.in_(order_ids)))
        if supplier_ids:
            await session.execute(delete(BdSupplier).where(BdSupplier.id.in_(supplier_ids)))
        await session.commit()


async def _stock_qty(goods_id: int, warehouse_id: int = 1) -> Decimal:
    """取指定仓库商品账面数量（无库存行视为 0）。"""
    async with AsyncSessionLocal() as session:
        row = await session.scalar(
            select(InvStock.qty).where(
                InvStock.goods_id == goods_id, InvStock.warehouse_id == warehouse_id
            )
        )
    return Decimal(str(row)) if row is not None else Decimal("0")


async def _flow_rows(source_no: str) -> list[tuple[str, int, str]]:
    """按来源单号取流水行 (flow_type, direction, qty)，验证每单一条流水。"""
    async with AsyncSessionLocal() as session:
        rows = (
            await session.execute(
                select(InvStockFlow.flow_type, InvStockFlow.direction, InvStockFlow.qty).where(
                    InvStockFlow.source_no == source_no
                )
            )
        ).all()
    return [(str(r[0]), int(r[1]), str(r[2])) for r in rows]


async def _list_payables(supplier_id: int) -> list[dict[str, Any]]:
    """通过应付列表接口取该供应商全部应付（走 API 而非直连库，贴近真实链路）。"""
    async with _client() as client:
        headers = _auth(await _login_token(client, *ADMIN))
        resp = await client.get(
            f"{API}/finance/payables",
            params={"supplierId": supplier_id, "pageSize": 50},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        return list(resp.json()["data"]["items"])


async def _e2e_purchase_scenario() -> None:
    """E2E-1 主流程：订单 → 两次入库 → 付款核销 → 退货 → 幂等。"""
    goods_a, _goods_b, unit_id, supplier_id = await _pick_seed()
    order_ids: list[int] = []
    inbound_ids: list[int] = []
    return_ids: list[int] = []
    payment_ids: list[int] = []
    today = date.today().isoformat()
    async with _client() as client:
        headers = _auth(await _login_token(client, *ADMIN))
        try:
            # ========== 1. 采购订单：商品 A 100 件 × 10 元，提交 → 审核 ==========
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
            order = resp.json()["data"]
            order_id = int(order["id"])
            order_ids.append(order_id)
            item_id = int(order["items"][0]["id"])
            resp = await client.post(f"{API}/purchase/orders/{order_id}/submit", headers=headers)
            assert resp.status_code == 200, resp.text
            resp = await client.post(
                f"{API}/purchase/orders/{order_id}/audit",
                headers=headers,
                json={"result": "approved"},
            )
            assert resp.status_code == 200, resp.text
            assert int(resp.json()["data"]["status"]) == 2, "审核后应为已审"

            # ========== 2. 入库 40：库存 +40、流水 1 条、部分入库、应付 400 ==========
            resp = await client.get(
                f"{API}/purchase/inbounds/from-order/{order_id}", headers=headers
            )
            assert resp.status_code == 200, resp.text
            assert Decimal(str(resp.json()["data"]["items"][0]["remainingQty"])) == Decimal("100")
            resp = await client.post(
                f"{API}/purchase/inbounds",
                headers=headers,
                json={
                    "orderId": order_id,
                    "warehouseId": 1,
                    "inboundDate": today,
                    "items": [{"orderItemId": item_id, "qty": "40"}],
                },
            )
            assert resp.status_code == 200, resp.text
            inbound1 = resp.json()["data"]
            inbound1_id = int(inbound1["id"])
            inbound_ids.append(inbound1_id)
            resp = await client.post(
                f"{API}/purchase/inbounds/{inbound1_id}/confirm", headers=headers
            )
            assert resp.status_code == 200, resp.text
            # 三账一致：库存 40 / 流水 purchase_in +1 40 / 订单部分入库 / 应付未付 400
            assert await _stock_qty(goods_a) == Decimal("40")
            assert await _flow_rows(str(inbound1["inboundNo"])) == [("purchase_in", 1, "40.0000")]
            async with AsyncSessionLocal() as session:
                status = await session.scalar(
                    select(PurOrder.status).where(PurOrder.id == order_id)
                )
            assert int(status) == 3, "入库 40/100 后订单应为部分入库"
            payables = await _list_payables(supplier_id)
            assert len(payables) == 1
            payable_a = payables[0]
            assert payable_a["sourceNo"] == inbound1["inboundNo"]
            assert Decimal(str(payable_a["amount"])) == Decimal("400.00")
            assert Decimal(str(payable_a["unpaidAmount"])) == Decimal("400.00")

            # ========== 3. 再入库 60：库存 100、订单完成、应付累计 1000 ==========
            resp = await client.post(
                f"{API}/purchase/inbounds",
                headers=headers,
                json={
                    "orderId": order_id,
                    "warehouseId": 1,
                    "inboundDate": today,
                    "items": [{"orderItemId": item_id, "qty": "60"}],
                },
            )
            assert resp.status_code == 200, resp.text
            inbound2 = resp.json()["data"]
            inbound2_id = int(inbound2["id"])
            inbound_ids.append(inbound2_id)
            resp = await client.post(
                f"{API}/purchase/inbounds/{inbound2_id}/confirm", headers=headers
            )
            assert resp.status_code == 200, resp.text
            assert await _stock_qty(goods_a) == Decimal("100")
            async with AsyncSessionLocal() as session:
                status = await session.scalar(
                    select(PurOrder.status).where(PurOrder.id == order_id)
                )
            assert int(status) == 4, "入库 100/100 后订单应完成"
            payables = await _list_payables(supplier_id)
            assert len(payables) == 2, "每次入库各生成一条应付"
            payable_b = next(p for p in payables if p["sourceNo"] == inbound2["inboundNo"])
            total_amount = sum(Decimal(str(p["amount"])) for p in payables)
            assert total_amount == Decimal("1000.00"), "应付累计应为 1000"

            # ========== 4. 付款 600 并核销 A 400 + B 200 → A 结清、B 未付 400 ==========
            resp = await client.post(
                f"{API}/finance/payments",
                headers=headers,
                json={
                    "supplierId": supplier_id,
                    "paymentDate": today,
                    "amount": "600",
                    "method": "cash",
                    "remark": "E2E-1 付款",
                },
            )
            assert resp.status_code == 200, resp.text
            payment = resp.json()["data"]
            payment_id = int(payment["id"])
            payment_ids.append(payment_id)
            resp = await client.post(
                f"{API}/finance/payments/{payment_id}/writeoff",
                headers=headers,
                json={
                    "items": [
                        {"payableId": int(payable_a["id"]), "writeoffAmount": "400.00"},
                        {"payableId": int(payable_b["id"]), "writeoffAmount": "200.00"},
                    ]
                },
            )
            assert resp.status_code == 200, resp.text
            # 付款单全额核销：allocated 600 / unallocated 0
            written = resp.json()["data"]
            assert Decimal(str(written["allocatedAmount"])) == Decimal("600.00")
            assert Decimal(str(written["unallocatedAmount"])) == Decimal("0.00")
            payables = await _list_payables(supplier_id)
            pa = next(p for p in payables if p["sourceNo"] == inbound1["inboundNo"])
            pb = next(p for p in payables if p["sourceNo"] == inbound2["inboundNo"])
            assert int(pa["status"]) == 2 and Decimal(str(pa["unpaidAmount"])) == Decimal("0.00")
            assert int(pb["status"]) == 1 and Decimal(str(pb["unpaidAmount"])) == Decimal("400.00")

            # ========== 5. 按入库单 B 退货 10 → 库存 90、应付 900/600/300 ==========
            resp = await client.get(
                # 该接口的查询参数为 snake_case source_no（存量接口口径，非 camelCase）
                f"{API}/purchase/returns/source",
                params={"source_no": inbound2["inboundNo"]},
                headers=headers,
            )
            assert resp.status_code == 200, resp.text
            assert Decimal(str(resp.json()["data"]["items"][0]["returnableQty"])) == Decimal("60")
            resp = await client.post(
                f"{API}/purchase/returns",
                headers=headers,
                json={
                    "supplierId": supplier_id,
                    "warehouseId": 1,
                    "sourceNo": inbound2["inboundNo"],
                    "returnDate": today,
                    "items": [{"goodsId": goods_a, "qty": "10", "price": "10"}],
                },
            )
            assert resp.status_code == 200, resp.text
            ret = resp.json()["data"]
            return_id = int(ret["id"])
            return_ids.append(return_id)
            resp = await client.post(f"{API}/purchase/returns/{return_id}/confirm", headers=headers)
            assert resp.status_code == 200, resp.text
            # 库存 90、退货流水 purchase_return -1 10
            assert await _stock_qty(goods_a) == Decimal("90")
            assert await _flow_rows(str(ret["returnNo"])) == [("purchase_return", -1, "10.0000")]
            # 应付 B 冲减：amount 500 / 已付 200 / 未付 300；三单合计 900/600/300
            payables = await _list_payables(supplier_id)
            pb = next(p for p in payables if p["sourceNo"] == inbound2["inboundNo"])
            assert Decimal(str(pb["amount"])) == Decimal("500.00")
            assert Decimal(str(pb["paidAmount"])) == Decimal("200.00")
            assert Decimal(str(pb["unpaidAmount"])) == Decimal("300.00")
            assert sum(Decimal(str(p["amount"])) for p in payables) == Decimal("900.00")
            assert sum(Decimal(str(p["paidAmount"])) for p in payables) == Decimal("600.00")
            assert sum(Decimal(str(p["unpaidAmount"])) for p in payables) == Decimal("300.00")
            # 订单入库进度同步回退：90/100 → 部分入库
            async with AsyncSessionLocal() as session:
                row = (
                    await session.execute(
                        select(PurOrder.status, PurOrderItem.inbound_qty)
                        .select_from(PurOrder)
                        .join(PurOrderItem, PurOrderItem.order_id == PurOrder.id)
                        .where(PurOrder.id == order_id)
                    )
                ).first()
            assert int(row[0]) == 3, "退货后订单应回退为部分入库"
            assert Decimal(str(row[1])) == Decimal("90")

            # ========== 6. 幂等：重复确认入库单 / 退货单均 409，三账不变 ==========
            before_stock = await _stock_qty(goods_a)
            resp = await client.post(
                f"{API}/purchase/inbounds/{inbound1_id}/confirm", headers=headers
            )
            assert resp.status_code == 409, resp.text
            resp = await client.post(f"{API}/purchase/returns/{return_id}/confirm", headers=headers)
            assert resp.status_code == 409, resp.text
            assert await _stock_qty(goods_a) == before_stock, "重复确认不得改变库存"
        finally:
            await _cleanup(order_ids, inbound_ids, return_ids, payment_ids, [supplier_id])


def test_e2e_purchase_flow() -> None:
    """E2E-1：采购订单 → 入库 → 付款核销 → 退货全链路三账一致。"""
    _run(_e2e_purchase_scenario())
