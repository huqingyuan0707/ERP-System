"""费用管理数据访问（F-05）：筛选、行锁与部门/申请人名称批量查询。"""

from sqlalchemy import Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.finance import FinExpense
from app.models.sys import SysDept, SysUser
from app.repositories.base import BaseRepository
from app.schemas.expense import ExpenseQuery


class ExpenseRepository(BaseRepository[FinExpense]):
    """封装 fin_expense 查询；事务边界与数据范围由 Service 负责。"""

    model = FinExpense

    def __init__(self, db: AsyncSession, tenant_id: int | None = None) -> None:
        super().__init__(db, tenant_id=tenant_id)

    async def get_with_lock(
        self, expense_id: int, *, for_update: bool = False
    ) -> FinExpense | None:
        """按主键取费用单；for_update=True 时加行锁，用于修改/删除。"""
        stmt = (
            select(FinExpense)
            .where(FinExpense.id == expense_id)
            .execution_options(populate_existing=True)
        )
        if for_update:
            stmt = stmt.with_for_update()
        stmt = self._apply_tenant_filter(stmt)
        return (await self.db.execute(stmt)).scalar_one_or_none()

    def build_query(self, query: ExpenseQuery) -> Select:
        """组合类型/部门/申请人/日期/关键字筛选；租户与数据范围由 Service 追加。"""
        stmt = select(FinExpense).where(FinExpense.is_deleted.is_(False))
        if query.type:
            stmt = stmt.where(FinExpense.type == query.type)
        if query.dept_id is not None:
            stmt = stmt.where(FinExpense.dept_id == query.dept_id)
        if query.applicant_id is not None:
            stmt = stmt.where(FinExpense.applicant_id == query.applicant_id)
        if query.expense_date_start is not None:
            stmt = stmt.where(FinExpense.expense_date >= query.expense_date_start)
        if query.expense_date_end is not None:
            stmt = stmt.where(FinExpense.expense_date <= query.expense_date_end)
        if query.keyword:
            like = f"%{query.keyword}%"
            stmt = stmt.where(or_(FinExpense.expense_no.ilike(like), FinExpense.remark.ilike(like)))
        return stmt.order_by(FinExpense.expense_date.desc(), FinExpense.id.desc())

    async def dept_names(self, ids: list[int]) -> dict[int, str]:
        """批量解析部门名称。"""
        if not ids:
            return {}
        stmt = select(SysDept.id, SysDept.name).where(
            SysDept.id.in_(ids), SysDept.is_deleted.is_(False)
        )
        return {int(row[0]): str(row[1]) for row in (await self.db.execute(stmt)).all()}

    async def user_names(self, ids: list[int]) -> dict[int, str]:
        """批量解析申请人姓名/用户名。"""
        if not ids:
            return {}
        stmt = select(SysUser.id, SysUser.real_name, SysUser.username).where(
            SysUser.id.in_(ids),
            SysUser.is_deleted.is_(False),
            SysUser.tenant_id == self.tenant_id,
        )
        return {int(row[0]): str(row[1] or row[2]) for row in (await self.db.execute(stmt)).all()}
