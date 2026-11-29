"""库存报表端点（R-04）：/reports/inventory，只读查询与异步导出。"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from app.core.deps import DbDep, TenantDep, require_perm
from app.models.sys import SysUser
from app.schemas.common import ApiResponse, success_response
from app.schemas.inventory_report import InventoryReportOut, InventoryReportQuery
from app.schemas.task import TaskOut
from app.services.excel_export import ExcelExportService
from app.services.inventory_report import InventoryReportService

router = APIRouter(prefix="/reports/inventory", tags=["报表-库存报表"])

REPORT_READER = Annotated[SysUser, Depends(require_perm("rpt:inventory:list"))]
REPORT_EXPORTER = Annotated[SysUser, Depends(require_perm("report:export"))]


@router.get("", summary="库存报表")
async def get_inventory_report(
    query: Annotated[InventoryReportQuery, Query()],
    db: DbDep,
    tenant_id: TenantDep,
    current_user: REPORT_READER,
) -> ApiResponse[Any]:
    """余额/流水/预警/呆滞四视图；余额与 I-01 一致，流水与 I-02 一致。"""
    return success_response(
        await InventoryReportService(db, tenant_id).get_report(current_user, query)
    )


@router.post("/export", summary="库存报表导出")
async def export_inventory_report(
    query: Annotated[InventoryReportQuery, Query()],
    db: DbDep,
    tenant_id: TenantDep,
    current_user: REPORT_EXPORTER,
) -> ApiResponse[TaskOut]:
    task = await ExcelExportService(db, tenant_id).export_inventory_report(
        created_by=current_user.id,
        query=query,
        user=current_user,
    )
    return success_response(task)
