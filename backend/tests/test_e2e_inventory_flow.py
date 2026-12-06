"""E2E-3 库存闭环端到端验收测试（需求条目拆分 E2E-3）。

全链路走真实 HTTP 接口，把采购、销售、调拨、盘点四类单据串在同一条库存链路上：
  1. 采购入库 100 → 主仓 100；
  2. 销售出库 20 → 主仓 80；
  3. 销售退货 2 → 主仓 82；
  4. 调拨 10 到次仓 → 主仓 72、次仓 10，总库存 82（写 2 条流水）；
  5. 盘点主仓实盘 69 → 主仓 69、次仓 10，总库存 79（盘亏流水 -3）；
  6. 流水台账全量核对：6 条流水类型与方向正确，净变动 = 期末总库存；
  7. 幂等：调拨 / 盘点重复确认 409，库存不变。

注意：测试间共享同一个 SQLite 库，结束时必须物理清理库存/财务/采购/销售数据
与临时仓库（与 P/S 系列测试同口径）。
"""

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import delete, func, select

from app.db.session import AsyncSessionLocal
from app.models.base_data import BdCustomer, BdSupplier, BdWarehouse
from app.models.finance import FinPayable, FinReceivable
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


async def _create_warehouse(name: str) -> int:
    """ORM 直建次仓库（种子数据只有主仓 WH0001，调拨需要第二个仓）。"""
    async with AsyncSessionLocal() as session:
        warehouse = BdWarehouse(
            code=f"WH{uuid.uuid4().hex[:8]}",
            name=name,
            is_default=False,
            status=1,
            tenant_id=1,
        )
        session.add(warehouse)
        await session.commit()
        return int(warehouse.id)


async def _create_customer(name: str) -> int:
    """ORM 直建启用客户（销售出库的前置数据）。"""
    async with AsyncSessionLocal() as session:
        customer = BdCustomer(
            code=f"CUS{uuid.uuid4().hex[:8]}",
            name=name,
            status=1,
            credit_limit=Decimal("0"),  # 0 = 不启用信用控制
            credit_days=0,
            tenant_id=1,
        )
        session.add(customer)
        await session.commit()
        return int(customer.id)


async def _stock_qty(goods_id: int, warehouse_id: int) -> Decimal:
    """取指定仓库商品账面数量（无库存行视为 0）。"""
    async with AsyncSessionLocal() as session:
        row = await session.scalar(
            select(InvStock.qty).where(
                InvStock.goods_id == goods_id, InvStock.warehouse_id == warehouse_id
            )
        )
    return Decimal(str(row)) if row is not None else Decimal("0")


async def _total_stock(goods_id: int) -> Decimal:
    """取该商品全部仓库的库存合计（总账口径）。"""
    async with AsyncSessionLocal() as session:
        row = await session.scalar(
            select(func.sum(InvStock.qty)).where(InvStock.goods_id == goods_id)
        )
    return Decimal(str(row)) if row is not None else Decimal("0")


async def _flow_ledger() -> list[tuple[str, int, str]]:
    """取全部流水 (flow_type, direction, qty)，按 ID 序验证流水台账。"""
    async with AsyncSessionLocal() as session:
        rows = (
            await session.execute(
                select(InvStockFlow.flow_type, InvStockFlow.direction, InvStockFlow.qty).order_by(
                    InvStockFlow.id
                )
            )
        ).all()
    return [(str(r[0]), int(r[1]), str(r[2])) for r in rows]


async def _cleanup(
    warehouse_ids: list[int],
    customer_ids: list[int],
    supplier_ids: list[int],
) -> None:
    """物理清理：流水/库存/应收应付 → 销售/采购单据 → 客户/供应商/临时仓库。

    本用例单据数量固定，直接按表全量删除，避免逐个记录 ID 遗漏。
    """
    async with AsyncSessionLocal() as session:
        await session.execute(delete(InvStockFlow))
        await session.execute(delete(InvStock))
        await session.execute(delete(FinReceivable))
        await session.execute(delete(FinPayable))
        await session.execute(delete(SalReturnItem))
        await session.execute(delete(SalReturn))
        await session.execute(delete(SalOutboundItem))
        await session.execute(delete(SalOutbound))
        await session.execute(delete(SalOrderItem))
        await session.execute(delete(SalOrder))
        await session.execute(delete(PurInboundItem))
        await session.execute(delete(PurInbound))
        await session.execute(delete(PurOrderItem))
        await session.execute(delete(PurOrder))
        # 调拨/盘点单及其明细
        from app.models.inventory import InvCheck, InvCheckItem, InvTransfer, InvTransferItem

        await session.execute(delete(InvCheckItem))
        await session.execute(delete(InvCheck))
        await session.execute(delete(InvTransferItem))
        await session.execute(delete(InvTransfer))
        if customer_ids:
            await session.execute(delete(BdCustomer).where(BdCustomer.id.in_(customer_ids)))
        if supplier_ids:
            await session.execute(delete(BdSupplier).where(BdSupplier.id.in_(supplier_ids)))
        if warehouse_ids:
            await session.execute(delete(BdWarehouse).where(BdWarehouse.id.in_(warehouse_ids)))
        await session.commit()


async def _e2e_inventory_scenario() -> None:
    """E2E-3 主流程：入库 → 出库 → 退货 → 调拨 → 盘点，逐步核对分仓与总账。"""
    goods_a, _goods_b, unit_id, supplier_id = await _pick_seed()
    sub_wh_id = await _create_warehouse("E2E-3次仓库")
    customer_id = await _create_customer("E2E-3客户")
    today = date.today().isoformat()
    async with _client() as client:
        headers = _auth(await _login_token(client, *ADMIN))
        try:
            # ========== 1. 采购入库 100 → 主仓 100 ==========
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
            resp = await client.post(
                f"{API}/purchase/inbounds/{inbound_id}/confirm", headers=headers
            )
            assert resp.status_code == 200, resp.text
            assert await _stock_qty(goods_a, 1) == Decimal("100"), "入库后主仓应为 100"

            # ========== 2. 销售订单 20 → 审核 → 出库 20 → 主仓 80 ==========
            resp = await client.post(
                f"{API}/sales/orders",
                headers=headers,
                json={
                    "customerId": customer_id,
                    "orderDate": today,
                    "items": [
                        {
                            "goodsId": goods_a,
                            "unitId": unit_id,
                            "qty": "20",
                            "price": "20",
                        }
                    ],
                },
            )
            assert resp.status_code == 200, resp.text
            sal_order_id = int(resp.json()["data"]["id"])
            sal_item_id = int(resp.json()["data"]["items"][0]["id"])
            resp = await client.post(f"{API}/sales/orders/{sal_order_id}/submit", headers=headers)
            assert resp.status_code == 200, resp.text
            resp = await client.post(
                f"{API}/sales/orders/{sal_order_id}/audit",
                headers=headers,
                json={"result": "approved"},
            )
            assert resp.status_code == 200, resp.text
            resp = await client.post(
                f"{API}/sales/outbounds",
                headers=headers,
                json={
                    "orderId": sal_order_id,
                    "warehouseId": 1,
                    "outboundDate": today,
                    "items": [{"orderItemId": sal_item_id, "qty": "20"}],
                },
            )
            assert resp.status_code == 200, resp.text
            outbound = resp.json()["data"]
            outbound_id = int(outbound["id"])
            resp = await client.post(
                f"{API}/sales/outbounds/{outbound_id}/confirm", headers=headers
            )
            assert resp.status_code == 200, resp.text
            assert await _stock_qty(goods_a, 1) == Decimal("80"), "出库后主仓应为 80"

            # ========== 3. 销售退货 2 → 主仓 82 ==========
            resp = await client.post(
                f"{API}/sales/returns",
                headers=headers,
                json={
                    "sourceNo": outbound["outboundNo"],
                    "warehouseId": 1,
                    "returnDate": today,
                    "items": [{"goodsId": goods_a, "qty": "2"}],
                },
            )
            assert resp.status_code == 200, resp.text
            sal_return_id = int(resp.json()["data"]["id"])
            resp = await client.post(
                f"{API}/sales/returns/{sal_return_id}/confirm", headers=headers
            )
            assert resp.status_code == 200, resp.text
            assert await _stock_qty(goods_a, 1) == Decimal("82"), "退货回补后主仓应为 82"

            # ========== 4. 调拨 10 到次仓 → 主仓 72、次仓 10、总库存 82 ==========
            resp = await client.post(
                f"{API}/inventory/transfers",
                headers=headers,
                json={
                    "fromWarehouseId": 1,
                    "toWarehouseId": sub_wh_id,
                    "transferDate": today,
                    "items": [{"goodsId": goods_a, "qty": "10"}],
                },
            )
            assert resp.status_code == 200, resp.text
            transfer = resp.json()["data"]
            transfer_id = int(transfer["id"])
            assert transfer["status"] == 0, "新建调拨单应为草稿"
            resp = await client.post(
                f"{API}/inventory/transfers/{transfer_id}/confirm", headers=headers
            )
            assert resp.status_code == 200, resp.text
            assert await _stock_qty(goods_a, 1) == Decimal("72"), "调拨后主仓应为 72"
            assert await _stock_qty(goods_a, sub_wh_id) == Decimal("10"), "调拨后次仓应为 10"
            assert await _total_stock(goods_a) == Decimal("82"), "调拨不改变总库存"
            # 重复确认调拨 → 409，两仓不变
            resp = await client.post(
                f"{API}/inventory/transfers/{transfer_id}/confirm", headers=headers
            )
            assert resp.status_code == 409, resp.text

            # ========== 5. 盘点主仓实盘 69 → 主仓 69、总库存 79、盘亏流水 -3 ==========
            resp = await client.get(
                # 该预填接口的查询参数为 snake_case warehouse_id（存量接口口径）
                f"{API}/inventory/checks/source",
                params={"warehouse_id": 1},
                headers=headers,
            )
            assert resp.status_code == 200, resp.text
            source = next(i for i in resp.json()["data"]["items"] if i["goodsId"] == goods_a)
            assert Decimal(str(source["bookQty"])) == Decimal("72"), "盘点预填账面应为 72"
            resp = await client.post(
                f"{API}/inventory/checks",
                headers=headers,
                json={
                    "warehouseId": 1,
                    "checkDate": today,
                    "items": [{"goodsId": goods_a, "realQty": "69"}],
                },
            )
            assert resp.status_code == 200, resp.text
            check_id = int(resp.json()["data"]["id"])
            resp = await client.post(f"{API}/inventory/checks/{check_id}/confirm", headers=headers)
            assert resp.status_code == 200, resp.text
            assert await _stock_qty(goods_a, 1) == Decimal("69"), "盘点后主仓应为实盘 69"
            assert await _stock_qty(goods_a, sub_wh_id) == Decimal("10"), "盘点不应影响次仓"
            assert await _total_stock(goods_a) == Decimal("79"), "盘点后总库存应为 79"
            # 重复确认盘点 → 409，库存不变
            resp = await client.post(f"{API}/inventory/checks/{check_id}/confirm", headers=headers)
            assert resp.status_code == 409, resp.text
            assert await _total_stock(goods_a) == Decimal("79")

            # ========== 6. 流水台账全量核对：6 条、类型方向正确、净额 = 总库存 ==========
            ledger = await _flow_ledger()
            expected = [
                ("purchase_in", 1, "100.0000"),
                ("sale_out", -1, "20.0000"),
                ("sale_return", 1, "2.0000"),
                ("transfer_out", -1, "10.0000"),
                ("transfer_in", 1, "10.0000"),
                ("check_loss", -1, "3.0000"),
            ]
            assert ledger == expected, f"流水台账不符: {ledger}"
            # 净变动 = 100 - 20 + 2 - 10 + 10 - 3 = 79，与期末总账一致
            net = sum(Decimal(q) * d for _t, d, q in ledger)
            assert net == await _total_stock(goods_a), "流水净额应等于期末总库存"
        finally:
            await _cleanup([sub_wh_id], [customer_id], [supplier_id])


def test_e2e_inventory_flow() -> None:
    """E2E-3：入库 → 出库 → 退货 → 调拨 → 盘点全链路库存台账一致。"""
    _run(_e2e_inventory_scenario())
