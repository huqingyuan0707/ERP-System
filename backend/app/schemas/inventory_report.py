"""库存报表 Schema（R-04，对外 camelCase）。"""

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.common import PageQuery, to_camel

ZERO = Decimal("0")


class InventoryReportQuery(PageQuery):
    """库存报表筛选：视图类型、仓库、分类、商品与日期区间。"""

    report_type: Literal["balance", "flow", "alert", "aged"] = "balance"
    warehouse_id: int | None = Field(default=None, ge=1)
    category_id: int | None = Field(default=None, ge=1)
    goods_id: int | None = Field(default=None, ge=1)
    start_date: date | None = None
    end_date: date | None = None
    keyword: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def validate_date_range(self) -> "InventoryReportQuery":
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise ValueError("startDate 不能晚于 endDate")
        return self


class InventoryReportTotals(BaseModel):
    """合计：余额=Σ(qty×avg_cost)；流水=Σ方向金额；预警/呆滞按行数与金额。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    total_qty: Decimal = ZERO
    total_amount: Decimal = ZERO
    row_count: int = 0


class InventoryReportOut(BaseModel):
    """报表出参：items 结构随 report_type 变化。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    report_type: str
    total: int
    page: int
    page_size: int
    items: list[dict[str, Any]] = Field(default_factory=list)
    totals: InventoryReportTotals
