"""N-04 N+1 回归测试：批量聚合方法的口径必须与原逐条方法一致。

修复点：
  1. SalOrderRepository.shipped_amount_map —— 信用占用汇总不再逐单查询；
  2. RoleRepository.list_dept_ids_map —— 角色列表不再逐角色查询。

测试直接比对「批量结果」与「逐条结果」，确保重构没有改变业务口径。
"""

import asyncio
from datetime import date
from decimal import Decimal

from sqlalchemy import delete

from app.db.session import AsyncSessionLocal
from app.models.base_data import BdCustomer
from app.models.sal import SalOrder, SalOutbound
from app.models.sys import SysDept, SysRole, SysRoleDept
from app.repositories.role import RoleRepository
from app.repositories.sal_order import SalOrderRepository

TENANT_ID = 1


def _run(coro):
    return asyncio.run(coro)


async def _seed_orders(session, count: int = 3) -> list[int]:
    """造 count 张订单，前两张各有一张已确认出库单，第三张无出库。"""
    customer = BdCustomer(
        tenant_id=TENANT_ID,
        code=f"N04C{count}",
        name="N04 客户",
        credit_limit=Decimal("0"),
        credit_days=0,
    )
    session.add(customer)
    await session.flush()

    order_ids: list[int] = []
    for index in range(count):
        order = SalOrder(
            tenant_id=TENANT_ID,
            order_no=f"N04SO{index:04d}",
            customer_id=int(customer.id),
            order_date=date(2026, 1, 1),
            status=2,
            total_amount=Decimal("100.00"),
            tax_amount=Decimal("0"),
            discount=Decimal("0"),
        )
        session.add(order)
        await session.flush()
        order_ids.append(int(order.id))

        # 前两张各挂一张已确认出库单，金额不同，便于验证分组聚合
        if index < 2:
            session.add(
                SalOutbound(
                    tenant_id=TENANT_ID,
                    outbound_no=f"N04OB{index:04d}",
                    order_id=int(order.id),
                    customer_id=int(customer.id),
                    warehouse_id=1,
                    outbound_date=date(2026, 1, 2),
                    status=1,
                    total_amount=Decimal(f"{10 * (index + 1)}.00"),
                    tax_amount=Decimal("0"),
                )
            )
    await session.commit()
    return order_ids


async def _cleanup_orders(session, order_ids: list[int]) -> None:
    await session.execute(delete(SalOutbound).where(SalOutbound.order_id.in_(order_ids)))
    await session.execute(delete(SalOrder).where(SalOrder.id.in_(order_ids)))
    await session.execute(delete(BdCustomer).where(BdCustomer.code == "N04C3"))
    await session.commit()


def test_shipped_amount_map_matches_per_order_queries() -> None:
    async def _case() -> None:
        async with AsyncSessionLocal() as session:
            order_ids = await _seed_orders(session)
            try:
                repo = SalOrderRepository(session, tenant_id=TENANT_ID)
                batch = await repo.shipped_amount_map(order_ids)
                for order_id in order_ids:
                    single = await repo.shipped_amount(order_id)
                    assert batch.get(order_id, Decimal("0")) == single, (
                        f"订单 {order_id} 批量口径 {batch.get(order_id)} "
                        f"与逐条口径 {single} 不一致"
                    )
                # 已确认出库单应被聚合，无出库的订单不应出现在结果里
                assert batch[order_ids[0]] == Decimal("10.00")
                assert batch[order_ids[1]] == Decimal("20.00")
                assert order_ids[2] not in batch
            finally:
                await _cleanup_orders(session, order_ids)

    _run(_case())


def test_shipped_amount_map_handles_empty_input() -> None:
    async def _case() -> None:
        async with AsyncSessionLocal() as session:
            repo = SalOrderRepository(session, tenant_id=TENANT_ID)
            assert await repo.shipped_amount_map([]) == {}

    _run(_case())


def test_shipped_amount_map_ignores_unconfirmed_outbound() -> None:
    """草稿出库单（status=0）不得计入已出库金额。"""

    async def _case() -> None:
        async with AsyncSessionLocal() as session:
            order_ids = await _seed_orders(session, count=1)
            try:
                session.add(
                    SalOutbound(
                        tenant_id=TENANT_ID,
                        outbound_no="N04OBDRAFT",
                        order_id=order_ids[0],
                        customer_id=1,
                        warehouse_id=1,
                        outbound_date=date(2026, 1, 3),
                        status=0,
                        total_amount=Decimal("999.00"),
                        tax_amount=Decimal("0"),
                    )
                )
                await session.commit()
                repo = SalOrderRepository(session, tenant_id=TENANT_ID)
                batch = await repo.shipped_amount_map(order_ids)
                assert batch[order_ids[0]] == Decimal("10.00")
            finally:
                await _cleanup_orders(session, order_ids)

    _run(_case())


async def _seed_roles(session, count: int = 3) -> tuple[list[int], list[int]]:
    # 先建两个本租户部门，供数据权限分配引用（外键约束要求真实存在）
    dept_ids: list[int] = []
    for index in range(2):
        dept = SysDept(
            tenant_id=TENANT_ID,
            name=f"N04部门{index}",
            sort=index,
            status=1,
        )
        session.add(dept)
        await session.flush()
        dept_ids.append(int(dept.id))

    role_ids: list[int] = []
    for index in range(count):
        role = SysRole(
            tenant_id=TENANT_ID,
            code=f"N04ROLE{index}",
            name=f"N04 角色{index}",
            data_scope=2,
            status=1,
        )
        session.add(role)
        await session.flush()
        role_ids.append(int(role.id))
        # 只给前两个角色分配部门，验证「未命中角色返回空列表」
        if index < 2:
            session.add(SysRoleDept(role_id=int(role.id), dept_id=dept_ids[index]))
    await session.commit()
    return role_ids, dept_ids


async def _cleanup_roles(session, role_ids: list[int]) -> None:
    await session.execute(delete(SysRoleDept).where(SysRoleDept.role_id.in_(role_ids)))
    await session.execute(delete(SysRole).where(SysRole.id.in_(role_ids)))
    await session.execute(
        delete(SysDept).where(SysDept.name.in_(["N04部门0", "N04部门1", "N04跨租户部门"]))
    )
    await session.commit()


def test_list_dept_ids_map_matches_per_role_queries() -> None:
    async def _case() -> None:
        async with AsyncSessionLocal() as session:
            role_ids, dept_ids = await _seed_roles(session)
            try:
                repo = RoleRepository(session, tenant_id=TENANT_ID)
                batch = await repo.list_dept_ids_map(role_ids)
                for role_id in role_ids:
                    single = await repo.list_dept_ids(role_id)
                    assert batch.get(role_id, []) == single, (
                        f"角色 {role_id} 批量口径 {batch.get(role_id)} "
                        f"与逐条口径 {single} 不一致"
                    )
                assert batch[role_ids[0]] == [dept_ids[0]]
                assert batch[role_ids[1]] == [dept_ids[1]]
                assert role_ids[2] not in batch
            finally:
                await _cleanup_roles(session, role_ids)

    _run(_case())


def test_list_dept_ids_map_handles_empty_input() -> None:
    async def _case() -> None:
        async with AsyncSessionLocal() as session:
            repo = RoleRepository(session, tenant_id=TENANT_ID)
            assert await repo.list_dept_ids_map([]) == {}

    _run(_case())


def test_list_dept_ids_map_excludes_other_tenant_roles() -> None:
    """跨租户角色的部门配置不得串入当前租户结果。"""

    async def _case() -> None:
        async with AsyncSessionLocal() as session:
            dept = SysDept(
                tenant_id=TENANT_ID,
                name="N04跨租户部门",
                sort=9,
                status=1,
            )
            session.add(dept)
            await session.flush()
            dept_id = int(dept.id)

            other_role = SysRole(
                tenant_id=TENANT_ID + 1,
                code="N04OTHER",
                name="N04 其它租户角色",
                data_scope=2,
                status=1,
            )
            session.add(other_role)
            await session.flush()
            other_id = int(other_role.id)
            session.add(SysRoleDept(role_id=other_id, dept_id=dept_id))
            await session.commit()
            try:
                repo = RoleRepository(session, tenant_id=TENANT_ID)
                assert await repo.list_dept_ids_map([other_id]) == {}
            finally:
                await _cleanup_roles(session, [other_id])

    _run(_case())
