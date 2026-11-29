"""费用管理 Schema（F-05，对外 camelCase）。"""

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import PageQuery, to_camel

ZERO = Decimal("0")


class ExpenseCreate(BaseModel):
    """新增费用：单号由后端生成；登记即生效，V1 无审批。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    type: str = Field(min_length=1, max_length=32, description="费用类型，字典 expense_type")
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    expense_date: date
    dept_id: int = Field(ge=1)
    applicant_id: int = Field(ge=1)
    remark: str | None = Field(default=None, max_length=255)


class ExpenseUpdate(BaseModel):
    """修改费用：不传字段保持原值；version 用于乐观锁。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    type: str | None = Field(default=None, min_length=1, max_length=32)
    amount: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=2)
    expense_date: date | None = None
    dept_id: int | None = Field(default=None, ge=1)
    applicant_id: int | None = Field(default=None, ge=1)
    remark: str | None = Field(default=None, max_length=255)
    version: int | None = Field(default=None, ge=1)


class ExpenseOut(BaseModel):
    """费用单出参：部门/申请人名称由 Service 补齐。"""

    model_config = ConfigDict(from_attributes=True, alias_generator=to_camel, populate_by_name=True)

    id: int
    expense_no: str
    type: str
    amount: Decimal
    expense_date: date
    dept_id: int
    dept_name: str | None = None
    applicant_id: int
    applicant_name: str | None = None
    status: int = 1
    remark: str | None = None
    version: int = 1
    created_at: datetime | None = None


class ExpenseQuery(PageQuery):
    """费用列表查询：类型/部门/申请人/费用日期区间/关键字。"""

    type: str | None = Field(default=None, max_length=32)
    dept_id: int | None = Field(default=None, ge=1)
    applicant_id: int | None = Field(default=None, ge=1)
    expense_date_start: date | None = None
    expense_date_end: date | None = None


class ExpenseSummary(BaseModel):
    """费用汇总：与列表同筛选、同数据范围。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    total_amount: Decimal = ZERO
    count: int = 0
