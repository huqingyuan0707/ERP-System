"""库存预警 Schema（I-05）：对外 camelCase，数据库 snake_case。"""

from datetime import date, datetime
from decimal import Decimal
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.common import PageQuery, to_camel

# 预警类型：1 低于下限 / 2 高于上限 / 3 呆滞（与《数据库表设计.md》8.7 一致）
ALERT_TYPE_NAMES: dict[int, str] = {1: "低于下限", 2: "高于上限", 3: "呆滞"}


class AlertQuery(PageQuery):
    """库存预警列表查询参数（GET /inventory/alerts）。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    warehouse_id: int | None = Field(default=None, ge=1, description="仓库 ID")
    category_id: int | None = Field(default=None, ge=1, description="商品分类 ID")
    goods_id: int | None = Field(default=None, ge=1, description="商品 ID")
    alert_type: int | None = Field(
        default=None, ge=1, le=3, description="预警类型：1 低于下限 / 2 高于上限 / 3 呆滞"
    )
    handled: bool | None = Field(default=None, description="处理状态：true 已处理 / false 未处理")
    start_date: date | None = Field(default=None, description="触发日期起（含）")
    end_date: date | None = Field(default=None, description="触发日期止（含）")

    @model_validator(mode="after")
    def validate_date_range(self) -> Self:
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise ValueError("startDate 不能晚于 endDate")
        return self


class AlertOut(BaseModel):
    """库存预警出参。"""

    model_config = ConfigDict(from_attributes=True, alias_generator=to_camel, populate_by_name=True)

    id: int
    warehouse_id: int
    warehouse_name: str | None = None
    goods_id: int
    goods_code: str | None = None
    goods_name: str | None = None
    goods_spec: str | None = None
    category_id: int | None = None
    category_name: str | None = None
    alert_type: int
    alert_type_name: str
    current_qty: Decimal
    threshold: Decimal
    handled: bool
    handled_by: int | None = None
    handled_at: datetime | None = None
    trigger_time: datetime
    remark: str | None = None
    created_at: datetime


class AlertHandleIn(BaseModel):
    """处理预警入参：处理说明可选。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    remark: str | None = Field(default=None, max_length=255, description="处理说明")


class StaleScanResult(BaseModel):
    """呆滞扫描结果。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    days: int  # 本次使用的呆滞天数阈值
    scanned: int  # 扫描的库存行数
    created: int  # 新建预警数
    updated: int  # 更新预警数
    closed: int  # 条件消失自动关闭数
