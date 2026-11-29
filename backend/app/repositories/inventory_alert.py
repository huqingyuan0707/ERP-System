"""库存预警数据访问层（I-05）。"""

from datetime import datetime, time
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base_data import BdGoods, BdGoodsCategory, BdWarehouse
from app.models.inventory import InvAlert, InvStock, InvStockFlow
from app.repositories.base import BaseRepository
from app.schemas.inventory_alert import AlertQuery


class InventoryAlertRepository(BaseRepository[InvAlert]):
    """库存预警数据访问（带锁查询、去重查询与只读列表）。"""

    model = InvAlert

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        super().__init__(db, tenant_id=tenant_id)
        self._db = db

    async def get_with_lock(self, alert_id: int, *, for_update: bool) -> InvAlert | None:
        """按 ID 查询预警并可选行锁，带租户与软删过滤。"""
        stmt = select(InvAlert).where(
            InvAlert.id == alert_id,
            InvAlert.tenant_id == self.tenant_id,
            InvAlert.is_deleted.is_(False),
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return await self._db.scalar(stmt)

    async def find_unhandled(
        self,
        warehouse_id: int,
        goods_id: int,
        alert_type: int,
        *,
        for_update: bool = True,
    ) -> InvAlert | None:
        """查询同一仓库+商品+类型下未处理的预警（对应部分唯一索引）。"""
        stmt = select(InvAlert).where(
            InvAlert.tenant_id == self.tenant_id,
            InvAlert.warehouse_id == warehouse_id,
            InvAlert.goods_id == goods_id,
            InvAlert.alert_type == alert_type,
            InvAlert.handled.is_(False),
            InvAlert.is_deleted.is_(False),
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return await self._db.scalar(stmt)

    async def get_goods_thresholds(self, goods_id: int) -> tuple[Decimal, Decimal] | None:
        """读取商品库存上下限；商品不存在/已删除返回 None。"""
        row = (
            await self._db.execute(
                select(BdGoods.stock_lower, BdGoods.stock_upper).where(
                    BdGoods.id == goods_id,
                    BdGoods.tenant_id == self.tenant_id,
                    BdGoods.is_deleted.is_(False),
                )
            )
        ).first()
        if row is None:
            return None
        return Decimal(str(row[0])), Decimal(str(row[1]))

    def build_query(self, query: AlertQuery) -> Select:
        """构建预警列表查询：一次 join 带出仓库、商品、分类名称，避免 N+1。"""
        stmt = (
            select(
                InvAlert.id,
                InvAlert.warehouse_id,
                InvAlert.goods_id,
                InvAlert.alert_type,
                InvAlert.current_qty,
                InvAlert.threshold,
                InvAlert.handled,
                InvAlert.handled_by,
                InvAlert.handled_at,
                InvAlert.trigger_time,
                InvAlert.remark,
                InvAlert.created_at,
                BdWarehouse.name.label("warehouse_name"),
                BdGoods.code.label("goods_code"),
                BdGoods.name.label("goods_name"),
                BdGoods.spec.label("goods_spec"),
                BdGoods.category_id.label("category_id"),
                BdGoodsCategory.name.label("category_name"),
            )
            .join(
                BdWarehouse,
                (InvAlert.warehouse_id == BdWarehouse.id)
                & (BdWarehouse.tenant_id == self.tenant_id)
                & (BdWarehouse.is_deleted.is_(False)),
            )
            .join(
                BdGoods,
                (InvAlert.goods_id == BdGoods.id)
                & (BdGoods.tenant_id == self.tenant_id)
                & (BdGoods.is_deleted.is_(False)),
            )
            .outerjoin(
                BdGoodsCategory,
                (BdGoods.category_id == BdGoodsCategory.id)
                & (BdGoodsCategory.tenant_id == self.tenant_id)
                & (BdGoodsCategory.is_deleted.is_(False)),
            )
            .where(
                InvAlert.tenant_id == self.tenant_id,
                InvAlert.is_deleted.is_(False),
            )
        )

        if query.warehouse_id is not None:
            stmt = stmt.where(InvAlert.warehouse_id == query.warehouse_id)
        if query.goods_id is not None:
            stmt = stmt.where(InvAlert.goods_id == query.goods_id)
        if query.category_id is not None:
            stmt = stmt.where(BdGoods.category_id == query.category_id)
        if query.alert_type is not None:
            stmt = stmt.where(InvAlert.alert_type == query.alert_type)
        if query.handled is not None:
            stmt = stmt.where(InvAlert.handled.is_(query.handled))
        if query.start_date is not None:
            stmt = stmt.where(InvAlert.trigger_time >= datetime.combine(query.start_date, time.min))
        if query.end_date is not None:
            stmt = stmt.where(InvAlert.trigger_time <= datetime.combine(query.end_date, time.max))
        if query.keyword:
            like = f"%{query.keyword}%"
            stmt = stmt.where(
                or_(
                    BdGoods.code.ilike(like),
                    BdGoods.name.ilike(like),
                    InvAlert.remark.ilike(like),
                )
            )

        return stmt.order_by(
            InvAlert.handled.asc(), InvAlert.trigger_time.desc(), InvAlert.id.desc()
        )

    async def paginate(self, stmt: Select, page: int, page_size: int) -> tuple[list[Any], int]:
        """分页查询（自动叠加租户过滤）。"""
        return await self.paginate_rows(stmt, page, page_size)

    async def get_out_row(self, alert_id: int) -> Any:
        """按 ID 取单条带关联名称的查询行。"""
        stmt = self.build_query(AlertQuery()).where(InvAlert.id == alert_id)
        return (await self._db.execute(stmt)).first()

    async def list_stock_reference_rows(self) -> list[Any]:
        """呆滞扫描候选：库存行 + 首次入库 / 最近出库日期。

        优先使用 inv_stock 上的 first_in_date / last_out_date；
        历史数据这两个字段可能为空，用 inv_stock_flow 的聚合值兜底。
        """
        last_out = (
            select(
                InvStockFlow.warehouse_id,
                InvStockFlow.goods_id,
                func.max(InvStockFlow.biz_time).label("last_out_time"),
            )
            .where(
                InvStockFlow.tenant_id == self.tenant_id,
                InvStockFlow.direction == -1,
            )
            .group_by(InvStockFlow.warehouse_id, InvStockFlow.goods_id)
            .subquery()
        )
        first_in = (
            select(
                InvStockFlow.warehouse_id,
                InvStockFlow.goods_id,
                func.min(InvStockFlow.biz_time).label("first_in_time"),
            )
            .where(
                InvStockFlow.tenant_id == self.tenant_id,
                InvStockFlow.direction == 1,
            )
            .group_by(InvStockFlow.warehouse_id, InvStockFlow.goods_id)
            .subquery()
        )
        stmt = (
            select(
                InvStock,
                last_out.c.last_out_time,
                first_in.c.first_in_time,
            )
            .outerjoin(
                last_out,
                and_(
                    last_out.c.warehouse_id == InvStock.warehouse_id,
                    last_out.c.goods_id == InvStock.goods_id,
                ),
            )
            .outerjoin(
                first_in,
                and_(
                    first_in.c.warehouse_id == InvStock.warehouse_id,
                    first_in.c.goods_id == InvStock.goods_id,
                ),
            )
            .where(
                InvStock.tenant_id == self.tenant_id,
                InvStock.is_deleted.is_(False),
            )
            .order_by(InvStock.id)
        )
        return list((await self._db.execute(stmt)).all())
