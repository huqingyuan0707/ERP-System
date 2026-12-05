"""库存报表服务（R-04）：余额/流水/预警/呆滞四视图，只读且叠加数据范围。

口径（需求条目拆分.md:711-723）：
  - balance 来自 inv_stock，与 I-01 实时库存一致：金额=Σ(qty×avg_cost)；
  - flow 来自 inv_stock_flow，与 I-02 流水一致；
  - alert 来自 inv_alert（未处理优先）；
  - aged：超过配置天数（inv.aged_days，默认 90）无出库，无出库记录时按首次入库日期；
  - 合计基于全量筛选结果，不受分页影响。
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Numeric, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.data_scope import apply_scope, resolve_scope
from app.models.base_data import BdGoods, BdUnit, BdWarehouse
from app.models.inventory import InvAlert, InvStock, InvStockFlow
from app.models.sys import SysUser
from app.schemas.inventory_report import (
    ZERO,
    InventoryReportOut,
    InventoryReportQuery,
    InventoryReportTotals,
)


DEFAULT_AGED_DAYS = 90


def _as_date(value: object) -> date | None:
    """把 ORM 取回的业务时间归一成日期，兼容 SQLite 字符串与短时区写法。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) >= 3 and text[-3] in {"+", "-"} and text[-2:].isdigit():
        text = f"{text[:-3]}{text[-3:]}:00"
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None


class InventoryReportService:
    """只读取库存相关表，不写任何业务数据。"""

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        self._db = db
        self._tenant_id = tenant_id

    async def _aged_days(self) -> int:
        return DEFAULT_AGED_DAYS

    def _base_where(self, query: InventoryReportQuery, model: Any) -> list[Any]:
        conditions = [model.tenant_id == self._tenant_id]
        if query.warehouse_id is not None:
            conditions.append(model.warehouse_id == query.warehouse_id)
        if query.goods_id is not None:
            conditions.append(model.goods_id == query.goods_id)
        return conditions

    async def _balance_page(
        self, user: SysUser, query: InventoryReportQuery
    ) -> tuple[list[dict[str, Any]], int, InventoryReportTotals]:
        """余额视图：DB 级分页 + 合计聚合，避免全量取回内存。"""
        ctx = await resolve_scope(self._db, user)
        amount = func.cast(func.round(InvStock.qty * InvStock.avg_cost, 2), Numeric(18, 2)).label(
            "amount"
        )
        base = (
            select(
                InvStock.id,
                BdWarehouse.code.label("warehouse_code"),
                BdWarehouse.name.label("warehouse_name"),
                BdGoods.code.label("goods_code"),
                BdGoods.name.label("goods_name"),
                BdGoods.spec.label("goods_spec"),
                BdUnit.name.label("unit_name"),
                InvStock.qty,
                InvStock.locked_qty,
                InvStock.available_qty,
                InvStock.avg_cost,
                amount,
            )
            .join(BdGoods, BdGoods.id == InvStock.goods_id)
            .join(BdWarehouse, BdWarehouse.id == InvStock.warehouse_id)
            .outerjoin(BdUnit, BdUnit.id == BdGoods.unit_id)
            .where(
                InvStock.tenant_id == self._tenant_id,
                InvStock.is_deleted.is_(False),
                BdGoods.tenant_id == self._tenant_id,
                BdGoods.is_deleted.is_(False),
                BdWarehouse.tenant_id == self._tenant_id,
                BdWarehouse.is_deleted.is_(False),
            )
        )
        base = await apply_scope(self._db, base, InvStock, ctx)
        if query.warehouse_id is not None:
            base = base.where(InvStock.warehouse_id == query.warehouse_id)
        if query.goods_id is not None:
            base = base.where(InvStock.goods_id == query.goods_id)
        if query.category_id is not None:
            base = base.where(BdGoods.category_id == query.category_id)
        if query.keyword:
            like = f"%{query.keyword}%"
            base = base.where(
                (BdGoods.code.ilike(like))
                | (BdGoods.name.ilike(like))
                | (BdGoods.barcode.ilike(like))
            )

        # 合计行（全量聚合，不受限页影响）
        agg = (
            select(
                func.coalesce(func.sum(InvStock.qty), 0),
                func.coalesce(func.sum(InvStock.qty * InvStock.avg_cost), 0),
            )
            .select_from(InvStock)
            .where(
                InvStock.tenant_id == self._tenant_id,
                InvStock.is_deleted.is_(False),
            )
        )
        agg = await apply_scope(self._db, agg, InvStock, ctx)
        if query.warehouse_id is not None:
            agg = agg.where(InvStock.warehouse_id == query.warehouse_id)
        if query.goods_id is not None:
            agg = agg.where(InvStock.goods_id == query.goods_id)
        if query.category_id is not None:
            agg = agg.join(BdGoods, BdGoods.id == InvStock.goods_id).where(
                BdGoods.category_id == query.category_id
            )
        if query.keyword:
            like = f"%{query.keyword}%"
            agg = agg.join(BdGoods, BdGoods.id == InvStock.goods_id).where(
                (BdGoods.code.ilike(like))
                | (BdGoods.name.ilike(like))
                | (BdGoods.barcode.ilike(like))
            )
        agg_row = (await self._db.execute(agg)).one()

        # 总数
        count_stmt = select(func.count()).select_from(base.subquery())
        total = (await self._db.execute(count_stmt)).scalar_one()

        # 分页数据
        rows = (
            await self._db.execute(
                base.order_by(InvStock.id.desc())
                .offset((query.page - 1) * query.page_size)
                .limit(query.page_size)
            )
        ).all()
        items = [
            {
                "warehouseCode": row.warehouse_code,
                "warehouseName": row.warehouse_name,
                "goodsCode": row.goods_code,
                "goodsName": row.goods_name,
                "goodsSpec": row.goods_spec,
                "unitName": row.unit_name,
                "qty": row.qty,
                "lockedQty": row.locked_qty,
                "availableQty": row.available_qty,
                "avgCost": row.avg_cost,
                "amount": row.amount,
            }
            for row in rows
        ]
        totals = InventoryReportTotals(
            total_qty=Decimal(str(agg_row[0] or 0)),
            total_amount=Decimal(str(agg_row[1] or 0)),
            row_count=total,
        )
        return items, total, totals

    async def _flow_page(
        self, user: SysUser, query: InventoryReportQuery
    ) -> tuple[list[dict[str, Any]], int, InventoryReportTotals]:
        """流水视图：DB 级分页 + 合计聚合，避免 10 万行全量取回。"""
        ctx = await resolve_scope(self._db, user)
        base = (
            select(
                InvStockFlow.id,
                InvStockFlow.biz_time,
                InvStockFlow.flow_type,
                InvStockFlow.direction,
                InvStockFlow.qty,
                InvStockFlow.before_qty,
                InvStockFlow.after_qty,
                InvStockFlow.unit_cost,
                InvStockFlow.source_type,
                InvStockFlow.source_no,
                BdWarehouse.name.label("warehouse_name"),
                BdGoods.code.label("goods_code"),
                BdGoods.name.label("goods_name"),
            )
            .outerjoin(BdWarehouse, BdWarehouse.id == InvStockFlow.warehouse_id)
            .outerjoin(BdGoods, BdGoods.id == InvStockFlow.goods_id)
            .where(InvStockFlow.tenant_id == self._tenant_id)
        )
        base = await apply_scope(self._db, base, InvStockFlow, ctx)
        if query.warehouse_id is not None:
            base = base.where(InvStockFlow.warehouse_id == query.warehouse_id)
        if query.goods_id is not None:
            base = base.where(InvStockFlow.goods_id == query.goods_id)
        if query.category_id is not None:
            base = base.where(BdGoods.category_id == query.category_id)
        # dev/prod 中 biz_time 可能是字符串列，使用 ISO 字符串边界兼容两种存储
        if query.start_date is not None:
            base = base.where(InvStockFlow.biz_time >= query.start_date.isoformat())
        if query.end_date is not None:
            end_exclusive = (query.end_date + timedelta(days=1)).isoformat()
            base = base.where(InvStockFlow.biz_time < end_exclusive)
        if query.keyword:
            like = f"%{query.keyword}%"
            base = base.where((BdGoods.code.ilike(like)) | (BdGoods.name.ilike(like)))

        # 合计行（全量聚合）
        agg = select(
            func.coalesce(func.sum(InvStockFlow.qty * InvStockFlow.direction), 0),
            func.coalesce(
                func.sum(InvStockFlow.qty * InvStockFlow.unit_cost * InvStockFlow.direction), 0
            ),
        ).where(InvStockFlow.tenant_id == self._tenant_id)
        agg = await apply_scope(self._db, agg, InvStockFlow, ctx)
        if query.warehouse_id is not None:
            agg = agg.where(InvStockFlow.warehouse_id == query.warehouse_id)
        if query.goods_id is not None:
            agg = agg.where(InvStockFlow.goods_id == query.goods_id)
        if query.start_date is not None:
            agg = agg.where(InvStockFlow.biz_time >= query.start_date.isoformat())
        if query.end_date is not None:
            end_exclusive = (query.end_date + timedelta(days=1)).isoformat()
            agg = agg.where(InvStockFlow.biz_time < end_exclusive)
        agg_row = (await self._db.execute(agg)).one()

        # 总数
        count_stmt = select(func.count()).select_from(base.subquery())
        total = (await self._db.execute(count_stmt)).scalar_one()

        # 分页数据
        rows = (
            await self._db.execute(
                base.order_by(InvStockFlow.biz_time.desc(), InvStockFlow.id.desc())
                .offset((query.page - 1) * query.page_size)
                .limit(query.page_size)
            )
        ).all()
        items = [
            {
                "bizTime": row.biz_time,
                "flowType": row.flow_type,
                "direction": row.direction,
                "warehouseName": row.warehouse_name,
                "goodsCode": row.goods_code,
                "goodsName": row.goods_name,
                "qty": row.qty,
                "beforeQty": row.before_qty,
                "afterQty": row.after_qty,
                "unitCost": row.unit_cost,
                "amount": (
                    Decimal(str(row.qty))
                    * Decimal(str(row.unit_cost))
                    * Decimal(str(row.direction))
                ),
                "sourceNo": row.source_no,
            }
            for row in rows
        ]
        totals = InventoryReportTotals(
            total_qty=Decimal(str(agg_row[0] or 0)),
            total_amount=Decimal(str(agg_row[1] or 0)),
            row_count=total,
        )
        return items, total, totals

    async def _alert_page(
        self, user: SysUser, query: InventoryReportQuery
    ) -> tuple[list[dict[str, Any]], int, InventoryReportTotals]:
        """预警视图：DB 级分页 + 合计聚合。"""
        ctx = await resolve_scope(self._db, user)
        base = (
            select(
                InvAlert.id,
                InvAlert.alert_type,
                InvAlert.current_qty,
                InvAlert.threshold,
                InvAlert.handled,
                InvAlert.trigger_time,
                BdWarehouse.name.label("warehouse_name"),
                BdGoods.code.label("goods_code"),
                BdGoods.name.label("goods_name"),
                (InvStock.qty * InvStock.avg_cost).label("amount"),
            )
            .outerjoin(BdWarehouse, BdWarehouse.id == InvAlert.warehouse_id)
            .outerjoin(BdGoods, BdGoods.id == InvAlert.goods_id)
            .outerjoin(
                InvStock,
                (InvStock.warehouse_id == InvAlert.warehouse_id)
                & (InvStock.goods_id == InvAlert.goods_id)
                & (InvStock.tenant_id == self._tenant_id),
            )
            .where(InvAlert.tenant_id == self._tenant_id)
        )
        base = await apply_scope(self._db, base, InvAlert, ctx)
        if query.warehouse_id is not None:
            base = base.where(InvAlert.warehouse_id == query.warehouse_id)
        if query.goods_id is not None:
            base = base.where(InvAlert.goods_id == query.goods_id)
        if query.category_id is not None:
            base = base.where(BdGoods.category_id == query.category_id)

        agg = (
            select(
                func.coalesce(func.sum(InvAlert.current_qty), 0),
                func.coalesce(func.sum(InvStock.qty * InvStock.avg_cost), 0),
            )
            .select_from(InvAlert)
            .outerjoin(
                InvStock,
                (InvStock.warehouse_id == InvAlert.warehouse_id)
                & (InvStock.goods_id == InvAlert.goods_id)
                & (InvStock.tenant_id == self._tenant_id),
            )
            .where(InvAlert.tenant_id == self._tenant_id)
        )
        agg = await apply_scope(self._db, agg, InvAlert, ctx)
        if query.warehouse_id is not None:
            agg = agg.where(InvAlert.warehouse_id == query.warehouse_id)
        if query.goods_id is not None:
            agg = agg.where(InvAlert.goods_id == query.goods_id)
        agg_row = (await self._db.execute(agg)).one()

        count_stmt = select(func.count()).select_from(base.subquery())
        total = (await self._db.execute(count_stmt)).scalar_one()

        rows = (
            await self._db.execute(
                base.order_by(InvAlert.trigger_time.desc())
                .offset((query.page - 1) * query.page_size)
                .limit(query.page_size)
            )
        ).all()
        type_names = {1: "低于下限", 2: "高于上限", 3: "呆滞"}
        items = [
            {
                "warehouseName": row.warehouse_name,
                "goodsCode": row.goods_code,
                "goodsName": row.goods_name,
                "alertType": type_names.get(int(row.alert_type), "未知"),
                "currentQty": row.current_qty,
                "threshold": row.threshold,
                "handled": bool(row.handled),
                "triggerTime": row.trigger_time,
                "amount": row.amount or ZERO,
            }
            for row in rows
        ]
        totals = InventoryReportTotals(
            total_qty=Decimal(str(agg_row[0] or 0)),
            total_amount=Decimal(str(agg_row[1] or 0)),
            row_count=total,
        )
        return items, total, totals

    async def _aged_rows(self, user: SysUser, query: InventoryReportQuery) -> list[dict[str, Any]]:
        """呆滞库存：超过配置天数无出库；无出库时按首次入库日期起算。"""
        ctx = await resolve_scope(self._db, user)
        aged_days = await self._aged_days()
        last_out = (
            select(
                InvStockFlow.warehouse_id,
                InvStockFlow.goods_id,
                func.max(InvStockFlow.biz_time).label("last_out"),
            )
            .where(
                InvStockFlow.tenant_id == self._tenant_id,
                InvStockFlow.direction == -1,
                InvStockFlow.flow_type == "sale_out",
            )
            .group_by(InvStockFlow.warehouse_id, InvStockFlow.goods_id)
            .subquery()
        )
        first_in = (
            select(
                InvStockFlow.warehouse_id,
                InvStockFlow.goods_id,
                func.min(InvStockFlow.biz_time).label("first_in"),
            )
            .where(
                InvStockFlow.tenant_id == self._tenant_id,
                InvStockFlow.direction == 1,
                InvStockFlow.flow_type == "purchase_in",
            )
            .group_by(InvStockFlow.warehouse_id, InvStockFlow.goods_id)
            .subquery()
        )
        reference: ColumnElement[Any] = func.coalesce(last_out.c.last_out, first_in.c.first_in)
        stmt: Select = (
            select(
                InvStock.id,
                BdWarehouse.name.label("warehouse_name"),
                BdGoods.code.label("goods_code"),
                BdGoods.name.label("goods_name"),
                InvStock.qty,
                InvStock.avg_cost,
                (InvStock.qty * InvStock.avg_cost).label("amount"),
                reference.label("reference_time"),
            )
            .join(BdGoods, BdGoods.id == InvStock.goods_id)
            .join(BdWarehouse, BdWarehouse.id == InvStock.warehouse_id)
            .outerjoin(
                last_out,
                (last_out.c.warehouse_id == InvStock.warehouse_id)
                & (last_out.c.goods_id == InvStock.goods_id),
            )
            .outerjoin(
                first_in,
                (first_in.c.warehouse_id == InvStock.warehouse_id)
                & (first_in.c.goods_id == InvStock.goods_id),
            )
            .where(
                InvStock.tenant_id == self._tenant_id,
                InvStock.qty > 0,
                reference.is_not(None),
            )
        )
        stmt = await apply_scope(self._db, stmt, InvStock, ctx)
        if query.warehouse_id is not None:
            stmt = stmt.where(InvStock.warehouse_id == query.warehouse_id)
        if query.goods_id is not None:
            stmt = stmt.where(InvStock.goods_id == query.goods_id)
        if query.category_id is not None:
            stmt = stmt.where(BdGoods.category_id == query.category_id)
        rows = (await self._db.execute(stmt)).all()
        result = []
        for row in rows:
            ref_day = _as_date(row.reference_time)
            days = (date.today() - ref_day).days if ref_day else 0
            if days < aged_days:
                continue
            result.append(
                {
                    "warehouseName": row.warehouse_name,
                    "goodsCode": row.goods_code,
                    "goodsName": row.goods_name,
                    "lastOutDate": str(ref_day),
                    "agedDays": days,
                    "qty": row.qty,
                    "avgCost": row.avg_cost,
                    "amount": row.amount,
                }
            )
        result.sort(key=lambda item: item["agedDays"], reverse=True)
        return result

    @staticmethod
    def _totals(rows: list[dict[str, Any]], report_type: str) -> InventoryReportTotals:
        if report_type == "balance":
            qty = sum((Decimal(str(r["qty"])) for r in rows), ZERO)
            amount = sum((Decimal(str(r["amount"] or 0)) for r in rows), ZERO)
        elif report_type == "flow":
            qty = sum(
                (Decimal(str(r["qty"])) * Decimal(str(r["direction"])) for r in rows),
                ZERO,
            )
            amount = sum((Decimal(str(r["amount"] or 0)) for r in rows), ZERO)
        else:
            qty = sum((Decimal(str(r.get("currentQty", r.get("qty", 0)) or 0)) for r in rows), ZERO)
            amount = sum((Decimal(str(r.get("amount", 0) or 0)) for r in rows), ZERO)
        return InventoryReportTotals(total_qty=qty, total_amount=amount, row_count=len(rows))

    async def get_report(self, user: SysUser, query: InventoryReportQuery) -> InventoryReportOut:
        if query.report_type == "balance":
            items, total, totals = await self._balance_page(user, query)
        elif query.report_type == "flow":
            items, total, totals = await self._flow_page(user, query)
        elif query.report_type == "alert":
            items, total, totals = await self._alert_page(user, query)
        else:
            # aged 视图结果集小，保持原有 Python 过滤逻辑
            rows = await self._aged_rows(user, query)
            total = len(rows)
            start = (query.page - 1) * query.page_size
            items = rows[start : start + query.page_size]
            totals = self._totals(rows, "alert")
        return InventoryReportOut(
            report_type=query.report_type,
            total=total,
            page=query.page,
            page_size=query.page_size,
            items=items,
            totals=totals,
        )
