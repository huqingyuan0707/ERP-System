"""库存盘点数据访问层。"""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base_data import BdGoods, BdWarehouse
from app.models.inventory import InvCheck, InvCheckItem
from app.repositories.base import BaseRepository
from app.schemas.inventory_check import CheckQuery


class InventoryCheckRepository(BaseRepository[InvCheck]):
    """库存盘点数据访问（带行锁查询与只读查询）。"""

    model = InvCheck

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        super().__init__(db, tenant_id=tenant_id)
        self._db = db

    async def get_with_lock(self, check_id: int, *, for_update: bool) -> InvCheck | None:
        """按 ID 查询盘点单并可选行锁，带租户与软删过滤。"""
        stmt = select(InvCheck).where(
            InvCheck.id == check_id,
            InvCheck.tenant_id == self.tenant_id,
            InvCheck.is_deleted.is_(False),
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return await self._db.scalar(stmt)

    async def list_items(self, check_ids: list[int]) -> dict[int, list[InvCheckItem]]:
        """批量查询明细，按 check_id 建立索引。"""
        if not check_ids:
            return {}
        stmt = (
            select(InvCheckItem)
            .where(
                InvCheckItem.check_id.in_(check_ids),
                InvCheckItem.tenant_id == self.tenant_id,
                InvCheckItem.is_deleted.is_(False),
            )
            .order_by(InvCheckItem.id)
        )
        rows = (await self._db.execute(stmt)).scalars().all()
        result: dict[int, list[InvCheckItem]] = {}
        for row in rows:
            result.setdefault(int(row.check_id), []).append(row)
        return result

    async def soft_delete_items(self, check_id: int, operator_id: int) -> None:
        """软删明细行。"""
        from sqlalchemy import update

        await self._db.execute(
            update(InvCheckItem)
            .where(
                InvCheckItem.check_id == check_id,
                InvCheckItem.tenant_id == self.tenant_id,
                InvCheckItem.is_deleted.is_(False),
            )
            .values(is_deleted=True, updated_by=operator_id)
            .execution_options(synchronize_session=False)
        )
        await self._db.flush()

    def build_query(self, query: CheckQuery) -> Select:
        """构建盘点单列表查询：一次 join 带出仓库名称，避免 N+1。"""
        stmt = (
            select(
                InvCheck.id,
                InvCheck.check_no,
                InvCheck.warehouse_id,
                InvCheck.check_date,
                InvCheck.status,
                InvCheck.adjust_by,
                InvCheck.total_diff_qty,
                InvCheck.total_diff_amount,
                InvCheck.remark,
                InvCheck.created_by,
                InvCheck.created_at,
                InvCheck.version,
                BdWarehouse.name.label("warehouse_name"),
            )
            .join(
                BdWarehouse,
                (InvCheck.warehouse_id == BdWarehouse.id)
                & (BdWarehouse.tenant_id == self.tenant_id)
                & (BdWarehouse.is_deleted.is_(False)),
                isouter=False,
            )
            .where(
                InvCheck.tenant_id == self.tenant_id,
                InvCheck.is_deleted.is_(False),
            )
        )

        if query.warehouse_id is not None:
            stmt = stmt.where(InvCheck.warehouse_id == query.warehouse_id)
        if query.goods_id is not None:
            from app.models.inventory import InvCheckItem

            stmt = stmt.where(
                InvCheck.id.in_(
                    select(InvCheckItem.check_id).where(
                        InvCheckItem.goods_id == query.goods_id,
                        InvCheckItem.tenant_id == self.tenant_id,
                        InvCheckItem.is_deleted.is_(False),
                    )
                )
            )
        if query.status is not None:
            stmt = stmt.where(InvCheck.status == query.status)
        if query.start_date is not None:
            stmt = stmt.where(InvCheck.check_date >= query.start_date)
        if query.end_date is not None:
            stmt = stmt.where(InvCheck.check_date <= query.end_date)
        if query.keyword:
            like = f"%{query.keyword}%"
            stmt = stmt.where(InvCheck.check_no.ilike(like))

        return stmt.order_by(InvCheck.created_at.desc())

    async def paginate(self, stmt: Select, page: int, page_size: int) -> tuple[list[Any], int]:
        """分页查询（自动叠加租户过滤）。"""
        return await self.paginate_rows(stmt, page, page_size)

    async def lock_for_write(self) -> None:
        """将盘点单写操作串行化，防止并发生成重复单号。

        对盘点主表加行锁（SELECT ... FOR UPDATE 取第一行），确保
        取号与单号查重在同一事务内串行执行。
        """
        await self._db.execute(
            select(InvCheck.id)
            .where(InvCheck.tenant_id == self.tenant_id)
            .limit(1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
