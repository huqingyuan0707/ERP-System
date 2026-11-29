"""R-04 库存报表：余额/流水/预警/呆滞四视图、筛选与合计。"""

import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.base import Base
from app.models.base_data import BdGoods, BdGoodsCategory, BdUnit, BdWarehouse
from app.models.inventory import InvAlert, InvStock, InvStockFlow
from app.models.sys import SysRole, SysUser, SysUserRole
from app.schemas.inventory_report import InventoryReportQuery
from app.services.inventory_report import InventoryReportService, _as_date


def _run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


@asynccontextmanager
async def _memory_db() -> AsyncIterator[Any]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        db.add_all(
            [
                SysUser(
                    id=1,
                    tenant_id=1,
                    username="tester",
                    password_hash="x",
                    status=1,
                ),
                SysRole(
                    id=1,
                    tenant_id=1,
                    code="admin",
                    name="管理员",
                    data_scope=3,
                    status=1,
                ),
                BdUnit(id=1, tenant_id=1, name="件", precision=0),
                BdGoodsCategory(id=1, tenant_id=1, name="原料"),
                BdWarehouse(id=1, tenant_id=1, code="WH1", name="主仓"),
                BdWarehouse(id=2, tenant_id=1, code="WH2", name="次仓"),
            ]
        )
        await db.flush()
        db.add(SysUserRole(user_id=1, role_id=1))
        db.add_all(
            [
                BdGoods(
                    id=1,
                    tenant_id=1,
                    code="G001",
                    name="螺丝",
                    unit_id=1,
                    category_id=1,
                    stock_lower=Decimal("10"),
                ),
                BdGoods(id=2, tenant_id=1, code="G002", name="螺母", unit_id=1),
            ]
        )
        await db.flush()
        db.add_all(
            [
                InvStock(
                    id=1,
                    tenant_id=1,
                    warehouse_id=1,
                    goods_id=1,
                    qty=Decimal("100"),
                    locked_qty=Decimal("30"),
                    available_qty=Decimal("70"),
                    avg_cost=Decimal("2.5"),
                ),
                InvStock(
                    id=2,
                    tenant_id=1,
                    warehouse_id=2,
                    goods_id=2,
                    qty=Decimal("60"),
                    locked_qty=Decimal("0"),
                    available_qty=Decimal("60"),
                    avg_cost=Decimal("1"),
                ),
            ]
        )
        await db.flush()
        now = datetime.now(UTC)
        db.add_all(
            [
                InvStockFlow(
                    id=1,
                    tenant_id=1,
                    warehouse_id=1,
                    goods_id=1,
                    flow_type="purchase_in",
                    direction=1,
                    qty=Decimal("10"),
                    before_qty=Decimal("0"),
                    after_qty=Decimal("10"),
                    unit_cost=Decimal("2"),
                    source_no="PI-1",
                    biz_time=datetime(2026, 11, 1, 10, 0, tzinfo=UTC),
                ),
                InvStockFlow(
                    id=2,
                    tenant_id=1,
                    warehouse_id=1,
                    goods_id=1,
                    flow_type="sale_out",
                    direction=-1,
                    qty=Decimal("4"),
                    before_qty=Decimal("10"),
                    after_qty=Decimal("6"),
                    unit_cost=Decimal("2"),
                    source_no="OUT-1",
                    biz_time=datetime(2026, 11, 10, 10, 0, tzinfo=UTC),
                ),
                InvStockFlow(
                    id=3,
                    tenant_id=1,
                    warehouse_id=2,
                    goods_id=2,
                    flow_type="purchase_in",
                    direction=1,
                    qty=Decimal("5"),
                    before_qty=Decimal("0"),
                    after_qty=Decimal("5"),
                    unit_cost=Decimal("1"),
                    source_no="PI-2",
                    biz_time=now - timedelta(days=1),
                ),
                InvStockFlow(
                    id=4,
                    tenant_id=1,
                    warehouse_id=2,
                    goods_id=2,
                    flow_type="purchase_in",
                    direction=1,
                    qty=Decimal("60"),
                    before_qty=Decimal("0"),
                    after_qty=Decimal("60"),
                    unit_cost=Decimal("1"),
                    source_no="PI-OLD",
                    biz_time=datetime(2026, 1, 1, 10, 0, tzinfo=UTC),
                ),
            ]
        )
        await db.flush()
        db.add(
            InvAlert(
                id=1,
                tenant_id=1,
                warehouse_id=1,
                goods_id=1,
                alert_type=1,
                current_qty=Decimal("5"),
                threshold=Decimal("10"),
                handled=False,
                trigger_time=now,
            )
        )
        await db.commit()
        yield db
    await engine.dispose()


def test_invalid_date_range_rejected() -> None:
    """日期区间倒置应在入参校验阶段拒绝。"""
    with pytest.raises(ValidationError):
        InventoryReportQuery(
            page=1,
            page_size=20,
            report_type="flow",
            start_date=date(2026, 12, 1),
            end_date=date(2026, 11, 1),
        )


def test_aged_reference_date_parses_legacy_string() -> None:
    """开发库 SQLite 历史字符串时间（含 +08 短时区）可解析为日期。"""
    assert _as_date("2026-11-15 15:32:46.570457+08") == date(2026, 11, 15)
    assert _as_date("2026-01-01") == date(2026, 1, 1)


def test_balance_view_totals_and_filters() -> None:
    """余额视图金额=Σ(qty×avg_cost)，合计不受分页影响，筛选生效。"""

    async def scenario() -> None:
        async with _memory_db() as db:
            user = SysUser(id=1, tenant_id=1, username="tester", password_hash="x")
            service = InventoryReportService(db, 1)

            all_report = await service.get_report(
                user, InventoryReportQuery(page=1, page_size=20, report_type="balance")
            )
            assert all_report.total == 2
            assert all_report.totals.total_qty == Decimal("160")
            assert all_report.totals.total_amount == Decimal("310.00")

            paged = await service.get_report(
                user, InventoryReportQuery(page=1, page_size=1, report_type="balance")
            )
            assert len(paged.items) == 1
            assert paged.totals.total_amount == Decimal("310.00")

            warehouse = await service.get_report(
                user,
                InventoryReportQuery(page=1, page_size=20, report_type="balance", warehouse_id=1),
            )
            assert warehouse.total == 1
            assert warehouse.totals.total_amount == Decimal("250.00")

            category = await service.get_report(
                user,
                InventoryReportQuery(page=1, page_size=20, report_type="balance", category_id=1),
            )
            assert category.total == 1
            assert category.items[0]["goodsCode"] == "G001"

    _run(scenario())


def test_flow_view_signed_totals_and_date_filter() -> None:
    """流水金额/数量按方向取净额，日期筛选生效。"""

    async def scenario() -> None:
        async with _memory_db() as db:
            user = SysUser(id=1, tenant_id=1, username="tester", password_hash="x")
            service = InventoryReportService(db, 1)

            report = await service.get_report(
                user, InventoryReportQuery(page=1, page_size=20, report_type="flow")
            )
            assert report.total == 4
            # 入库 10+5+60，出库 4 → 净数量 71
            assert report.totals.total_qty == Decimal("71")
            # 入库 20+5+60，出库 8 → 净金额 77
            assert report.totals.total_amount == Decimal("77")

            out_only = await service.get_report(
                user,
                InventoryReportQuery(
                    page=1,
                    page_size=20,
                    report_type="flow",
                    start_date=date(2026, 11, 1),
                    end_date=date(2026, 11, 10),
                ),
            )
            assert out_only.total == 2
            assert out_only.totals.total_amount == Decimal("12")

    _run(scenario())


def test_alert_and_aged_views() -> None:
    """预警取 inv_alert；呆滞按首次入库日期超过 90 天识别。"""

    async def scenario() -> None:
        async with _memory_db() as db:
            user = SysUser(id=1, tenant_id=1, username="tester", password_hash="x")
            service = InventoryReportService(db, 1)

            alerts = await service.get_report(
                user, InventoryReportQuery(page=1, page_size=20, report_type="alert")
            )
            assert alerts.total == 1
            assert alerts.items[0]["alertType"] == "低于下限"
            assert alerts.totals.total_amount == Decimal("250.00")

            aged = await service.get_report(
                user, InventoryReportQuery(page=1, page_size=20, report_type="aged")
            )
            assert aged.total == 1
            assert aged.items[0]["goodsCode"] == "G002"
            assert aged.items[0]["agedDays"] > 90

    _run(scenario())
