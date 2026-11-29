"""库存盘点接口（I-04）：/inventory/checks 的列表、详情、草稿 CRUD 与确认。

约定：
  - 权限：查看 inv:check:view，写接口分别用 inv:check:add/edit/confirm；
  - 返回体统一 ApiResponse + success_response，分页 PageResult（对外 camelCase）；
  - 事务边界在 Service，写接口通过 IdempotencyService 包装并支持 Idempotency-Key；
  - 静态路径必须在 /{check_id} 之前声明，否则会被当成动态 check_id 解析成 422。
"""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Query

from app.core.deps import DbDep, TenantDep, require_perm
from app.models.sys import SysUser
from app.schemas.common import ApiResponse, PageResult, success_response
from app.schemas.inventory_check import (
    CheckConfirm,
    CheckCreate,
    CheckOut,
    CheckQuery,
    CheckUpdate,
)
from app.services.idempotency import IdempotencyService
from app.services.inventory_check import InventoryCheckService

router = APIRouter(prefix="/inventory", tags=["库存管理-库存盘点"])

# 查看权限复用菜单权限码：与 init_db.py 播种的菜单/按钮权限保持一致
LIST_PERM = "inv:check:list"


@router.get("/checks", summary="库存盘点单列表")
async def list_checks(
    query: Annotated[CheckQuery, Query()],
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm(LIST_PERM))],
) -> ApiResponse[PageResult[CheckOut]]:
    """按状态、仓库、商品、日期区间分页查询；自动叠加数据范围。"""
    return success_response(
        await InventoryCheckService(db, tenant_id).list_checks(query, current_user)
    )


@router.get("/checks/source", summary="按仓库带出库存快照（盘点预填）")
async def get_check_source(
    warehouse_id: int,
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm(LIST_PERM))],
):
    """只读：按仓库带出当前库存快照（商品、账面数量、可用量、平均成本），不生成盘点单。"""
    service = InventoryCheckService(db, tenant_id)
    return success_response(await service.build_source(warehouse_id, current_user))


@router.post("/checks", summary="新增库存盘点单（草稿）")
async def create_check(
    payload: CheckCreate,
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm("inv:check:add"))],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ] = None,
) -> ApiResponse[CheckOut]:
    """新增即草稿；单号自动生成，快照当前库存账面数量。"""
    service = InventoryCheckService(db, tenant_id)

    async def operation() -> CheckOut:
        # commit=False：由幂等包装在成功后统一提交，业务与幂等结果同事务
        return await service.create_check(payload, current_user, commit=False)

    result = await IdempotencyService(db).execute(
        tenant_id=tenant_id,
        user_id=current_user.id,
        biz_type="create_inv_check",
        idempotency_key=idempotency_key,
        request_body=payload,
        operation=operation,
    )
    return success_response(CheckOut.model_validate(result))


@router.put("/checks/{check_id}", summary="修改库存盘点单草稿")
async def update_check(
    check_id: int,
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm("inv:check:edit"))],
    payload: CheckUpdate = Body(...),
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ] = None,
) -> ApiResponse[CheckOut]:
    """仅草稿可改；其余状态或版本号过期返回 409。"""
    service = InventoryCheckService(db, tenant_id)

    async def operation() -> CheckOut:
        return await service.update_check(check_id, payload, current_user, commit=False)

    result = await IdempotencyService(db).execute(
        tenant_id=tenant_id,
        user_id=current_user.id,
        biz_type="update_inv_check",
        idempotency_key=idempotency_key,
        request_body={
            "id": check_id,
            "payload": payload.model_dump(mode="json", exclude_unset=True),
        },
        operation=operation,
    )
    return success_response(CheckOut.model_validate(result))


@router.delete("/checks/{check_id}", summary="删除库存盘点单草稿")
async def delete_check(
    check_id: int,
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm("inv:check:edit"))],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ] = None,
) -> ApiResponse[None]:
    """软删草稿（主表 + 明细），历史流水保留；非草稿返回 409。"""
    service = InventoryCheckService(db, tenant_id)

    async def operation() -> None:
        return await service.delete_check(check_id, current_user, commit=False)

    await IdempotencyService(db).execute(
        tenant_id=tenant_id,
        user_id=current_user.id,
        biz_type="delete_inv_check",
        idempotency_key=idempotency_key,
        request_body={"id": check_id},
        operation=operation,
    )
    return success_response(None)


@router.post("/checks/{check_id}/confirm", summary="确认库存盘点（按实盘调整库存+写流水）")
async def confirm_check(
    check_id: int,
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm("inv:check:confirm"))],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ] = None,
) -> ApiResponse[CheckOut]:
    """确认事务：以确认时当前账面 qty 重算差异 → 调整库存为实盘 + 写流水；
    实盘为负 422；调整后低于锁定量 409；重复确认 409。
    """
    service = InventoryCheckService(db, tenant_id)

    async def operation() -> CheckOut:
        return await service.confirm_check(check_id, current_user, commit=False)

    result = await IdempotencyService(db).execute(
        tenant_id=tenant_id,
        user_id=current_user.id,
        biz_type="confirm_inv_check",
        idempotency_key=idempotency_key,
        request_body={"id": check_id},
        operation=operation,
    )
    return success_response(CheckOut.model_validate(result))


@router.get("/checks/{check_id}", summary="库存盘点单详情")
async def get_check(
    check_id: int,
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm(LIST_PERM))],
) -> ApiResponse[CheckOut]:
    """详情含明细与仓库名称；越权 403，不存在 404。"""
    return success_response(
        await InventoryCheckService(db, tenant_id).get_check(check_id, current_user)
    )
