"""库存调拨列表回归：总数量与调出、调入仓名称应和详情一致。"""

import asyncio
from datetime import date
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.endpoints.inventory_transfer import LIST_PERM, router
from app.core.deps import get_current_user, get_db
from app.core.exceptions import register_exception_handlers
from app.db.base import Base
from app.models.base_data import BdWarehouse
from app.models.inventory import InvTransfer
from app.models.sys import SysUser
from app.services.auth import AuthService


@pytest.mark.parametrize("destination_deleted", [False, True], ids=["active", "historical"])
def test_transfer_list_matches_detail(monkeypatch, destination_deleted):
    async def list_permissions(self, user_id, tenant_id):
        return {LIST_PERM}

    monkeypatch.setattr(AuthService, "get_permission_codes", list_permissions)

    async def scenario():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                source = BdWarehouse(tenant_id=1, code="SRC", name="主仓")
                destination = BdWarehouse(
                    tenant_id=1, code="DST", name="次仓", is_deleted=destination_deleted
                )
                db.add_all([source, destination])
                await db.flush()
                transfer = InvTransfer(
                    tenant_id=1,
                    created_by=1,
                    transfer_no="TR-TEST-1",
                    from_warehouse_id=source.id,
                    to_warehouse_id=destination.id,
                    transfer_date=date(2026, 12, 1),
                    status=1,
                    total_qty=Decimal("10.1234"),
                )
                db.add(transfer)
                await db.commit()

                app = FastAPI()
                app.include_router(router, prefix="/api/v1")
                register_exception_handlers(app)
                app.dependency_overrides[get_db] = lambda: db
                app.dependency_overrides[get_current_user] = lambda: SysUser(
                    id=1, tenant_id=1, username="tester", password_hash="unused"
                )

                path = "/api/v1/inventory/transfers"
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                    base_url="http://test",
                ) as client:
                    response = await client.get(path, params={"warehouseId": destination.id})
                    assert response.status_code == 200, response.text
                    page = response.json()["data"]
                    assert page["total"] == len(page["items"]) == 1
                    listed = page["items"][0]
                    assert listed["id"] == transfer.id
                    assert Decimal(listed["totalQty"]) == transfer.total_qty
                    assert (listed["fromWarehouseName"], listed["toWarehouseName"]) == (
                        "主仓",
                        "次仓",
                    )

                    detail = await client.get(f"{path}/{transfer.id}")
                    assert detail.status_code == 200, detail.text
                    data = detail.json()["data"]
                    for field in (
                        "transferNo",
                        "totalQty",
                        "fromWarehouseName",
                        "toWarehouseName",
                    ):
                        assert listed[field] == data[field], field
        finally:
            await engine.dispose()

    asyncio.run(scenario())
