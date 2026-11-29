"""费用管理业务逻辑（F-05）：登记即生效的 CRUD、汇总、软删与操作日志。

数据闭环：fin_expense → 费用列表/汇总 → R-05 利润表费用项；不写应付、不生成付款单。
敏感点：金额 > 0、类型/部门/申请人校验、数据范围、乐观锁与同事务操作日志。
"""

from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.data_scope import ScopeContext, allows, apply_scope, resolve_scope
from app.core.exceptions import AppException, ErrorCode
from app.models.finance import FinExpense
from app.models.sys import SysDept, SysDictItem, SysUser
from app.repositories.expense import ExpenseRepository
from app.schemas.expense import (
    ZERO,
    ExpenseCreate,
    ExpenseOut,
    ExpenseQuery,
    ExpenseSummary,
    ExpenseUpdate,
)
from app.services.audit import write_oper_log
from app.utils.bill_no import generate_bill_no
from app.utils.pagination import paginate_result

CENT = Decimal("0.01")


class ExpenseService:
    """费用单：查询 / 新增 / 修改 / 软删。"""

    BIZ_KEY = "fin_expense"
    OPER_MODULE = "财务管理"

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        self._db = db
        self._tenant_id = tenant_id
        self._repo = ExpenseRepository(db, tenant_id=tenant_id)

    # ---------- 查询 ----------

    async def _visible_rows(self, user: SysUser, query: ExpenseQuery) -> list[FinExpense]:
        ctx = await resolve_scope(self._db, user)
        stmt = await apply_scope(self._db, self._repo.build_query(query), FinExpense, ctx)
        return list((await self._db.execute(stmt)).scalars().all())

    async def list_expenses(self, query: ExpenseQuery, user: SysUser) -> Any:
        ctx = await resolve_scope(self._db, user)
        stmt = await apply_scope(self._db, self._repo.build_query(query), FinExpense, ctx)
        rows, total = await self._repo.paginate(stmt, query.page, query.page_size)
        return paginate_result(await self._to_out_list(rows), total, query.page, query.page_size)

    async def get_summary(self, query: ExpenseQuery, user: SysUser) -> ExpenseSummary:
        rows = await self._visible_rows(user, query)
        return ExpenseSummary(
            total_amount=sum((Decimal(str(row.amount)) for row in rows), ZERO),
            count=len(rows),
        )

    async def list_all(self, query: ExpenseQuery, user: SysUser) -> list[ExpenseOut]:
        """导出用：与列表同筛选、同数据范围，不分页。"""
        return await self._to_out_list(await self._visible_rows(user, query))

    async def get_detail(self, expense_id: int, user: SysUser) -> ExpenseOut:
        ctx = await resolve_scope(self._db, user)
        row = await self._get_visible(expense_id, ctx, for_update=False)
        return (await self._to_out_list([row]))[0]

    # ---------- 新增 / 修改 / 删除 ----------

    async def create_expense(
        self, payload: ExpenseCreate, user: SysUser, *, commit: bool = True
    ) -> ExpenseOut:
        try:
            await self._assert_type(payload.type)
            await self._assert_dept(payload.dept_id)
            await self._assert_applicant(payload.applicant_id)
            amount = Decimal(str(payload.amount)).quantize(CENT)
            expense = FinExpense(
                expense_no=await generate_bill_no(self._db, self.BIZ_KEY),
                type=payload.type,
                amount=amount,
                expense_date=payload.expense_date,
                dept_id=payload.dept_id,
                applicant_id=payload.applicant_id,
                status=1,
                remark=payload.remark,
                created_by=user.id,
                updated_by=user.id,
            )
            await self._repo.add(expense)
            await self._write_log(user.id, "新增费用", int(expense.id), str(expense.expense_no))
            result = (await self._to_out_list([expense]))[0]
            if commit:
                await self._db.commit()
            return result
        except Exception:
            if commit:
                await self._db.rollback()
            raise

    async def update_expense(
        self,
        expense_id: int,
        payload: ExpenseUpdate,
        user: SysUser,
        *,
        commit: bool = True,
    ) -> ExpenseOut:
        try:
            ctx = await resolve_scope(self._db, user)
            expense = await self._get_visible(expense_id, ctx, for_update=True)
            data = payload.model_dump(exclude_unset=True)
            if "type" in data and data["type"]:
                await self._assert_type(str(data["type"]))
            if "dept_id" in data and data["dept_id"] is not None:
                await self._assert_dept(int(data["dept_id"]))
            if "applicant_id" in data and data["applicant_id"] is not None:
                await self._assert_applicant(int(data["applicant_id"]))
            if "amount" in data and data["amount"] is not None:
                data["amount"] = Decimal(str(data["amount"])).quantize(CENT)
            version = data.pop("version", None)
            for key, value in data.items():
                setattr(expense, key, value)
            expense.updated_by = user.id
            await self._bump_version(expense, version, user.id)
            await self._write_log(user.id, "修改费用", int(expense.id), str(expense.expense_no))
            result = (await self._to_out_list([expense]))[0]
            if commit:
                await self._db.commit()
            return result
        except Exception:
            if commit:
                await self._db.rollback()
            raise

    async def delete_expense(self, expense_id: int, user: SysUser, *, commit: bool = True) -> None:
        try:
            ctx = await resolve_scope(self._db, user)
            expense = await self._get_visible(expense_id, ctx, for_update=True)
            await self._bump_version(expense, None, user.id)
            expense.is_deleted = True
            expense.updated_by = user.id
            await self._db.flush()
            await self._write_log(user.id, "删除费用", int(expense.id), str(expense.expense_no))
            if commit:
                await self._db.commit()
        except Exception:
            if commit:
                await self._db.rollback()
            raise

    # ---------- 内部辅助 ----------

    async def _assert_type(self, value: str) -> None:
        """费用类型需为启用的 expense_type 字典值。"""
        item = await self._db.scalar(
            select(SysDictItem).where(
                SysDictItem.type_code == "expense_type",
                SysDictItem.value == value,
                SysDictItem.status == 1,
                SysDictItem.is_deleted.is_(False),
            )
        )
        if item is None:
            raise AppException(ErrorCode.VALIDATION_ERROR, "费用类型不存在或已停用")

    async def _assert_dept(self, dept_id: int) -> None:
        dept = await self._db.scalar(
            select(SysDept).where(
                SysDept.id == dept_id,
                SysDept.tenant_id == self._tenant_id,
                SysDept.status == 1,
                SysDept.is_deleted.is_(False),
            )
        )
        if dept is None:
            raise AppException(ErrorCode.VALIDATION_ERROR, "部门不存在或已停用")

    async def _assert_applicant(self, applicant_id: int) -> None:
        user = await self._db.scalar(
            select(SysUser).where(
                SysUser.id == applicant_id,
                SysUser.tenant_id == self._tenant_id,
                SysUser.status == 1,
                SysUser.is_deleted.is_(False),
            )
        )
        if user is None:
            raise AppException(ErrorCode.VALIDATION_ERROR, "申请人不存在或已停用")

    async def _get_visible(
        self, expense_id: int, ctx: ScopeContext, *, for_update: bool
    ) -> FinExpense:
        expense = await self._repo.get_with_lock(expense_id, for_update=for_update)
        if expense is None or expense.is_deleted:
            raise AppException(ErrorCode.NOT_FOUND, "费用单不存在")
        if not await allows(self._db, ctx, created_by=expense.created_by, dept_id=expense.dept_id):
            raise AppException(ErrorCode.FORBIDDEN, "无权访问该费用单")
        return expense

    async def _bump_version(self, expense: FinExpense, expected: int | None, user_id: int) -> None:
        current = int(expense.version)
        if expected is not None and expected != current:
            raise AppException(ErrorCode.CONFLICT, "数据已被他人修改，请刷新后重试")
        result = await self._db.execute(
            update(FinExpense)
            .where(
                FinExpense.id == expense.id,
                FinExpense.tenant_id == self._tenant_id,
                FinExpense.version == current,
            )
            .values(version=current + 1, updated_by=user_id)
            .execution_options(synchronize_session=False)
        )
        if int(result.rowcount or 0) != 1:
            raise AppException(ErrorCode.CONFLICT, "数据已被他人修改，请刷新后重试")

    async def _to_out_list(self, rows: list[FinExpense]) -> list[ExpenseOut]:
        if not rows:
            return []
        dept_names = await self._repo.dept_names(list({int(r.dept_id) for r in rows}))
        user_names = await self._repo.user_names(list({int(r.applicant_id) for r in rows}))
        result: list[ExpenseOut] = []
        for row in rows:
            out = ExpenseOut.model_validate(row).model_copy(
                update={
                    "dept_name": dept_names.get(int(row.dept_id)),
                    "applicant_name": user_names.get(int(row.applicant_id)),
                }
            )
            result.append(out)
        return result

    async def _write_log(
        self, operator_id: int, action: str, expense_id: int, expense_no: str
    ) -> None:
        await write_oper_log(
            self._db,
            tenant_id=self._tenant_id,
            operator_id=operator_id,
            action=action,
            params={"expenseId": expense_id, "expenseNo": expense_no},
            module=self.OPER_MODULE,
        )
