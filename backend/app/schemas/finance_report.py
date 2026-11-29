"""财务报表 Schema（R-05）：应收/应付/收款/付款/利润五视图。"""

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.common import PageQuery, to_camel

ZERO = Decimal("0")

FinanceReportType = Literal["receivable", "payable", "receipt", "payment", "profit"]


class FinanceReportQuery(PageQuery):
    """财务报表查询参数：日期、往来单位、部门、关键字。"""

    report_type: FinanceReportType = Field(
        default="receivable", description="receivable|payable|receipt|payment|profit"
    )
    start_date: date | None = Field(default=None, description="开始日期（含）")
    end_date: date | None = Field(default=None, description="结束日期（含）")
    customer_id: int | None = Field(default=None, ge=1, description="客户 ID")
    supplier_id: int | None = Field(default=None, ge=1, description="供应商 ID")
    dept_id: int | None = Field(default=None, ge=1, description="部门 ID")
    keyword: str | None = Field(default=None, max_length=64, description="单号/来源单号")

    @model_validator(mode="after")
    def validate_date_range(self) -> "FinanceReportQuery":
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise ValueError("startDate 不能晚于 endDate")
        return self


class FinanceReportTotals(BaseModel):
    """合计：通用金额 + 利润表分项。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    total_amount: Decimal = ZERO
    row_count: int = 0
    revenue: Decimal | None = None
    cost: Decimal | None = None
    expense: Decimal | None = None
    profit: Decimal | None = None


class FinanceReportOut(BaseModel):
    """财务报表出参：items 字段随视图变化。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    report_type: FinanceReportType
    total: int
    page: int
    page_size: int
    items: list[dict[str, Any]]
    totals: FinanceReportTotals
