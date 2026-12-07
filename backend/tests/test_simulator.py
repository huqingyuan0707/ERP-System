"""实时数据流模拟器与 WebSocket 端点回归（本任务新增功能）。

验证三件事：
  1. 模拟操作走真实 Service 落库：采购订单创建、入库确认联动库存流水与应付；
  2. tick() 每轮返回结构合法的事件列表，单个操作失败不抛异常；
  3. WS 端点鉴权链路：无 token 4401、无权限 4403、合法 token 收到 connected 首帧。
"""

import json
import uuid
from typing import Any

from sqlalchemy import delete, func, select
from starlette.testclient import TestClient

from app.db.session import AsyncSessionLocal
from app.main import app
from app.models.base_data import BdSupplier
from app.models.finance import FinPayable, FinReceivable
from app.models.inventory import InvAlert, InvStock, InvStockFlow, InvTransfer, InvTransferItem
from app.models.pur import PurInbound, PurInboundItem, PurOrder, PurOrderItem
from app.models.sal import SalOrder, SalOrderItem, SalOutbound, SalOutboundItem
from app.models.sys import SysPermission, SysRole, SysRolePermission, SysUser, SysUserRole
from app.schemas.purchase_order import PurOrderStatus
from app.services.simulator import (
    op_confirm_purchase_inbound,
    op_create_purchase_order,
    tick,
)
from tests.test_purchase_order import (
    API,
    PASSWORD,
    _client,
    _create_role_user,
    _login_token,
    _run,
)

# tick() 允许产出的全部事件类型（与 services/simulator.py 模块 docstring 的契约一致）
EVENT_TYPES = {
    "document.created",
    "document.audited",
    "document.confirmed",
    "stock.changed",
    "finance.updated",
    "sim.skipped",
}


async def _ensure_supplier() -> int:
    """种子里没有供应商，先建一个供模拟采购下单使用，返回供应商 ID。"""
    async with AsyncSessionLocal() as session:
        supplier = BdSupplier(
            code=f"SIM{uuid.uuid4().hex[:8]}",  # 编码唯一，避免与其它测试数据冲突
            name="模拟器测试供应商",
            status=1,  # 启用状态，否则下单时被停用校验拦截
            tenant_id=1,
        )
        session.add(supplier)
        await session.commit()  # 独立提交，供后续模拟操作的独立会话可见
        return int(supplier.id)


async def _snapshot_ids() -> dict[str, int]:
    """记录各联动表当前最大 ID；测试结束后删除新增行即可还原现场。"""
    tables: tuple[type, ...] = (
        PurOrder,
        PurOrderItem,
        PurInbound,
        PurInboundItem,
        SalOrder,
        SalOrderItem,
        SalOutbound,
        SalOutboundItem,
        InvTransfer,
        InvTransferItem,
        InvStockFlow,
        FinPayable,
        FinReceivable,
        InvAlert,
    )
    snapshot: dict[str, int] = {}
    async with AsyncSessionLocal() as session:
        for model in tables:
            # 取当前最大 ID（空表返回 None 记 0），结束后删 id > 快照值的行
            current = await session.scalar(select(func.max(model.id)))
            snapshot[model.__name__] = int(current or 0)
        # 库存行只增不删的场景之外还有数量原地更新，必须整行快照数值
        stocks = (await session.execute(select(InvStock))).scalars().all()
        for row in stocks:
            snapshot[f"stock:{row.id}"] = (
                int(row.qty),
                int(row.locked_qty),
                int(row.available_qty),
                int(row.avg_cost),
            )
    return snapshot


async def _restore(snapshot: dict[str, int]) -> None:
    """按快照删除测试期间新增的单据/流水/应收应付，并把库存行数值还原。"""
    tables: tuple[type, ...] = (
        InvAlert,
        FinReceivable,
        FinPayable,
        InvStockFlow,
        InvTransferItem,
        InvTransfer,
        SalOutboundItem,
        SalOutbound,
        SalOrderItem,
        SalOrder,
        PurInboundItem,
        PurInbound,
        PurOrderItem,
        PurOrder,
    )
    async with AsyncSessionLocal() as session:
        for model in tables:
            # 子表先删（外键依赖），按 id > 快照值只删本次测试新增的行
            await session.execute(delete(model).where(model.id > snapshot[model.__name__]))
        stocks = (await session.execute(select(InvStock))).scalars().all()
        for row in stocks:
            key = f"stock:{row.id}"
            if key in snapshot:
                # 已有行：还原数量字段（模拟操作只更新数值不新增行时走此分支）
                qty, locked, available, avg_cost = snapshot[key]
                row.qty = qty
                row.locked_qty = locked
                row.available_qty = available
                row.avg_cost = avg_cost
            else:
                # 模拟操作新建的库存行：直接删除
                await session.delete(row)
        await session.commit()


def test_op_create_purchase_order_persists_real_document() -> None:
    """模拟下单真实落库：事件契约正确且订单状态推进到已审。"""

    async def scenario() -> None:
        snapshot = await _snapshot_ids()
        supplier_id = await _ensure_supplier()
        try:
            events = await op_create_purchase_order()
            # 事件信封三件套齐全
            for event in events:
                assert {"type", "at", "data"} <= set(event), event
            order_no = str(events[0]["data"]["docNo"])
            assert events[0]["data"]["docType"] == "采购订单"
            # 断言真实落库：按事件里的单号反查订单，状态应为已审（0草稿→1待审→2已审）
            async with AsyncSessionLocal() as session:
                order = await session.scalar(select(PurOrder).where(PurOrder.order_no == order_no))
                assert order is not None, f"订单未落库: {order_no}"
                assert order.status == PurOrderStatus.APPROVED
                # 模拟数据带统一备注前缀，便于人工在单据列表里识别
                assert order.remark == "模拟器自动执行"
        finally:
            await _restore(snapshot)
            # 供应商是本测试自建的，按 ID 精确删除
            async with AsyncSessionLocal() as session:
                await session.execute(delete(BdSupplier).where(BdSupplier.id == supplier_id))
                await session.commit()

    _run(scenario())


def test_op_confirm_purchase_inbound_links_stock_and_finance() -> None:
    """模拟入库联动：库存流水、应付余额、库存行三者与事件一致。"""

    async def scenario() -> None:
        snapshot = await _snapshot_ids()
        supplier_id = await _ensure_supplier()
        try:
            await op_create_purchase_order()  # 先产一张已审订单作为入库前置
            events = await op_confirm_purchase_inbound()
            types = [e["type"] for e in events]
            # 入库成功必产 4 条事件；候选全失败时产 sim.skipped（本用例前置刚建单，应成功）
            assert "stock.changed" in types and "finance.updated" in types, events
            inbound_no = str(events[0]["data"]["docNo"])
            async with AsyncSessionLocal() as session:
                # 库存流水按入库单号定位，证明流水与单据同源
                flow_count = len(
                    (
                        await session.execute(
                            select(InvStockFlow).where(InvStockFlow.source_no == inbound_no)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert flow_count >= 1, f"入库未写库存流水: {inbound_no}"
                # 应付按入库单号生成，金额大于 0
                payable = await session.scalar(
                    select(FinPayable).where(FinPayable.source_no == inbound_no)
                )
                assert payable is not None and float(payable.amount) > 0
                # 库存行被真实更新：存在可用量大于 0 的行
                stocked = await session.scalar(
                    select(InvStock.id).where(InvStock.available_qty > 0).limit(1)
                )
                assert stocked is not None, "入库后应存在可用库存"
        finally:
            await _restore(snapshot)
            async with AsyncSessionLocal() as session:
                await session.execute(delete(BdSupplier).where(BdSupplier.id == supplier_id))
                await session.commit()

    _run(scenario())


def test_tick_returns_wellformed_events() -> None:
    """tick 随机抽 2 个操作执行：不抛异常，事件类型全部落在契约集合内。"""

    async def scenario() -> None:
        snapshot = await _snapshot_ids()
        try:
            events = await tick()
            # 每个操作至少产出 1 条事件（成功或 sim.skipped），2 个操作至少 2 条
            assert isinstance(events, list) and len(events) >= 2, events
            for event in events:
                assert {"type", "at", "data"} <= set(event), event
                assert event["type"] in EVENT_TYPES, event
        finally:
            await _restore(snapshot)

    _run(scenario())


def test_live_menu_seeded_and_granted_to_admin() -> None:
    """种子菜单 sys:live:list 存在且已授权 admin 角色（否则页面不可见）。"""

    async def scenario() -> None:
        async with AsyncSessionLocal() as session:
            menu = await session.scalar(
                select(SysPermission).where(SysPermission.perm_code == "sys:live:list")
            )
            assert menu is not None, "缺少实时数据流菜单种子"
            assert menu.route_path == "/live"
            # 菜单组件路径由路由推导，前端按 views/live/index.vue 自动匹配
            assert menu.component == "live/index"
            # admin 角色应拿到该权限（_seed_roles 授全部 / _ensure_permissions 幂等补授）
            granted = await session.scalar(
                select(SysRolePermission.role_id)
                .join(SysRole, SysRole.id == SysRolePermission.role_id)
                .where(
                    SysRole.code == "admin",
                    SysRolePermission.permission_id == menu.id,
                )
            )
            assert granted is not None, "admin 角色未获得 sys:live:list"

    _run(scenario())


def test_ws_rejects_missing_token_with_4401() -> None:
    """不带 token 连 WS：握手后以自定义码 4401 关闭（未认证）。"""
    client = TestClient(app)  # 不进 context manager：测试环境不跑 lifespan
    with client.websocket_connect(f"{API}/ws/live") as ws:
        frame = ws.receive()  # 端点先 accept 再 close，客户端在此收到关闭帧
    assert frame["type"] == "websocket.close"
    assert frame["code"] == 4401


def test_ws_rejects_forbidden_user_with_4403() -> None:
    """已登录但无 sys:live:list 权限：以自定义码 4403 关闭（无权限）。"""
    username = f"sim_noperm_{uuid.uuid4().hex[:8]}"
    # 建一个只有商品查看权限的用户（不含 sys:live:list）
    role_id, user_id = _run(_create_role_user(username, None, ["base:goods:list"], 1))
    try:

        async def scenario() -> str:
            async with _client() as client:
                return await _login_token(client, username, PASSWORD)

        token = _run(scenario())
        client = TestClient(app)
        with client.websocket_connect(f"{API}/ws/live?token={token}") as ws:
            frame = ws.receive()
        assert frame["type"] == "websocket.close"
        assert frame["code"] == 4403
    finally:

        async def cleanup() -> None:
            """物理删除测试用户与角色，保持测试库干净。"""
            async with AsyncSessionLocal() as session:
                await session.execute(delete(SysUserRole).where(SysUserRole.user_id == user_id))
                await session.execute(delete(SysUser).where(SysUser.id == user_id))
                await session.execute(
                    delete(SysRolePermission).where(SysRolePermission.role_id == role_id)
                )
                await session.execute(delete(SysRole).where(SysRole.id == role_id))
                await session.commit()

        _run(cleanup())


def test_ws_connected_frame_after_login() -> None:
    """合法 token 连 WS：首帧为 connected，携带模拟器状态与近期事件回放。"""

    async def scenario() -> str:
        async with _client() as client:
            return await _login_token(client, "admin", "admin123")

    token = _run(scenario())
    client = TestClient(app)
    with client.websocket_connect(f"{API}/ws/live?token={token}") as ws:
        message = ws.receive()
    # 首帧是文本帧，内容为统一事件信封
    assert message["type"] == "websocket.send"
    frame: dict[str, Any] = json.loads(message["text"])
    assert frame["type"] == "connected"
    data = frame["data"]
    # 模拟器状态字段齐全：运行状态、间隔、轮次、近期事件回放
    assert isinstance(data["simRunning"], bool)
    assert isinstance(data["intervalSeconds"], int)
    assert isinstance(data["ticks"], int)
    assert isinstance(data["recentEvents"], list)
