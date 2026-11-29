"""费用管理接口（F-05）：/finance/expenses 列表、汇总、详情、CRUD 与导出。"""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Query

from app.core.deps import DbDep, TenantDep, require_perm
from app.models.sys import SysUser
from app.schemas.common import ApiResponse, PageResult, success_response
from app.schemas.expense import (
    ExpenseCreate,
    ExpenseOut,
    ExpenseQuery,
    ExpenseSummary,
    ExpenseUpdate,
)
from app.schemas.task import TaskOut
from app.services.excel_export import ExcelExportService
from app.services.expense import ExpenseService
from app.services.idempotency import IdempotencyService

router = APIRouter(prefix="/finance/expenses", tags=["财务-费用管理"])

LIST_PERM = "fin:expense:list"


@router.get("", summary="费用列表")
async def list_expenses(
    query: Annotated[ExpenseQuery, Query()],
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm(LIST_PERM))],
) -> ApiResponse[PageResult[ExpenseOut]]:
    return success_response(await ExpenseService(db, tenant_id).list_expenses(query, current_user))


@router.get("/summary", summary="费用汇总")
async def get_summary(
    query: Annotated[ExpenseQuery, Query()],
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm(LIST_PERM))],
) -> ApiResponse[ExpenseSummary]:
    return success_response(await ExpenseService(db, tenant_id).get_summary(query, current_user))


@router.post("/export", summary="费用导出")
async def export_expenses(
    query: Annotated[ExpenseQuery, Query()],
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm("report:export"))],
) -> ApiResponse[TaskOut]:
    task = await ExcelExportService(db, tenant_id).export_expenses(
        created_by=current_user.id, query=query, user=current_user
    )
    return success_response(task)


@router.post("", summary="新增费用")
async def create_expense(
    payload: ExpenseCreate,
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm("fin:expense:add"))],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ] = None,
) -> ApiResponse[ExpenseOut]:
    service = ExpenseService(db, tenant_id)

    async def operation() -> ExpenseOut:
        return await service.create_expense(payload, current_user, commit=False)

    result = await IdempotencyService(db).execute(
        tenant_id=tenant_id,
        user_id=current_user.id,
        biz_type="create_expense",
        idempotency_key=idempotency_key,
        request_body=payload,
        operation=operation,
    )
    return success_response(ExpenseOut.model_validate(result))


@router.put("/{expense_id}", summary="修改费用")
async def update_expense(
    expense_id: int,
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm("fin:expense:edit"))],
    payload: ExpenseUpdate = Body(...),
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ] = None,
) -> ApiResponse[ExpenseOut]:
    service = ExpenseService(db, tenant_id)

    async def operation() -> ExpenseOut:
        return await service.update_expense(expense_id, payload, current_user, commit=False)

    result = await IdempotencyService(db).execute(
        tenant_id=tenant_id,
        user_id=current_user.id,
        biz_type="update_expense",
        idempotency_key=idempotency_key,
        request_body={
            "id": expense_id,
            "payload": payload.model_dump(mode="json", exclude_unset=True),
        },
        operation=operation,
    )
    return success_response(ExpenseOut.model_validate(result))


@router.delete("/{expense_id}", summary="删除费用（软删）")
async def delete_expense(
    expense_id: int,
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm("fin:expense:delete"))],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ] = None,
) -> ApiResponse[None]:
    service = ExpenseService(db, tenant_id)

    async def operation() -> None:
        await service.delete_expense(expense_id, current_user, commit=False)

    await IdempotencyService(db).execute(
        tenant_id=tenant_id,
        user_id=current_user.id,
        biz_type="delete_expense",
        idempotency_key=idempotency_key,
        request_body={"id": expense_id},
        operation=operation,
    )
    return success_response(None)


@router.get("/{expense_id}", summary="费用详情")
async def get_expense(
    expense_id: int,
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm(LIST_PERM))],
) -> ApiResponse[ExpenseOut]:
    return success_response(
        await ExpenseService(db, tenant_id).get_detail(expense_id, current_user)
    )
