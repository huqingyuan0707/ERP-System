"""库存预警接口（I-05）：/inventory/alerts 的列表、处理与呆滞扫描。

约定：
  - 权限：查看复用菜单权限 inv:alert:list，处理/扫描用 inv:alert:handle；
  - 返回体统一 ApiResponse + success_response，分页 PageResult（对外 camelCase）；
  - 写接口通过 IdempotencyService 包装并支持 Idempotency-Key；
  - 静态路径 /alerts/stale-scan 在 /alerts/{alert_id} 之前声明。
"""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Query

from app.core.deps import DbDep, TenantDep, require_perm
from app.models.sys import SysUser
from app.schemas.common import ApiResponse, PageResult, success_response
from app.schemas.inventory_alert import (
    AlertHandleIn,
    AlertOut,
    AlertQuery,
    StaleScanResult,
)
from app.services.idempotency import IdempotencyService
from app.services.inventory_alert import InventoryAlertService

router = APIRouter(prefix="/inventory", tags=["库存管理-库存预警"])

LIST_PERM = "inv:alert:list"
HANDLE_PERM = "inv:alert:handle"


@router.get("/alerts", summary="库存预警列表")
async def list_alerts(
    query: Annotated[AlertQuery, Query()],
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm(LIST_PERM))],
) -> ApiResponse[PageResult[AlertOut]]:
    """按仓库/分类/商品/类型/处理状态/触发日期分页查询；未处理优先。"""
    return success_response(
        await InventoryAlertService(db, tenant_id).list_alerts(query, current_user)
    )


@router.post("/alerts/stale-scan", summary="扫描呆滞库存并生成/关闭预警")
async def scan_stale_alerts(
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm(HANDLE_PERM))],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ] = None,
) -> ApiResponse[StaleScanResult]:
    """按 inventory.alert.stale_days 扫描：无出库按首次入库日期起算；
    同一仓库+商品+类型未处理去重；条件消失自动关闭。每日定时任务可复用本逻辑。
    """
    service = InventoryAlertService(db, tenant_id)

    async def operation() -> StaleScanResult:
        return await service.scan_stale(operator_id=current_user.id, commit=False)

    result = await IdempotencyService(db).execute(
        tenant_id=tenant_id,
        user_id=current_user.id,
        biz_type="scan_inv_stale_alerts",
        idempotency_key=idempotency_key,
        request_body={"action": "stale_scan"},
        operation=operation,
    )
    return success_response(StaleScanResult.model_validate(result))


@router.put("/alerts/{alert_id}/handle", summary="处理库存预警")
async def handle_alert(
    alert_id: int,
    db: DbDep,
    tenant_id: TenantDep,
    current_user: Annotated[SysUser, Depends(require_perm(HANDLE_PERM))],
    payload: AlertHandleIn = Body(default_factory=AlertHandleIn),
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ] = None,
) -> ApiResponse[AlertOut]:
    """只改预警状态，不改库存；重复处理返回 409。"""
    service = InventoryAlertService(db, tenant_id)

    async def operation() -> AlertOut:
        return await service.handle_alert(alert_id, payload, current_user, commit=False)

    result = await IdempotencyService(db).execute(
        tenant_id=tenant_id,
        user_id=current_user.id,
        biz_type="handle_inv_alert",
        idempotency_key=idempotency_key,
        request_body={
            "id": alert_id,
            "payload": payload.model_dump(mode="json", exclude_unset=True),
        },
        operation=operation,
    )
    return success_response(AlertOut.model_validate(result))
