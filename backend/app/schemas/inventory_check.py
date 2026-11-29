"""库存盘点 Schema（I-04）：对外 camelCase，数据库 snake_case。"""

from datetime import date, datetime
from decimal import Decimal
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.common import PageQuery, to_camel


class CheckItemIn(BaseModel):
    """盘点明细入参（商品 + 实盘数量）。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    goods_id: int = Field(gt=0, description="商品 ID")
    real_qty: Decimal = Field(ge=0, description="实盘数量，必须 >= 0")


class CheckItemOut(BaseModel):
    """盘点明细出参。"""

    model_config = ConfigDict(from_attributes=True, alias_generator=to_camel, populate_by_name=True)

    id: int
    check_id: int
    goods_id: int
    goods_code: str | None = None
    goods_name: str | None = None
    goods_spec: str | None = None
    book_qty: Decimal  # 账面数量（草稿快照）
    real_qty: Decimal  # 实盘数量
    diff_qty: Decimal  # 差异 = real_qty - 当前账面 qty，确认时重算
    cost: Decimal  # 调整单位成本（当前 avg_cost）


class CheckCreate(BaseModel):
    """新建盘点单入参。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    warehouse_id: int = Field(gt=0, description="盘点仓库 ID")
    check_date: date = Field(description="盘点日期")
    items: list[CheckItemIn] = Field(min_length=1, description="明细行，至少 1 行")
    remark: str | None = Field(default=None, max_length=255, description="备注")


class CheckUpdate(BaseModel):
    """修改盘点单草稿入参（仅草稿可改）。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    warehouse_id: int | None = Field(default=None, gt=0, description="盘点仓库 ID")
    check_date: date | None = Field(default=None, description="盘点日期")
    items: list[CheckItemIn] | None = Field(default=None, description="明细行")
    remark: str | None = Field(default=None, max_length=255, description="备注")
    version: int = Field(gt=0, description="乐观锁版本号")


class CheckQuery(PageQuery):
    """盘点单列表查询参数（GET /inventory/checks）。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    warehouse_id: int | None = Field(default=None, ge=1, description="仓库 ID")
    goods_id: int | None = Field(default=None, ge=1, description="商品 ID")
    status: int | None = Field(default=None, ge=0, le=1, description="状态：0 草稿 / 1 已确认")
    start_date: date | None = Field(default=None, description="盘点日期起（含）")
    end_date: date | None = Field(default=None, description="盘点日期止（含）")
    keyword: str | None = Field(default=None, description="关键字：单号")


class CheckOut(BaseModel):
    """盘点单出参（含明细）。"""

    model_config = ConfigDict(from_attributes=True, alias_generator=to_camel, populate_by_name=True)

    id: int
    check_no: str
    warehouse_id: int
    warehouse_name: str | None = None
    check_date: date
    status: int  # 0 草稿 / 1 已确认
    total_diff_qty: Decimal  # 差异数量合计
    total_diff_amount: Decimal  # 差异金额合计
    adjust_by: int | None = None  # 盘点调整人
    remark: str | None = None
    created_by: int | None = None
    created_at: datetime
    version: int
    items: list[CheckItemOut] = []


class CheckConfirm(BaseModel):
    """确认盘点入参。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    version: int = Field(gt=0, description="乐观锁版本号")


class CheckSourceItem(BaseModel):
    """盘点预填明细（商品 + 账面数量），只读。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    goods_id: int
    goods_code: str | None = None
    goods_name: str | None = None
    goods_spec: str | None = None
    unit_name: str | None = None
    book_qty: Decimal  # 当前账面数量，作为草稿快照
    locked_qty: Decimal  # 锁定数量，界面用于提示
    available_qty: Decimal  # 可用数量
    avg_cost: Decimal  # 当前平均成本，用于差异金额参考


class CheckSourceOut(BaseModel):
    """盘点预填清单出参。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    warehouse_id: int
    warehouse_name: str | None = None
    items: list[CheckSourceItem] = []
