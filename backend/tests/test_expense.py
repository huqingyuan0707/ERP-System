"""F-05 费用管理：CRUD、汇总、金额校验、软件删除与操作日志。"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.main import app
from app.models.sys import SysDept, SysUser

API = "/api/v1"


def _run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


@asynccontextmanager
async def _client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


async def _login(client: httpx.AsyncClient) -> str:
    resp = await client.post(
        f"{API}/auth/login", json={"username": "admin", "password": "admin123"}
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["data"]["accessToken"])


async def _entities() -> tuple[int, int]:
    async with AsyncSessionLocal() as session:
        dept_id = (await session.execute(select(SysDept.id).limit(1))).scalar_one()
        user_id = (await session.execute(select(SysUser.id).limit(1))).scalar_one()
        return int(dept_id), int(user_id)


def test_expense_crud_summary_and_validation() -> None:
    """新增 100 → 汇总 100 → 改为 200 → 汇总 200 → 软删后为 0。"""
    dept_id, applicant_id = _run(_entities())
    suffix = uuid.uuid4().hex[:6]
    remark = f"F05TEST{suffix}"
    created_id: int | None = None

    async def scenario() -> None:
        nonlocal created_id
        async with _client() as client:
            headers = {"Authorization": f"Bearer {await _login(client)}"}
            payload = {
                "type": "office",
                "amount": "100.00",
                "expenseDate": date.today().isoformat(),
                "deptId": dept_id,
                "applicantId": applicant_id,
                "remark": remark,
            }

            invalid = await client.post(
                f"{API}/finance/expenses",
                json={**payload, "amount": "-1"},
                headers=headers,
            )
            assert invalid.status_code == 422, invalid.text
            zero = await client.post(
                f"{API}/finance/expenses",
                json={**payload, "amount": "0"},
                headers=headers,
            )
            assert zero.status_code == 422, zero.text

            created = await client.post(f"{API}/finance/expenses", json=payload, headers=headers)
            assert created.status_code == 200, created.text
            body = created.json()["data"]
            created_id = int(body["id"])
            assert body["expenseNo"].startswith("FY"), body
            assert Decimal(str(body["amount"])) == Decimal("100")

            listed = await client.get(
                f"{API}/finance/expenses",
                params={"keyword": remark},
                headers=headers,
            )
            assert listed.status_code == 200, listed.text
            assert listed.json()["data"]["total"] == 1

            summary = await client.get(
                f"{API}/finance/expenses/summary",
                params={"keyword": remark},
                headers=headers,
            )
            assert summary.status_code == 200, summary.text
            assert Decimal(str(summary.json()["data"]["totalAmount"])) == Decimal("100")

            changed = await client.put(
                f"{API}/finance/expenses/{created_id}",
                json={"amount": "200.00", "version": body["version"]},
                headers=headers,
            )
            assert changed.status_code == 200, changed.text
            assert Decimal(str(changed.json()["data"]["amount"])) == Decimal("200")

            summary = await client.get(
                f"{API}/finance/expenses/summary",
                params={"keyword": remark},
                headers=headers,
            )
            assert Decimal(str(summary.json()["data"]["totalAmount"])) == Decimal("200")

            deleted = await client.delete(f"{API}/finance/expenses/{created_id}", headers=headers)
            assert deleted.status_code == 200, deleted.text
            created_id = None

            after = await client.get(
                f"{API}/finance/expenses",
                params={"keyword": remark},
                headers=headers,
            )
            assert after.json()["data"]["total"] == 0

            no_auth = await client.get(f"{API}/finance/expenses")
            assert no_auth.status_code == 401

    try:
        _run(scenario())
    finally:
        if created_id is not None:

            async def cleanup() -> None:
                async with _client() as client:
                    headers = {"Authorization": f"Bearer {await _login(client)}"}
                    await client.delete(f"{API}/finance/expenses/{created_id}", headers=headers)

            _run(cleanup())
