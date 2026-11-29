"""租户隔离的商品导入、完整分批 Excel 导出与本地任务执行。"""

import json
import logging
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, ErrorCode
from app.models.base_data import BdGoods, BdGoodsCategory, BdUnit, BdWarehouse
from app.models.inventory import InvStock, InvStockFlow
from app.models.sys import SysTask, SysUser
from app.repositories.goods import GoodsRepository
from app.repositories.inventory import InventoryRepository
from app.repositories.task import TaskRepository
from app.schemas.expense import ExpenseQuery
from app.schemas.finance_report import FinanceReportQuery
from app.schemas.goods import GoodsCreate, GoodsImportErrorItem, GoodsImportResult, GoodsQuery
from app.schemas.inventory_report import InventoryReportQuery
from app.schemas.purchase_report import PurchaseReportQuery
from app.schemas.sales_report import SalesReportQuery
from app.schemas.task import FlowExportQuery, StockExportQuery, TaskOut
from app.services.audit import write_oper_log
from app.services.expense import ExpenseService
from app.services.finance_report import FinanceReportService
from app.services.goods import GoodsService
from app.services.inventory_report import InventoryReportService
from app.services.purchase_report import PurchaseReportService
from app.services.sales_report import SalesReportService
from app.utils.excel import ExcelWriter
from app.utils.importer import parse_import_rows, to_decimal, to_str

logger = logging.getLogger(__name__)
EXPORT_DIR = Path("exports")
EXPORT_BATCH_SIZE = 1000
FIELD_HEADERS = {
    "code": "商品编码",
    "name": "商品名称",
    "spec": "规格",
    "category_id": "分类名称",
    "unit_id": "单位名称",
    "barcode": "条码",
    "cost_price": "成本价",
    "sale_price": "售价",
    "stock_lower": "库存下限",
    "stock_upper": "库存上限",
    "status": "状态",
    "remark": "备注",
}


class ExcelExportService:

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        self.db = db
        self.tenant_id = tenant_id
        self.tasks = TaskRepository(db, tenant_id)

    async def _execute_export(
        self,
        task_type: str,
        params: dict,
        created_by: int,
        run: Callable[[str], Awaitable[Path]],
    ) -> TaskOut:
        task_id = uuid.uuid4().hex
        task = SysTask(
            tenant_id=self.tenant_id,
            task_id=task_id,
            task_type=task_type,
            status=2,
            params=json.dumps(params, ensure_ascii=False),
            progress=0,
            created_by=created_by,
            started_at=datetime.now(UTC),
        )
        self.db.add(task)
        await self.db.commit()
        file_path: Path | None = None
        try:
            file_path = await run(task_id)
            task = await self.tasks.get_by_task_id(task_id)
            if task is None:
                raise RuntimeError("任务不存在")
            task.status = 3
            task.progress = 100
            task.file_path = file_path.as_posix()
            task.finished_at = datetime.now(UTC)
            await write_oper_log(
                self.db,
                tenant_id=self.tenant_id,
                operator_id=created_by,
                action="导出",
                params={"task_id": task_id, "task_type": task_type, **params},
            )
            await self.db.commit()
        except Exception as exc:
            await self.db.rollback()
            if file_path is not None:
                file_path.unlink(missing_ok=True)
            logger.exception("导出任务失败 tenant=%s task=%s", self.tenant_id, task_id)
            task = await self.tasks.get_by_task_id(task_id)
            if task is None:
                raise AppException(ErrorCode.SERVER_ERROR, "任务不存在") from exc
            task.status = 4
            task.progress = 0
            task.file_path = None
            task.error_msg = (
                str(exc) if isinstance(exc, (AppException, ValueError)) else "导出失败，请稍后重试"
            )
            task.finished_at = datetime.now(UTC)
            await write_oper_log(
                self.db,
                tenant_id=self.tenant_id,
                operator_id=created_by,
                action="导出",
                status=0,
                result="export failed",
                params={"task_id": task_id},
            )
            await self.db.commit()
        task = await self.tasks.get_by_task_id(task_id)
        if task is None:
            # 任务在执行期间被清理掉时不能继续读属性，直接按不存在返回
            raise AppException(ErrorCode.NOT_FOUND, "任务不存在")
        return TaskOut.model_validate(task).model_copy(
            update={
                "can_download": task.status == 3 and bool(task.file_path),
            }
        )

    async def _category_maps(self) -> tuple[dict[int, str], dict[str, list[int]]]:
        rows = list(
            (
                await self.db.execute(
                    select(BdGoodsCategory).where(
                        BdGoodsCategory.tenant_id == self.tenant_id,
                        BdGoodsCategory.is_deleted.is_(False),
                    )
                )
            )
            .scalars()
            .all()
        )
        by_id = {row.id: row for row in rows}
        paths: dict[int, str] = {}
        names: dict[str, list[int]] = defaultdict(list)
        for row in rows:
            parts: list[str] = []
            seen: set[int] = set()
            current = row
            while current is not None and current.id not in seen:
                seen.add(current.id)
                parts.append(current.name)
                if current.parent_id is None:
                    paths[row.id] = "/".join(reversed(parts))
                    names[row.name].append(row.id)
                    break
                current = by_id.get(current.parent_id)
            # 损坏/跨租户的祖先链不输出，也不可借单名解析绕过。
        return paths, names

    async def export_goods(self, created_by: int, query: GoodsQuery) -> TaskOut:
        return await self._execute_export(
            "goods_export",
            {"keyword": query.keyword, "category_id": query.category_id, "status": query.status},
            created_by,
            lambda task_id: self._run_goods_export(task_id, query),
        )

    async def _run_goods_export(self, task_id: str, query: GoodsQuery) -> Path:
        paths, _ = await self._category_maps()
        # build_query 与商品列表共享筛选；仓储已对商品和关联表分别实施租户隔离。
        stmt = GoodsRepository(self.db, self.tenant_id).build_query(query).order_by(None)
        stmt = stmt.where(BdGoods.tenant_id == self.tenant_id).order_by(BdGoods.id)
        writer = ExcelWriter(
            [
                "商品编码",
                "商品名称",
                "规格",
                "分类名称",
                "单位名称",
                "条码",
                "成本价",
                "售价",
                "库存下限",
                "库存上限",
                "状态",
                "备注",
            ],
            "商品导出",
        )
        path = EXPORT_DIR / f"goods_export_{task_id}.xlsx"
        try:
            last_id = 0
            while True:
                rows = list(
                    (
                        await self.db.execute(
                            stmt.where(BdGoods.id > last_id).limit(EXPORT_BATCH_SIZE),
                        )
                    ).all()
                )
                if not rows:
                    break
                for goods, _, unit_name in rows:
                    writer.append(
                        [
                            goods.code,
                            goods.name,
                            goods.spec or "",
                            paths.get(goods.category_id, ""),
                            unit_name or "",
                            goods.barcode or "",
                            # Excel 数值精度只有15位；十进制定点文本可精确往返，不经 float。
                            str(goods.cost_price),
                            str(goods.sale_price),
                            str(goods.stock_lower),
                            str(goods.stock_upper),
                            "启用" if goods.status == 1 else "停用",
                            goods.remark or "",
                        ]
                    )
                last_id = rows[-1][0].id
            EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            writer.save(path)
            return path
        except Exception:
            path.unlink(missing_ok=True)
            raise
        finally:
            writer.close()

    async def export_stocks(
        self,
        created_by: int,
        warehouse_id: int | None = None,
        keyword: str | None = None,
    ) -> TaskOut:
        return await self._execute_export(
            "stock_export",
            {"warehouse_id": warehouse_id, "keyword": keyword},
            created_by,
            lambda task_id: self._run_stocks_export(task_id, warehouse_id, keyword),
        )

    async def _run_stocks_export(
        self,
        task_id: str,
        warehouse_id: int | None,
        keyword: str | None,
    ) -> Path:
        stmt = (
            select(InvStock, BdGoods, BdWarehouse, BdUnit.name)
            .join(
                BdGoods,
                and_(
                    InvStock.goods_id == BdGoods.id,
                    BdGoods.tenant_id == self.tenant_id,
                    BdGoods.is_deleted.is_(False),
                ),
            )
            .join(
                BdWarehouse,
                and_(
                    InvStock.warehouse_id == BdWarehouse.id,
                    BdWarehouse.tenant_id == self.tenant_id,
                    BdWarehouse.is_deleted.is_(False),
                ),
            )
            .outerjoin(
                BdUnit,
                and_(
                    BdGoods.unit_id == BdUnit.id,
                    BdUnit.tenant_id == self.tenant_id,
                    BdUnit.is_deleted.is_(False),
                ),
            )
            .where(InvStock.tenant_id == self.tenant_id, InvStock.is_deleted.is_(False))
            .order_by(InvStock.id)
        )
        if warehouse_id is not None:
            stmt = stmt.where(InvStock.warehouse_id == warehouse_id)
        if keyword:
            stmt = stmt.where(BdGoods.name.ilike(f"%{keyword}%"))
        writer = ExcelWriter(
            [
                "仓库编码",
                "仓库名称",
                "商品编码",
                "商品名称",
                "规格",
                "单位名称",
                "账面数量",
                "锁定数量",
                "可用数量",
                "平均成本",
                "库存金额",
            ],
            "库存导出",
        )
        path = EXPORT_DIR / f"stock_export_{task_id}.xlsx"
        try:
            last_id = 0
            while True:
                rows = list(
                    (
                        await self.db.execute(
                            stmt.where(InvStock.id > last_id).limit(EXPORT_BATCH_SIZE),
                        )
                    ).all()
                )
                if not rows:
                    break
                for stock, goods, warehouse, unit_name in rows:
                    writer.append(
                        [
                            warehouse.code,
                            warehouse.name,
                            goods.code,
                            goods.name,
                            goods.spec or "",
                            unit_name or "",
                            str(stock.qty),
                            str(stock.locked_qty),
                            str(stock.available_qty),
                            str(stock.avg_cost),
                            str(stock.qty * stock.avg_cost),
                        ]
                    )
                last_id = rows[-1][0].id
            EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            writer.save(path)
            return path
        except Exception:
            path.unlink(missing_ok=True)
            raise
        finally:
            writer.close()

    async def export_stock_report(self, created_by: int, query: StockExportQuery) -> TaskOut:
        """I-01 库存导出：与列表同筛选，分批读取避免大结果集一次载入内存。"""
        params = query.model_dump(mode="json")
        return await self._execute_export(
            "stock_export",
            params,
            created_by,
            lambda task_id: self._run_stock_report_export(task_id, query),
        )

    async def _run_stock_report_export(self, task_id: str, query: StockExportQuery) -> Path:
        repo = InventoryRepository(self.db, tenant_id=self.tenant_id)
        # build_stock_query 自带 id 倒序；分批导出必须覆盖为升序，否则 last_id 游标会重复读行
        stmt = repo.build_stock_query(query).order_by(None).order_by(InvStock.id.asc())
        writer = ExcelWriter(
            [
                "仓库编码",
                "仓库名称",
                "商品编码",
                "商品名称",
                "规格",
                "单位",
                "账面数量",
                "锁定数量",
                "可用数量",
                "平均成本",
                "库存金额",
                "库存下限",
                "库存上限",
                "低于下限",
                "更新时间",
            ],
            "实时库存",
        )
        path = EXPORT_DIR / f"stock_export_{task_id}.xlsx"
        try:
            last_id = 0
            while True:
                rows = list(
                    (
                        await self.db.execute(
                            stmt.where(InvStock.id > last_id).limit(EXPORT_BATCH_SIZE)
                        )
                    ).all()
                )
                if not rows:
                    break
                for row in rows:
                    writer.append(
                        [
                            row.warehouse_code,
                            row.warehouse_name,
                            row.goods_code,
                            row.goods_name,
                            row.goods_spec or "",
                            row.unit_name or "",
                            str(row.qty),
                            str(row.locked_qty),
                            str(row.available_qty),
                            str(row.avg_cost),
                            str(row.stock_amount),
                            str(row.stock_lower),
                            str(row.stock_upper),
                            "是" if row.is_below_lower else "否",
                            str(row.updated_at),
                        ]
                    )
                last_id = int(rows[-1].id)
            EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            writer.save(path)
            return path
        except Exception:
            path.unlink(missing_ok=True)
            raise
        finally:
            writer.close()

    async def export_flow_report(self, created_by: int, query: FlowExportQuery) -> TaskOut:
        """I-02 流水导出：与列表同筛选，分批读取。"""
        params = query.model_dump(mode="json")
        return await self._execute_export(
            "flow_export",
            params,
            created_by,
            lambda task_id: self._run_flow_report_export(task_id, query),
        )

    async def _run_flow_report_export(self, task_id: str, query: FlowExportQuery) -> Path:
        repo = InventoryRepository(self.db, tenant_id=self.tenant_id)
        stmt = repo.build_flow_query(query).order_by(None).order_by(InvStockFlow.id.asc())
        writer = ExcelWriter(
            [
                "业务时间",
                "类型",
                "方向",
                "仓库编码",
                "仓库名称",
                "商品编码",
                "商品名称",
                "规格",
                "数量",
                "变动前",
                "变动后",
                "单位成本",
                "金额",
                "来源类型",
                "来源单号",
                "操作人",
                "备注",
                "写入时间",
            ],
            "出入库流水",
        )
        path = EXPORT_DIR / f"flow_export_{task_id}.xlsx"
        try:
            last_id = 0
            while True:
                rows = list(
                    (
                        await self.db.execute(
                            stmt.where(InvStockFlow.id > last_id).limit(EXPORT_BATCH_SIZE)
                        )
                    ).all()
                )
                if not rows:
                    break
                for row in rows:
                    writer.append(
                        [
                            str(row.biz_time),
                            row.flow_type,
                            "入库" if row.direction == 1 else "出库",
                            row.warehouse_code or "",
                            row.warehouse_name or "",
                            row.goods_code or "",
                            row.goods_name or "",
                            row.goods_spec or "",
                            str(row.qty),
                            str(row.before_qty),
                            str(row.after_qty),
                            str(row.unit_cost),
                            str(row.amount),
                            row.source_type or "",
                            row.source_no or "",
                            str(row.operator_id or ""),
                            row.remark or "",
                            str(row.created_at),
                        ]
                    )
                last_id = int(rows[-1].id)
            EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            writer.save(path)
            return path
        except Exception:
            path.unlink(missing_ok=True)
            raise
        finally:
            writer.close()

    async def export_inventory_report(
        self, created_by: int, query: InventoryReportQuery, user: SysUser
    ) -> TaskOut:
        """R-04 库存报表导出：与列表同筛选、同数据范围。"""
        return await self._execute_export(
            "inventory_report",
            {
                "report_type": query.report_type,
                "warehouse_id": query.warehouse_id,
                "category_id": query.category_id,
                "goods_id": query.goods_id,
                "start_date": query.start_date.isoformat() if query.start_date else None,
                "end_date": query.end_date.isoformat() if query.end_date else None,
                "keyword": query.keyword,
            },
            created_by,
            lambda task_id: self._run_inventory_report_export(task_id, query, user),
        )

    async def _run_inventory_report_export(
        self, task_id: str, query: InventoryReportQuery, user: SysUser
    ) -> Path:
        report = await InventoryReportService(self.db, self.tenant_id).get_report(user, query)
        headers = {
            "balance": [
                "仓库",
                "商品编码",
                "商品名称",
                "规格",
                "单位",
                "账面数量",
                "锁定数量",
                "可用数量",
                "平均成本",
                "库存金额",
            ],
            "flow": [
                "业务时间",
                "类型",
                "方向",
                "仓库",
                "商品编码",
                "商品名称",
                "数量",
                "变动前",
                "变动后",
                "单位成本",
                "金额",
                "来源单号",
            ],
            "alert": [
                "仓库",
                "商品编码",
                "商品名称",
                "预警类型",
                "当前数量",
                "阈值",
                "已处理",
                "触发时间",
                "库存金额",
            ],
            "aged": [
                "仓库",
                "商品编码",
                "商品名称",
                "最后出库日期",
                "呆滞天数",
                "数量",
                "平均成本",
                "库存金额",
            ],
        }[query.report_type]
        writer = ExcelWriter(headers, "库存报表")
        for row in report.items:
            if query.report_type == "balance":
                writer.append(
                    [
                        row["warehouseName"],
                        row["goodsCode"],
                        row["goodsName"],
                        row["goodsSpec"] or "",
                        row["unitName"] or "",
                        str(row["qty"]),
                        str(row["lockedQty"]),
                        str(row["availableQty"]),
                        str(row["avgCost"]),
                        str(row["amount"]),
                    ]
                )
            elif query.report_type == "flow":
                writer.append(
                    [
                        str(row["bizTime"]),
                        row["flowType"],
                        "入库" if row["direction"] == 1 else "出库",
                        row["warehouseName"] or "",
                        row["goodsCode"] or "",
                        row["goodsName"] or "",
                        str(row["qty"]),
                        str(row["beforeQty"]),
                        str(row["afterQty"]),
                        str(row["unitCost"]),
                        str(row["amount"]),
                        row["sourceNo"] or "",
                    ]
                )
            elif query.report_type == "alert":
                writer.append(
                    [
                        row["warehouseName"] or "",
                        row["goodsCode"] or "",
                        row["goodsName"] or "",
                        row["alertType"],
                        str(row["currentQty"]),
                        str(row["threshold"]),
                        "是" if row["handled"] else "否",
                        str(row["triggerTime"]),
                        str(row["amount"]),
                    ]
                )
            else:
                writer.append(
                    [
                        row["warehouseName"] or "",
                        row["goodsCode"] or "",
                        row["goodsName"] or "",
                        row["lastOutDate"],
                        str(row["agedDays"]),
                        str(row["qty"]),
                        str(row["avgCost"]),
                        str(row["amount"]),
                    ]
                )
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        path = EXPORT_DIR / f"inventory_report_{task_id}.xlsx"
        writer.save(path)
        writer.close()
        return path

    async def export_expenses(self, created_by: int, query: ExpenseQuery, user: SysUser) -> TaskOut:
        """F-05 费用导出：与列表同筛选、同数据范围。"""
        return await self._execute_export(
            "expense_export",
            {
                "type": query.type,
                "dept_id": query.dept_id,
                "applicant_id": query.applicant_id,
                "expense_date_start": (
                    query.expense_date_start.isoformat() if query.expense_date_start else None
                ),
                "expense_date_end": (
                    query.expense_date_end.isoformat() if query.expense_date_end else None
                ),
                "keyword": query.keyword,
            },
            created_by,
            lambda task_id: self._run_expense_export(task_id, query, user),
        )

    async def _run_expense_export(self, task_id: str, query: ExpenseQuery, user: SysUser) -> Path:
        rows = await ExpenseService(self.db, self.tenant_id).list_all(query, user)
        writer = ExcelWriter(
            ["费用单号", "费用类型", "金额", "费用日期", "部门", "申请人", "状态", "备注"],
            "费用管理",
        )
        for row in rows:
            writer.append(
                [
                    row.expense_no,
                    row.type,
                    str(row.amount),
                    row.expense_date.isoformat(),
                    row.dept_name or "",
                    row.applicant_name or "",
                    "已登记" if row.status == 1 else str(row.status),
                    row.remark or "",
                ]
            )
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        path = EXPORT_DIR / f"expense_export_{task_id}.xlsx"
        writer.save(path)
        writer.close()
        return path

    async def export_finance_report(
        self, created_by: int, query: FinanceReportQuery, user: SysUser
    ) -> TaskOut:
        """R-05 财务报表导出：与列表同筛选、同数据范围。"""
        return await self._execute_export(
            "finance_report",
            {
                "report_type": query.report_type,
                "start_date": query.start_date.isoformat() if query.start_date else None,
                "end_date": query.end_date.isoformat() if query.end_date else None,
                "customer_id": query.customer_id,
                "supplier_id": query.supplier_id,
                "dept_id": query.dept_id,
                "keyword": query.keyword,
            },
            created_by,
            lambda task_id: self._run_finance_report_export(task_id, query, user),
        )

    async def _run_finance_report_export(
        self, task_id: str, query: FinanceReportQuery, user: SysUser
    ) -> Path:
        report = await FinanceReportService(self.db, self.tenant_id).get_report(user, query)
        headers_by_type = {
            "receivable": [
                "单据日期",
                "来源单号",
                "客户",
                "应收金额",
                "已收金额",
                "未收金额",
                "状态",
            ],
            "payable": [
                "单据日期",
                "来源单号",
                "供应商",
                "应付金额",
                "已付金额",
                "未付金额",
                "状态",
            ],
            "receipt": [
                "收款单号",
                "收款日期",
                "客户",
                "收款金额",
                "已核销",
                "未分配",
                "方式",
                "账户",
            ],
            "payment": [
                "付款单号",
                "付款日期",
                "供应商",
                "付款金额",
                "已核销",
                "未分配",
                "方式",
                "账户",
            ],
            "profit": ["期间", "销售收入", "销售成本", "费用", "利润", "口径说明"],
        }
        writer = ExcelWriter(headers_by_type[query.report_type], "财务报表")
        for row in report.items:
            if query.report_type == "receivable":
                writer.append(
                    [
                        row["billDate"],
                        row["sourceNo"],
                        row["customerName"],
                        str(row["amount"]),
                        str(row["receivedAmount"]),
                        str(row["unreceivedAmount"]),
                        str(row["status"]),
                    ]
                )
            elif query.report_type == "payable":
                writer.append(
                    [
                        row["billDate"],
                        row["sourceNo"],
                        row["supplierName"],
                        str(row["amount"]),
                        str(row["paidAmount"]),
                        str(row["unpaidAmount"]),
                        str(row["status"]),
                    ]
                )
            elif query.report_type == "receipt":
                writer.append(
                    [
                        row["receiptNo"],
                        row["receiptDate"],
                        row["customerName"],
                        str(row["amount"]),
                        str(row["allocatedAmount"]),
                        str(row["unallocatedAmount"]),
                        row["method"],
                        row["account"],
                    ]
                )
            elif query.report_type == "payment":
                writer.append(
                    [
                        row["paymentNo"],
                        row["paymentDate"],
                        row["supplierName"],
                        str(row["amount"]),
                        str(row["allocatedAmount"]),
                        str(row["unallocatedAmount"]),
                        row["method"],
                        row["account"],
                    ]
                )
            else:
                writer.append(
                    [
                        row["period"],
                        str(row["revenue"]),
                        str(row["cost"]),
                        str(row["expense"]),
                        str(row["profit"]),
                        row["note"],
                    ]
                )
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        path = EXPORT_DIR / f"finance_report_{task_id}.xlsx"
        writer.save(path)
        writer.close()
        return path

    async def export_purchase_report(
        self, created_by: int, query: PurchaseReportQuery, user: SysUser
    ) -> TaskOut:
        """R-02 采购报表导出：与列表同筛选、同数据范围。"""
        return await self._execute_export(
            "purchase_report",
            {
                "view": query.view,
                "group_by": query.group_by,
                "start_date": query.start_date.isoformat() if query.start_date else None,
                "end_date": query.end_date.isoformat() if query.end_date else None,
                "supplier_id": query.supplier_id,
                "goods_id": query.goods_id,
                "warehouse_id": query.warehouse_id,
            },
            created_by,
            lambda task_id: self._run_purchase_report_export(task_id, query, user),
        )

    async def _run_purchase_report_export(
        self, task_id: str, query: PurchaseReportQuery, user: SysUser
    ) -> Path:
        report = await PurchaseReportService(self.db, self.tenant_id).get_report(user, query)
        writer = ExcelWriter(
            [
                "类型",
                "单据日期",
                "单号",
                "来源单号",
                "供应商",
                "商品编码",
                "商品名称",
                "仓库",
                "数量",
                "单价",
                "金额",
            ],
            "采购报表",
        )
        for row in report.items:
            if query.view == "detail":
                writer.append(
                    [
                        "入库" if row["type"] == "inbound" else "退货",
                        str(row["date"]),
                        row["docNo"],
                        row["sourceNo"],
                        row["supplierName"] or "",
                        row["goodsCode"] or "",
                        row["goodsName"] or "",
                        row["warehouseName"] or "",
                        str(row["qty"]),
                        str(row["price"]),
                        str(row["amount"]),
                    ]
                )
            elif query.view == "summary":
                writer.append(
                    [
                        str(row["groupName"] or ""),
                        str(row["inboundQty"]),
                        str(row["returnQty"]),
                        str(row["netQty"]),
                        str(row["inboundAmount"]),
                        str(row["returnAmount"]),
                        str(row["netAmount"]),
                    ]
                )
            else:
                writer.append(
                    [
                        str(row["rank"]),
                        row["supplierName"] or "",
                        str(row["netQty"]),
                        str(row["netAmount"]),
                    ]
                )
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        path = EXPORT_DIR / f"purchase_report_{task_id}.xlsx"
        writer.save(path)
        return path

    async def export_sales_report(
        self, created_by: int, query: SalesReportQuery, user: SysUser
    ) -> TaskOut:
        """R-03 销售报表导出：与列表同筛选、同数据范围。"""
        return await self._execute_export(
            "sales_report",
            {
                "view": query.view,
                "group_by": query.group_by,
                "start_date": query.start_date.isoformat() if query.start_date else None,
                "end_date": query.end_date.isoformat() if query.end_date else None,
                "customer_id": query.customer_id,
                "goods_id": query.goods_id,
                "warehouse_id": query.warehouse_id,
            },
            created_by,
            lambda task_id: self._run_sales_report_export(task_id, query, user),
        )

    async def _run_sales_report_export(
        self, task_id: str, query: SalesReportQuery, user: SysUser
    ) -> Path:
        report = await SalesReportService(self.db, self.tenant_id).get_report(user, query)
        writer = ExcelWriter(
            [
                "类型",
                "单据日期",
                "单号",
                "来源单号",
                "客户",
                "商品编码",
                "商品名称",
                "仓库",
                "数量",
                "单价",
                "金额",
            ],
            "销售报表",
        )
        for row in report.items:
            if query.view == "detail":
                writer.append(
                    [
                        "出库" if row["type"] == "outbound" else "退货",
                        str(row["date"]),
                        row["docNo"],
                        row["sourceNo"],
                        row["customerName"] or "",
                        row["goodsCode"] or "",
                        row["goodsName"] or "",
                        row["warehouseName"] or "",
                        str(row["qty"]),
                        str(row["price"]),
                        str(row["amount"]),
                    ]
                )
            elif query.view == "summary":
                writer.append(
                    [
                        str(row["groupName"] or ""),
                        str(row["outboundQty"]),
                        str(row["returnQty"]),
                        str(row["netQty"]),
                        str(row["outboundAmount"]),
                        str(row["returnAmount"]),
                        str(row["netAmount"]),
                    ]
                )
            else:
                writer.append(
                    [
                        str(row["rank"]),
                        str(row["rankName"] or ""),
                        str(row["netQty"]),
                        str(row["netAmount"]),
                    ]
                )
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        path = EXPORT_DIR / f"sales_report_{task_id}.xlsx"
        writer.save(path)
        return path

    async def export_report(self, created_by: int, report_type: str) -> TaskOut:
        # 通用报表接口仍只支持占位提示，采购报表走专用端点 /reports/purchase/export。
        raise AppException(ErrorCode.BAD_REQUEST, "通用报表数据尚未接入，请使用对应报表页的导出")

    async def export_statement(self, created_by: int, statement_id: int) -> TaskOut:
        """F-06 对账单导出：快照已生成，按行写出，不重算业务数据。"""

        async def run(task_id: str) -> Path:
            from app.services.statement import StatementService

            # 导出端点已校验 fin:statement:export；这里用读取权限一致的数据范围
            user = await self.db.get(SysUser, created_by)
            if user is None:
                raise AppException(ErrorCode.FORBIDDEN, "导出用户不存在")
            rows = await StatementService(self.db, self.tenant_id).export_rows(statement_id, user)
            writer = ExcelWriter(["业务日期", "来源单号", "摘要", "借方", "贷方", "余额"], "对账单")
            for row in rows:
                writer.append(
                    [
                        str(row.get("bizDate", "")),
                        str(row.get("sourceNo") or ""),
                        str(row.get("summary") or ""),
                        str(row.get("debitAmount", "0")),
                        str(row.get("creditAmount", "0")),
                        str(row.get("balance", "0")),
                    ]
                )
            EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            path = EXPORT_DIR / f"statement_export_{task_id}.xlsx"
            writer.save(path)
            return path

        return await self._execute_export(
            "statement_export", {"statement_id": statement_id}, created_by, run
        )

    async def import_goods(self, content: bytes, created_by: int) -> GoodsImportResult:
        parsed = parse_import_rows(content)
        if not parsed:
            raise AppException(ErrorCode.VALIDATION_ERROR, "文件为空或无有效数据行")
        paths, category_names = await self._category_maps()
        category_paths: dict[str, list[int]] = defaultdict(list)
        for category_id, path in paths.items():
            category_paths[path].append(category_id)
        units: dict[str, list[int]] = defaultdict(list)
        for unit in (
            await self.db.execute(
                select(BdUnit).where(
                    BdUnit.tenant_id == self.tenant_id,
                    BdUnit.is_deleted.is_(False),
                )
            )
        ).scalars():
            units[unit.name].append(unit.id)

        errors: list[GoodsImportErrorItem] = []
        prepared: list[BdGoods] = []
        seen_codes: set[str] = set()
        seen_barcodes: set[str] = set()
        service = GoodsService(self.db, self.tenant_id)
        for excel_row, item in parsed:
            row_errors: list[str] = []
            payload: dict = {
                field: to_str(item.get(header)) or None
                for field, header in FIELD_HEADERS.items()
                if field in {"code", "spec", "barcode", "remark"}
            }
            payload["name"] = to_str(item.get("商品名称"))
            code, barcode = payload["code"], payload["barcode"]
            if not code:
                row_errors.append("商品编码：不能为空")
            elif code in seen_codes:
                row_errors.append("商品编码：文件内重复")
            if barcode and barcode in seen_barcodes:
                row_errors.append("条码：文件内重复")
            if code:
                seen_codes.add(code)
            if barcode:
                seen_barcodes.add(barcode)
            for field, options in (("category_id", category_names), ("unit_id", units)):
                header = FIELD_HEADERS[field]
                name = to_str(item.get(header))
                if field == "category_id" and "/" in name:
                    options = category_paths
                ids = options.get(name, []) if name else []
                payload[field] = ids[0] if len(ids) == 1 else None
                if name and not ids:
                    row_errors.append(f"{header}：{name} 不存在，请先维护")
                elif name and len(ids) != 1:
                    row_errors.append(f"{header}：{name} 存在歧义，请填写完整分类路径")
            for field in ("cost_price", "sale_price", "stock_lower", "stock_upper"):
                header = FIELD_HEADERS[field]
                try:
                    payload[field] = to_decimal(item.get(header))
                except ValueError as exc:
                    row_errors.append(f"{header}：{exc}")
            status = to_str(item.get("状态"))
            if status in {"", "启用", "1"}:
                payload["status"] = 1
            elif status in {"停用", "0"}:
                payload["status"] = 0
            else:
                row_errors.append("状态：只能填写启用/停用或1/0")
            try:
                goods_payload = GoodsCreate.model_validate(payload)
            except ValidationError as exc:
                for error in exc.errors():
                    field = str(error["loc"][0]) if error["loc"] else "商品"
                    row_errors.append(f"{FIELD_HEADERS.get(field, field)}：{error['msg']}")
            else:
                if not row_errors:
                    try:
                        prepared.append(await service.prepare_create(goods_payload, created_by))
                    except AppException as exc:
                        row_errors.append(exc.message)
            if row_errors:
                errors.append(GoodsImportErrorItem(row=excel_row, errors=row_errors))
        if errors:
            await write_oper_log(
                self.db,
                tenant_id=self.tenant_id,
                operator_id=created_by,
                action="导入商品",
                status=0,
                result="validation failed",
                params={"total": len(parsed), "fail_count": len(errors)},
            )
            await self.db.commit()
            return GoodsImportResult(total=len(parsed), fail_count=len(errors), errors=errors)
        try:
            self.db.add_all(prepared)
            await self.db.flush()
            await write_oper_log(
                self.db,
                tenant_id=self.tenant_id,
                operator_id=created_by,
                action="导入商品",
                params={"total": len(parsed), "success_count": len(prepared)},
            )
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise AppException(
                ErrorCode.CONFLICT, "商品编码或条码发生并发冲突，整批未入库，请检查后重试"
            ) from exc
        except Exception:
            await self.db.rollback()
            raise
        return GoodsImportResult(success=True, total=len(parsed), success_count=len(prepared))
