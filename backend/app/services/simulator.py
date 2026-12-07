"""业务模拟器：随机执行真实业务操作并产出 WebSocket 事件（实时数据流功能）。

设计要点：
- 不造假数据：所有操作走现有 Service 层（真实事务），库存、流水、应收应付、
  报表与手工操作口径完全一致，页面上看到的数字都是真实落库结果；
- 每个操作自开独立会话，互不干扰；操作内部失败只回滚当次操作；
- 事件由模拟器自己产出（知道自己做了什么），不给全部业务 Service 埋点。

对外事件类型（前端按 type 分流渲染）：
- document.created / document.audited / document.confirmed：单据创建/审核/确认
- stock.changed：库存变动（入库/出库/调拨）
- finance.updated：应收应付余额变化
- sim.skipped：本轮某操作被业务规则拒绝或无前置数据
- sim.tick：每轮结束的控制帧（携带 ticks / lastTickAt），仅用于刷新页面指标卡
"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from app.core.config import settings
from app.core.exceptions import AppException, ErrorCode
from app.core.simulator import connection_manager, make_event, simulator_state
from app.db.session import AsyncSessionLocal
from app.models.sys import SysUser
from app.repositories.inventory import InventoryRepository
from app.schemas.goods import GoodsOut, GoodsQuery
from app.schemas.inventory import StockQuery
from app.schemas.inventory_transfer import TransferCreate, TransferItemIn
from app.schemas.purchase_inbound import PurInboundCreate, PurInboundItemIn
from app.schemas.purchase_order import (
    PurOrderAudit,
    PurOrderCreate,
    PurOrderItemIn,
    PurOrderQuery,
    PurOrderStatus,
)
from app.schemas.sal_order import (
    SalOrderAudit,
    SalOrderCreate,
    SalOrderItemIn,
    SalOrderQuery,
    SalOrderStatus,
)
from app.schemas.sal_outbound import SalOutboundCreate, SalOutboundItemIn
from app.schemas.warehouse import WarehouseQuery
from app.services.customer import CustomerService
from app.services.goods import GoodsService
from app.services.inventory_transfer import InventoryTransferService
from app.services.purchase_inbound import PurchaseInboundService
from app.services.purchase_order import PurchaseOrderService
from app.services.sal_order import SalOrderService
from app.services.sal_outbound import SalOutboundService
from app.services.supplier import SupplierService
from app.services.warehouse import WarehouseService

logger = logging.getLogger("app.simulator")

# 每轮随机执行的操作数：2 笔既有足够“动感”又不会把库压得太快
OPS_PER_TICK = 2
# 单轮间隔下限（秒）：低于该值禁止，防止压垮数据库
MIN_INTERVAL_SECONDS = 2

# 模拟操作统一备注前缀：业务表 remark 里可一眼识别模拟数据
SIM_REMARK = "模拟器自动执行"


async def _load_admin(session: Any) -> SysUser:
    """取租户 1 的内置 admin 作为模拟操作执行人（数据范围全量，操作日志可识别）。"""
    user = await session.scalar(
        select(SysUser).where(SysUser.username == "admin", SysUser.tenant_id == 1)
    )
    if user is None:
        # 空库未完成种子时不存在 admin，直接抛出让本轮跳过，不中断常驻循环
        raise AppException(ErrorCode.SERVER_ERROR, "模拟器未找到 admin 用户，请先完成数据库初始化")
    return user


async def _load_active_goods(tenant_id: int, session: Any) -> list[GoodsOut]:
    """取启用商品清单，过滤掉未绑定计量单位的行（订单明细 unit_id 必填）。"""
    page = await GoodsService(session, tenant_id).list_goods(
        GoodsQuery(page=1, page_size=100, status=1)
    )
    return [goods for goods in page.items if goods.unit_id is not None]


async def _load_warehouses(tenant_id: int, session: Any) -> list[Any]:
    """取启用仓库清单，供入库/出库/调拨随机选址。"""
    page = await WarehouseService(session, tenant_id).list_warehouses(
        WarehouseQuery(page=1, page_size=100, status=1)
    )
    return page.items


def _price_or_random(cost: Decimal) -> Decimal:
    """采购价优先取商品成本价；成本价为 0 时给一个随机价，避免 0 元单据。"""
    if cost > 0:
        return cost
    return Decimal(str(random.randint(5, 80)))


def _sale_price_or_random(sale: Decimal) -> Decimal:
    """销售价优先取商品销售价；售价为 0 时给一个随机价，避免 0 元单据。"""
    if sale > 0:
        return sale
    return Decimal(str(random.randint(8, 120)))


def _qty_text(value: Any) -> str:
    """数量转展示字符串：Decimal 直接 str，避免 float 精度噪声。"""
    return str(Decimal(str(value)))


async def op_create_purchase_order() -> list[dict[str, Any]]:
    """随机供应商 + 1~3 个商品：创建采购订单 → 提交 → 审核通过。"""
    async with AsyncSessionLocal() as session:
        user = await _load_admin(session)
        tenant_id = int(user.tenant_id)
        suppliers = await SupplierService(session, tenant_id).list_selectable_suppliers()
        goods = await _load_active_goods(tenant_id, session)
        if not suppliers or not goods:
            return [
                make_event(
                    "sim.skipped",
                    {"op": "新建采购订单", "text": "无可选供应商或商品，跳过"},
                )
            ]
        supplier = random.choice(suppliers)
        picks = random.sample(goods, k=min(len(goods), random.randint(1, 3)))
        items = [
            PurOrderItemIn(
                goods_id=g.id,
                unit_id=int(g.unit_id),  # 上面已过滤 unit_id 为空的商品
                qty=Decimal(random.randint(5, 50)),
                price=_price_or_random(g.cost_price),
                tax_rate=Decimal("0"),
            )
            for g in picks
        ]
        service = PurchaseOrderService(session, tenant_id)
        order = await service.create_order(
            PurOrderCreate(
                supplier_id=supplier.id,
                order_date=date.today(),
                items=items,
                remark=SIM_REMARK,
            ),
            user,
        )
        # 创建即草稿，必须先提交到待审才能审核（状态机 0→1→2）
        order = await service.submit_order(order.id, user, version=order.version)
        order = await service.audit_order(
            order.id,
            PurOrderAudit(result="approved", version=order.version),
            user,
        )
        # 事件文案较长，先拼成变量再放进字典，避免单行超过 100 列
        created_text = f"采购订单 {order.order_no} 已创建（{supplier.name}，¥{order.total_amount}）"
        return [
            make_event(
                "document.created",
                {
                    "docType": "采购订单",
                    "docNo": order.order_no,
                    "amount": str(order.total_amount),
                    "party": supplier.name,
                    "text": created_text,
                },
            ),
            make_event(
                "document.audited",
                {
                    "docType": "采购订单",
                    "docNo": order.order_no,
                    "text": f"采购订单 {order.order_no} 审核通过，等待入库",
                },
            ),
        ]


async def op_confirm_purchase_inbound() -> list[dict[str, Any]]:
    """找已审/部分入库且有剩余量的采购订单：建入库单 → 确认（库存+流水+应付联动）。"""
    async with AsyncSessionLocal() as session:
        user = await _load_admin(session)
        tenant_id = int(user.tenant_id)
        order_service = PurchaseOrderService(session, tenant_id)
        # 已审(2)与部分入库(3)都可继续入库，分别取一批候选
        candidates: list[Any] = []
        for status in (PurOrderStatus.APPROVED, PurOrderStatus.PARTIAL_INBOUND):
            page = await order_service.list_orders(
                PurOrderQuery(status=status, page=1, page_size=20), user
            )
            candidates.extend(page.items)
        if not candidates:
            return [
                make_event(
                    "sim.skipped",
                    {"op": "采购入库", "text": "暂无可入库的已审采购订单，跳过"},
                )
            ]
        random.shuffle(candidates)
        warehouses = await _load_warehouses(tenant_id, session)
        if not warehouses:
            return [make_event("sim.skipped", {"op": "采购入库", "text": "无可用仓库，跳过"})]
        inbound_service = PurchaseInboundService(session, tenant_id)
        # 逐单尝试：前置单据可能已被手工处理完，失败回滚后换下一单
        for order_brief in candidates[:4]:
            try:
                detail = await order_service.get_order(order_brief.id, user)
                lines = [it for it in detail.items if Decimal(str(it.remaining_qty)) > 0]
                if not lines:
                    continue
                picks = random.sample(lines, k=min(len(lines), random.randint(1, 2)))
                items = [
                    PurInboundItemIn(
                        order_item_id=it.id,
                        # 入库量不超过剩余可入库量，避免 409
                        qty=min(
                            Decimal(str(it.remaining_qty)),
                            Decimal(random.randint(1, 20)),
                        ),
                    )
                    for it in picks
                ]
                warehouse = random.choice(warehouses)
                inbound = await inbound_service.create_inbound(
                    PurInboundCreate(
                        order_id=detail.id,
                        warehouse_id=warehouse.id,
                        inbound_date=date.today(),
                        items=items,
                        remark=SIM_REMARK,
                    ),
                    user,
                    commit=False,  # 与确认共用一个事务：确认失败则草稿一并回滚
                )
                inbound = await inbound_service.confirm_inbound(inbound.id, user)
                total_qty = sum((Decimal(str(it.qty)) for it in inbound.items), Decimal("0"))
                # 事件文案较长，先拼成变量再放进字典，避免单行超过 100 列
                wh_name = inbound.warehouse_name or ""  # 仓库名可能为空，统一兜底成空串
                delta = _qty_text(total_qty)  # 数量转文本，三处展示文案复用
                created_text = f"采购入库单 {inbound.inbound_no} 已创建（{wh_name}）"
                confirmed_text = f"采购入库单 {inbound.inbound_no} 确认入库，库存 +{delta}"
                stock_text = f"库存增加：{wh_name} +{delta}（采购入库）"
                return [
                    make_event(
                        "document.created",
                        {
                            "docType": "采购入库单",
                            "docNo": inbound.inbound_no,
                            "amount": str(inbound.total_amount),
                            "party": wh_name,
                            "text": created_text,
                        },
                    ),
                    make_event(
                        "document.confirmed",
                        {
                            "docType": "采购入库单",
                            "docNo": inbound.inbound_no,
                            "text": confirmed_text,
                        },
                    ),
                    make_event(
                        "stock.changed",
                        {
                            "flowType": "purchase_in",
                            "direction": 1,
                            "warehouse": wh_name,
                            "deltaQty": delta,
                            "text": stock_text,
                        },
                    ),
                    make_event(
                        "finance.updated",
                        {
                            "payableDelta": str(inbound.total_amount),
                            "text": f"生成应付 ¥{inbound.total_amount}（{inbound.inbound_no}）",
                        },
                    ),
                ]
            except AppException as exc:
                # 业务规则拒绝（单据已被处理/数量超限等）：回滚后尝试下一单
                await session.rollback()
                # rollback 会过期会话内全部 ORM 对象，user 必须重载，
                # 否则下一单 get_order 访问 user.id 时同步懒加载抛 MissingGreenlet
                user = await _load_admin(session)
                logger.info("模拟采购入库跳过订单 %s：%s", order_brief.id, exc.message)
                continue
        return [
            make_event(
                "sim.skipped",
                {"op": "采购入库", "text": "候选订单均无法入库，跳过"},
            )
        ]


async def op_create_sales_order() -> list[dict[str, Any]]:
    """随机客户 + 1~3 个商品：创建销售订单 → 提交 → 审核通过（含信用校验）。"""
    async with AsyncSessionLocal() as session:
        user = await _load_admin(session)
        tenant_id = int(user.tenant_id)
        customers = await CustomerService(session, tenant_id).list_selectable_customers()
        goods = await _load_active_goods(tenant_id, session)
        if not customers or not goods:
            return [
                make_event(
                    "sim.skipped",
                    {"op": "新建销售订单", "text": "无可选客户或商品，跳过"},
                )
            ]
        customer = random.choice(customers)
        picks = random.sample(goods, k=min(len(goods), random.randint(1, 3)))
        items = [
            SalOrderItemIn(
                goods_id=g.id,
                unit_id=int(g.unit_id),
                qty=Decimal(random.randint(5, 40)),
                price=_sale_price_or_random(g.sale_price),
                tax_rate=Decimal("0"),
            )
            for g in picks
        ]
        service = SalOrderService(session, tenant_id)
        try:
            order = await service.create_order(
                SalOrderCreate(
                    customer_id=customer.id,
                    order_date=date.today(),
                    items=items,
                    remark=SIM_REMARK,
                ),
                user,
            )
            order = await service.submit_order(order.id, user, version=order.version)
            order = await service.audit_order(
                order.id,
                SalOrderAudit(result="approved", version=order.version),
                user,
            )
        except AppException as exc:
            # 信用额度不足等业务拒绝：回滚并广播跳过原因，不中断循环
            await session.rollback()
            return [
                make_event(
                    "sim.skipped",
                    {"op": "新建销售订单", "text": f"销售订单被拒：{exc.message}"},
                )
            ]
        # 事件文案较长，先拼成变量再放进字典，避免单行超过 100 列
        created_text = f"销售订单 {order.order_no} 已创建（{customer.name}，¥{order.total_amount}）"
        return [
            make_event(
                "document.created",
                {
                    "docType": "销售订单",
                    "docNo": order.order_no,
                    "amount": str(order.total_amount),
                    "party": customer.name,
                    "text": created_text,
                },
            ),
            make_event(
                "document.audited",
                {
                    "docType": "销售订单",
                    "docNo": order.order_no,
                    "text": f"销售订单 {order.order_no} 审核通过，占用信用额度，等待出库",
                },
            ),
        ]


async def op_confirm_sales_outbound() -> list[dict[str, Any]]:
    """找已审/部分出库且有剩余量的销售订单：建出库单 → 确认（库存+应收联动）。"""
    async with AsyncSessionLocal() as session:
        user = await _load_admin(session)
        tenant_id = int(user.tenant_id)
        order_service = SalOrderService(session, tenant_id)
        candidates: list[Any] = []
        for status in (SalOrderStatus.APPROVED, SalOrderStatus.PARTIAL_OUT):
            page = await order_service.list_orders(
                SalOrderQuery(status=status, page=1, page_size=20), user
            )
            candidates.extend(page.items)
        if not candidates:
            return [
                make_event(
                    "sim.skipped",
                    {"op": "销售出库", "text": "暂无可出库的已审销售订单，跳过"},
                )
            ]
        random.shuffle(candidates)
        warehouses = await _load_warehouses(tenant_id, session)
        if not warehouses:
            return [make_event("sim.skipped", {"op": "销售出库", "text": "无可用仓库，跳过"})]
        outbound_service = SalOutboundService(session, tenant_id)
        # 逐单尝试：仓库库存不足时换订单重试（create 阶段即锁定库存校验）
        for order_brief in candidates[:4]:
            try:
                detail = await order_service.get_order(order_brief.id, user)
                lines = [it for it in detail.items if Decimal(str(it.remaining_qty)) > 0]
                if not lines:
                    continue
                picks = random.sample(lines, k=min(len(lines), random.randint(1, 2)))
                items = [
                    SalOutboundItemIn(
                        order_item_id=it.id,
                        qty=min(
                            Decimal(str(it.remaining_qty)),
                            Decimal(random.randint(1, 15)),
                        ),
                    )
                    for it in picks
                ]
                warehouse = random.choice(warehouses)
                outbound = await outbound_service.create_outbound(
                    SalOutboundCreate(
                        order_id=detail.id,
                        warehouse_id=warehouse.id,
                        outbound_date=date.today(),
                        items=items,
                        remark=SIM_REMARK,
                    ),
                    user,
                    commit=False,  # 与确认共用一个事务：确认失败则草稿一并回滚
                )
                outbound = await outbound_service.confirm_outbound(outbound.id, user)
                total_qty = sum((Decimal(str(it.qty)) for it in outbound.items), Decimal("0"))
                # 事件文案较长，先拼成变量再放进字典，避免单行超过 100 列
                wh_name = outbound.warehouse_name or ""  # 仓库名可能为空，统一兜底成空串
                delta = _qty_text(total_qty)  # 数量转文本，三处展示文案复用
                created_text = f"销售出库单 {outbound.outbound_no} 已创建（{wh_name}）"
                confirmed_text = f"销售出库单 {outbound.outbound_no} 确认出库，库存 -{delta}"
                stock_text = f"库存减少：{wh_name} -{delta}（销售出库）"
                return [
                    make_event(
                        "document.created",
                        {
                            "docType": "销售出库单",
                            "docNo": outbound.outbound_no,
                            "amount": str(outbound.total_amount),
                            "party": wh_name,
                            "text": created_text,
                        },
                    ),
                    make_event(
                        "document.confirmed",
                        {
                            "docType": "销售出库单",
                            "docNo": outbound.outbound_no,
                            "text": confirmed_text,
                        },
                    ),
                    make_event(
                        "stock.changed",
                        {
                            "flowType": "sale_out",
                            "direction": -1,
                            "warehouse": wh_name,
                            "deltaQty": delta,
                            "text": stock_text,
                        },
                    ),
                    make_event(
                        "finance.updated",
                        {
                            "receivableDelta": str(outbound.total_amount),
                            "text": f"生成应收 ¥{outbound.total_amount}（{outbound.outbound_no}）",
                        },
                    ),
                ]
            except AppException as exc:
                # 库存不足/单据状态变化等业务拒绝：回滚后换下一单
                await session.rollback()
                # rollback 会过期会话内全部 ORM 对象，user 必须重载，
                # 否则下一单 get_order 访问 user.id 时同步懒加载抛 MissingGreenlet
                user = await _load_admin(session)
                logger.info("模拟销售出库跳过订单 %s：%s", order_brief.id, exc.message)
                continue
        return [
            make_event(
                "sim.skipped",
                {"op": "销售出库", "text": "候选订单均无法出库（可能库存不足），跳过"},
            )
        ]


async def op_transfer_stock() -> list[dict[str, Any]]:
    """按当前库存行随机挑货：建调拨单 → 确认（两仓库存同时变动 + 2 条流水）。"""
    async with AsyncSessionLocal() as session:
        user = await _load_admin(session)
        tenant_id = int(user.tenant_id)
        warehouses = await _load_warehouses(tenant_id, session)
        if len(warehouses) < 2:
            return [make_event("sim.skipped", {"op": "库存调拨", "text": "仓库不足 2 个，跳过"})]
        # 只挑可用量 > 0 的库存行，保证调出仓有货可调
        stock_rows, _ = await InventoryRepository(session, tenant_id).list_stocks(
            StockQuery(page=1, page_size=50, only_available=True)
        )
        if not stock_rows:
            return [make_event("sim.skipped", {"op": "库存调拨", "text": "无可用库存行，跳过"})]
        row = random.choice(stock_rows)
        from_wh_id = int(row.warehouse_id)
        other_whs = [w for w in warehouses if w.id != from_wh_id]
        if not other_whs:
            return [make_event("sim.skipped", {"op": "库存调拨", "text": "无其它仓库可调入，跳过"})]
        to_wh = random.choice(other_whs)
        # 调拨量不超过该行可用量，避免确认时 409
        qty = min(Decimal(str(row.available_qty)), Decimal(random.randint(1, 10)))
        service = InventoryTransferService(session, tenant_id)
        try:
            transfer = await service.create_transfer(
                TransferCreate(
                    from_warehouse_id=from_wh_id,
                    to_warehouse_id=to_wh.id,
                    transfer_date=date.today(),
                    items=[TransferItemIn(goods_id=int(row.goods_id), qty=qty)],
                    remark=SIM_REMARK,
                ),
                user,
                commit=False,  # 与确认共用一个事务：确认失败则草稿一并回滚
            )
            transfer = await service.confirm_transfer(transfer.id, user)
        except AppException as exc:
            await session.rollback()
            return [
                make_event(
                    "sim.skipped",
                    {"op": "库存调拨", "text": f"调拨被拒：{exc.message}"},
                )
            ]
        from_name = next(w.name for w in warehouses if w.id == from_wh_id)
        # 事件文案较长，先拼成变量再放进字典，避免单行超过 100 列
        delta = _qty_text(qty)  # 调拨量转文本，展示文案复用
        route = f"{from_name} → {to_wh.name}"  # 调拨路径文本，两处展示复用
        stock_text = f"库存调拨：{from_name} -{delta}，{to_wh.name} +{delta}（{row.goods_name}）"
        return [
            make_event(
                "document.created",
                {
                    "docType": "库存调拨单",
                    "docNo": transfer.transfer_no,
                    "party": route,
                    "text": f"调拨单 {transfer.transfer_no} 已创建（{from_name} → {to_wh.name}）",
                },
            ),
            make_event(
                "document.confirmed",
                {
                    "docType": "库存调拨单",
                    "docNo": transfer.transfer_no,
                    "text": f"调拨单 {transfer.transfer_no} 确认，两仓库存已变动",
                },
            ),
            make_event(
                "stock.changed",
                {
                    "flowType": "transfer",
                    "direction": 0,
                    "warehouse": route,
                    "deltaQty": delta,
                    "text": stock_text,
                },
            ),
        ]


# 操作池：每轮随机抽 OPS_PER_TICK 个真实执行
OPERATIONS: tuple[Callable[[], Awaitable[list[dict[str, Any]]]], ...] = (
    op_create_purchase_order,
    op_confirm_purchase_inbound,
    op_create_sales_order,
    op_confirm_sales_outbound,
    op_transfer_stock,
)


async def tick() -> list[dict[str, Any]]:
    """执行一轮模拟：随机抽 2 个操作真实执行，返回本轮全部事件。

    单个操作失败只产生 sim.skipped 事件，绝不让常驻循环中断。
    """
    events: list[dict[str, Any]] = []
    for op in random.sample(OPERATIONS, k=min(OPS_PER_TICK, len(OPERATIONS))):
        try:
            events.extend(await op())
        except AppException as exc:
            # 业务规则拒绝（如信用额度不足）：记录原因继续下一个操作
            events.append(
                make_event("sim.skipped", {"op": op.__name__, "text": f"操作被拒：{exc.message}"})
            )
        except Exception as exc:  # noqa: BLE001 - 常驻循环必须吞掉未预期异常
            logger.exception("模拟操作 %s 执行异常", op.__name__)
            events.append(
                make_event(
                    "sim.skipped",
                    {"op": op.__name__, "text": f"执行异常：{exc}"},
                )
            )
    return events


async def run_simulator() -> None:
    """常驻循环：每间隔 N 秒执行一轮 tick 并广播事件，由 lifespan 启动与取消。"""
    state = simulator_state
    state.running = True
    state.started_at = datetime.now(UTC)
    # 间隔取配置值并夹到下限，防止配置 0/负数把库打爆
    state.interval_seconds = max(MIN_INTERVAL_SECONDS, settings.SIMULATOR_INTERVAL_SECONDS)
    try:
        # 启动后先等一小会儿，让 init_db 与日志落定再开始动数据
        await asyncio.sleep(2)
        while True:
            await asyncio.sleep(state.interval_seconds)
            try:
                events = await tick()
            except Exception as exc:  # noqa: BLE001 - 兜底：记录错误后继续下一轮
                logger.exception("模拟器 tick 异常")
                state.last_error = str(exc)
                events = [make_event("sim.skipped", {"op": "tick", "text": f"本轮异常：{exc}"})]
            for event in events:
                connection_manager.broadcast(event)
            state.ticks += 1
            state.last_tick_at = datetime.now(UTC)
            # 广播本轮控制帧：前端据此刷新「累计轮次/最近执行」指标卡（不进事件流）
            connection_manager.broadcast(
                make_event(
                    "sim.tick",
                    {
                        "ticks": state.ticks,  # 已完成轮次
                        "lastTickAt": state.last_tick_at.isoformat(),  # 本轮完成时间
                    },
                )
            )
            if state.last_error is not None:
                state.last_error = None  # 本轮成功，清掉上一轮错误
    finally:
        # lifespan 取消任务时落到这里，状态灯恢复“未运行”
        state.running = False
