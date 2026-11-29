"""财务报表端点（R-05）：/reports/finance，只读查询与异步导出。"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from app.core.deps import DbDep, TenantDep, require_perm
from app.models.sys import SysUser
from app.schemas.common import ApiResponse, success_response
from app.schemas.finance_report import FinanceReportOut, FinanceReportQuery
from app.schemas.task import TaskOut
from app.services.excel_export import ExcelExportService
from app.services.finance_report import FinanceReportService

router = APIRouter(prefix="/reports/finance", tags=["报表-财务报表"])

REPORT_READER = Annotated[SysUser, Depends(require_perm("rpt:finance:list"))]
REPORT_EXPORTER = Annotated[SysUser, Depends(require_perm("report:export"))]


@router.get("", summary="财务报表")
async def get_finance_report(
    query: Annotated[FinanceReportQuery, Query()],
    db: DbDep,
    tenant_id: TenantDep,
    current_user: REPORT_READER,
) -> ApiResponse[Any]:
    """应收/应付/收款/付款/利润五视图；利润表标注含税简化口径。"""
    return success_response(
        await FinanceReportService(db, tenant_id).get_report(current_user, query)
    )


@router.post("/export", summary="财务报表导出")
async def export_finance_report(
    query: Annotated[FinanceReportQuery, Query()],
    db: DbDep,
    tenant_id: TenantDep,
    current_user: REPORT_EXPORTER,
) -> ApiResponse[TaskOut]:
    task = await ExcelExportService(db, tenant_id).export_finance_report(
        created_by=current_user.id,
        query=query,
        user=current_user,
    )
    return success_response(task)
