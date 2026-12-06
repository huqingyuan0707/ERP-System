"""财务报表服务（R-05）：应收/应付/收款/付款/利润五视图，只读。

利润口径（需求条目拆分.md:724-735）：
  - 收入 = 确认出库合计 − 确认退货合计（含税简化口径）
  - 成本 = 出库流水成本 − 退货流水成本
  - 费用 = fin_expense 合计
  - 利润 = 收入 − 成本 − 费用
  - 收入/成本按业务日期归集，费用按费用日期归集；退货不重复扣减。
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.data_scope import apply_scope, resolve_scope
from app.models.base_data import BdCustomer, BdSupplier
from app.models.finance import FinExpense, FinPayable, FinPayment, FinReceipt, FinReceivable
from app.models.inventory import InvStockFlow
from app.models.sal import SalOutbound, SalOutboundItem, SalReturn, SalReturnItem
from app.models.sys import SysUser
from app.schemas.finance_report import (
    ZERO,
    FinanceReportOut,
    FinanceReportQuery,
    FinanceReportTotals,
)


def _as_date(value: object) -> date | None:
    """兼容 ORM Date、datetime 与开发库历史字符串时间。"""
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


class FinanceReportService:
    """财务报表只读取已确认/已登记数据，不写任何业务表。"""

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        self._db = db
        self._tenant_id = tenant_id

    @staticmethod
    def _match_date(query: FinanceReportQuery, day: Any) -> bool:
        if day is None:
            return False
        # 起始日期未设置视为通过，否则当天不得早于起始日
        start_ok = query.start_date is None or day >= query.start_date
        # 截止日期未设置视为通过，否则当天不得晚于截止日
        end_ok = query.end_date is None or day <= query.end_date
        # 两端校验同时通过才落在报表统计区间内
        return start_ok and end_ok

    def _match_keyword(self, query: FinanceReportQuery, *values: Any) -> bool:
        if not query.keyword:
            return True
        needle = query.keyword.strip().lower()
        return any(needle in str(value or "").lower() for value in values)

    async def _apply_common(
        self,
        stmt: Any,
        model: Any,
        query: FinanceReportQuery,
        ctx: Any,
        *,
        party_field: str | None = None,
    ) -> Any:
        """叠加租户/软删之外的数据范围、部门与关键字前置过滤。"""
        stmt = await apply_scope(self._db, stmt, model, ctx)
        if query.dept_id is not None:
            if model is FinExpense:
                stmt = stmt.where(FinExpense.dept_id == query.dept_id)
            else:
                stmt = stmt.join(SysUser, SysUser.id == model.created_by).where(
                    SysUser.dept_id == query.dept_id
                )
        if party_field is not None:
            party_id = query.customer_id if party_field == "customer" else query.supplier_id
            if party_id is not None:
                stmt = stmt.where(getattr(model, f"{party_field}_id") == party_id)
        return stmt

    async def _party_page(
        self,
        user: SysUser,
        query: FinanceReportQuery,
        report_type: str,
    ) -> tuple[list[dict[str, Any]], int, FinanceReportTotals]:
        """往来视图：DB 级过滤 + 分页 + 合计聚合，避免全量取回内存。"""
        ctx = await resolve_scope(self._db, user)
        is_receivable = report_type in {"receivable", "receipt"}
        model = FinReceivable if report_type == "receivable" else FinPayable
        if report_type == "receipt":
            model = FinReceipt
        elif report_type == "payment":
            model = FinPayment
        party = BdCustomer if is_receivable else BdSupplier
        party_field = "customer" if is_receivable else "supplier"
        date_field = (
            model.bill_date
            if report_type in {"receivable", "payable"}
            else model.receipt_date
            if report_type == "receipt"
            else model.payment_date
        )
        no_field = (
            model.source_no
            if report_type in {"receivable", "payable"}
            else model.receipt_no
            if report_type == "receipt"
            else model.payment_no
        )

        base = (
            select(model, party.name)
            .join(party, party.id == getattr(model, f"{party_field}_id"))
            .where(
                model.tenant_id == self._tenant_id,
                model.is_deleted.is_(False),
            )
            .order_by(date_field.desc(), model.id.desc())
        )
        base = await self._apply_common(base, model, query, ctx, party_field=party_field)
        # 将日期与关键字过滤推到 SQL，避免全量取回后在 Python 中过滤
        if query.start_date is not None:
            base = base.where(date_field >= query.start_date)
        if query.end_date is not None:
            base = base.where(date_field <= query.end_date)
        if query.keyword:
            base = base.where(getattr(model, no_field.name).ilike(f"%{query.keyword}%"))

        # 合计行（全量聚合）
        agg = select(
            func.coalesce(func.sum(model.amount), 0),
        ).where(
            model.tenant_id == self._tenant_id,
            model.is_deleted.is_(False),
        )
        agg = await self._apply_common(agg, model, query, ctx, party_field=party_field)
        if query.start_date is not None:
            agg = agg.where(date_field >= query.start_date)
        if query.end_date is not None:
            agg = agg.where(date_field <= query.end_date)
        total_amount = (await self._db.execute(agg)).scalar_one() or ZERO

        # 总数
        count_stmt = select(func.count()).select_from(base.subquery())
        total = (await self._db.execute(count_stmt)).scalar_one()

        # 分页数据
        rows = (
            await self._db.execute(
                base.offset((query.page - 1) * query.page_size).limit(query.page_size)
            )
        ).all()
        items: list[dict[str, Any]] = []
        for entity, party_name in rows:
            day = getattr(entity, date_field.name)
            number = str(getattr(entity, no_field.name))
            amount = Decimal(str(entity.amount))
            if report_type == "receivable":
                item = {
                    "billDate": day.isoformat(),
                    "sourceNo": number,
                    "customerName": party_name,
                    "amount": amount,
                    "receivedAmount": entity.received_amount,
                    "unreceivedAmount": entity.unreceived_amount,
                    "status": entity.status,
                }
            elif report_type == "payable":
                item = {
                    "billDate": day.isoformat(),
                    "sourceNo": number,
                    "supplierName": party_name,
                    "amount": amount,
                    "paidAmount": entity.paid_amount,
                    "unpaidAmount": entity.unpaid_amount,
                    "status": entity.status,
                }
            elif report_type == "receipt":
                item = {
                    "receiptNo": number,
                    "receiptDate": day.isoformat(),
                    "customerName": party_name,
                    "amount": amount,
                    "allocatedAmount": entity.allocated_amount,
                    "unallocatedAmount": entity.unallocated_amount,
                    "method": entity.method or "",
                    "account": entity.account or "",
                }
            else:
                item = {
                    "paymentNo": number,
                    "paymentDate": day.isoformat(),
                    "supplierName": party_name,
                    "amount": amount,
                    "allocatedAmount": entity.allocated_amount,
                    "unallocatedAmount": entity.unallocated_amount,
                    "method": entity.method or "",
                    "account": entity.account or "",
                }
            items.append(item)
        totals = FinanceReportTotals(
            total_amount=Decimal(str(total_amount)),
            row_count=total,
        )
        return items, total, totals

    async def _profit_sources(
        self, user: SysUser, query: FinanceReportQuery
    ) -> tuple[Decimal, set[str]]:
        """可见销售单据收入合计与来源单号集合（成本流水的可见性基准）。"""
        ctx = await resolve_scope(self._db, user)
        revenue = ZERO
        source_nos: set[str] = set()

        out_stmt = (
            select(SalOutbound, SalOutboundItem, BdCustomer.name)
            .join(SalOutboundItem, SalOutboundItem.outbound_id == SalOutbound.id)
            .join(BdCustomer, BdCustomer.id == SalOutbound.customer_id)
            .where(
                SalOutbound.tenant_id == self._tenant_id,
                SalOutbound.is_deleted.is_(False),
                SalOutbound.status == 1,
                SalOutboundItem.is_deleted.is_(False),
            )
        )
        out_stmt = await self._apply_common(
            out_stmt, SalOutbound, query, ctx, party_field="customer"
        )
        for outbound, item, _name in (await self._db.execute(out_stmt)).all():
            if not self._match_date(query, outbound.outbound_date):
                continue
            if not self._match_keyword(query, outbound.outbound_no):
                continue
            revenue += Decimal(str(item.amount))
            source_nos.add(outbound.outbound_no)

        ret_stmt = (
            select(SalReturn, SalReturnItem, BdCustomer.name)
            .join(SalReturnItem, SalReturnItem.return_id == SalReturn.id)
            .join(BdCustomer, BdCustomer.id == SalReturn.customer_id)
            .where(
                SalReturn.tenant_id == self._tenant_id,
                SalReturn.is_deleted.is_(False),
                SalReturn.status == 1,
                SalReturnItem.is_deleted.is_(False),
            )
        )
        ret_stmt = await self._apply_common(ret_stmt, SalReturn, query, ctx, party_field="customer")
        for returned, item, _name in (await self._db.execute(ret_stmt)).all():
            if not self._match_date(query, returned.return_date):
                continue
            if not self._match_keyword(query, returned.return_no, returned.source_no):
                continue
            revenue -= Decimal(str(item.amount))
            source_nos.add(returned.return_no)
            source_nos.add(returned.source_no or returned.return_no)
        return revenue, source_nos

    async def _profit_cost(self, source_nos: set[str], query: FinanceReportQuery) -> Decimal:
        """成本 = 出库流水成本 − 退货流水成本，仅取可见单据来源。"""
        if not source_nos:
            return ZERO
        stmt = select(InvStockFlow).where(
            InvStockFlow.tenant_id == self._tenant_id,
            InvStockFlow.source_no.in_(source_nos),
            InvStockFlow.flow_type.in_(["sale_out", "sale_return"]),
        )
        cost = ZERO
        for row in (await self._db.execute(stmt)).scalars():
            if not self._match_date(query, _as_date(row.biz_time)):
                continue
            value = Decimal(str(row.qty)) * Decimal(str(row.unit_cost))
            cost += value if row.flow_type == "sale_out" else -value
        return cost

    async def _profit_expense(self, user: SysUser, query: FinanceReportQuery) -> Decimal:
        ctx = await resolve_scope(self._db, user)
        stmt = select(FinExpense).where(
            FinExpense.tenant_id == self._tenant_id,
            FinExpense.is_deleted.is_(False),
            FinExpense.status == 1,
        )
        stmt = await self._apply_common(stmt, FinExpense, query, ctx)
        total = ZERO
        for row in (await self._db.execute(stmt)).scalars():
            if not self._match_date(query, row.expense_date):
                continue
            if not self._match_keyword(query, row.expense_no, row.type):
                continue
            total += Decimal(str(row.amount))
        return total

    async def get_report(self, user: SysUser, query: FinanceReportQuery) -> FinanceReportOut:
        if query.report_type == "profit":
            revenue = await self._profit_sources(user, query)
            cost = await self._profit_cost(revenue[1], query)
            expense = await self._profit_expense(user, query)
            profit = revenue[0] - cost - expense
            row = {
                "period": (
                    f"{query.start_date.isoformat()}~{query.end_date.isoformat()}"
                    if query.start_date and query.end_date
                    else "全部期间"
                ),
                "revenue": revenue[0],
                "cost": cost,
                "expense": expense,
                "profit": profit,
                "note": "含税简化口径；收入=出库-退货，成本=出库流水成本-退货流水成本",
            }
            return FinanceReportOut(
                report_type="profit",
                total=1,
                page=query.page,
                page_size=query.page_size,
                items=[row],
                totals=FinanceReportTotals(
                    total_amount=profit,
                    row_count=1,
                    revenue=revenue[0],
                    cost=cost,
                    expense=expense,
                    profit=profit,
                ),
            )

        items, total, totals = await self._party_page(user, query, query.report_type)
        return FinanceReportOut(
            report_type=query.report_type,
            total=total,
            page=query.page,
            page_size=query.page_size,
            items=items,
            totals=totals,
        )
