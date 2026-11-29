"""库存预警业务逻辑（I-05）：实时上下限评估、呆滞扫描与处理。

数据闭环：
  inv_stock + bd_goods.stock_lower/upper + inv_stock_flow
  → inv_alert（同一仓库+商品+类型未处理只保留一条）
  → 预警页面 / 经营看板未处理数量。

触发口径：
  - 低于下限：stock_lower > 0 且 qty < stock_lower；
  - 高于上限：stock_upper > 0 且 qty > stock_upper；
  - 呆滞：qty > 0 且距最近出库日（无出库按首次入库日）>= inventory.alert.stale_days。
  - 条件消失时把未处理预警置为 handled=true（保留历史），条件再次出现可新建。

所有写操作由调用方事务统一提交；扫描可独立提交或由幂等包装器管理。
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, ErrorCode
from app.models.inventory import InvAlert, InvStock
from app.models.sys import SysUser
from app.repositories.inventory_alert import InventoryAlertRepository
from app.schemas.common import PageResult
from app.schemas.inventory_alert import (
    ALERT_TYPE_NAMES,
    AlertHandleIn,
    AlertOut,
    AlertQuery,
    StaleScanResult,
)
from app.services.audit import write_oper_log
from app.services.config import ConfigService
from app.utils.pagination import paginate_result

ALERT_LOW = 1
ALERT_HIGH = 2
ALERT_STALE = 3

DEFAULT_STALE_DAYS = 90
MAX_STALE_DAYS = 3650
STALE_CONFIG_KEY = "inventory.alert.stale_days"


def _as_date(value: object) -> date | None:
    """把数据库取回的业务时间归一成日期，兼容 SQLite 字符串与短时区写法。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) >= 3 and text[-3] in {"+", "-"} and text[-2:].isdigit():
        text = f"{text[:-3]}{text[-3:]}:00"
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None


class InventoryAlertService:
    """库存预警：列表 / 处理 / 库存变动实时评估 / 呆滞扫描。"""

    OPER_MODULE = "库存管理"

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        self._db = db
        self._tenant_id = tenant_id
        self._repo = InventoryAlertRepository(db, tenant_id=tenant_id)

    # ---------- 查询 / 处理 ----------

    async def list_alerts(self, query: AlertQuery, user: SysUser) -> PageResult[AlertOut]:
        """分页查询预警：未处理优先，触发时间倒序。

        预警是系统派生的租户级运营信号，不按 created_by 做数据范围过滤；
        访问控制由 inv:alert:list 权限负责。
        """
        stmt = self._repo.build_query(query)
        rows, total = await self._repo.paginate(stmt, query.page, query.page_size)
        items = [self._row_to_out(row) for row in rows]
        return paginate_result(items, total, query.page, query.page_size)

    async def handle_alert(
        self,
        alert_id: int,
        payload: AlertHandleIn,
        user: SysUser,
        *,
        commit: bool = True,
    ) -> AlertOut:
        """处理预警：只改预警状态，不改库存；重复处理返回 409。"""
        try:
            alert = await self._repo.get_with_lock(alert_id, for_update=True)
            if alert is None or alert.is_deleted:
                raise AppException(ErrorCode.NOT_FOUND, "库存预警不存在")
            if alert.handled:
                raise AppException(ErrorCode.CONFLICT, "该库存预警已处理，不能重复处理")
            now = datetime.now(UTC)
            alert.handled = True
            alert.handled_by = user.id
            alert.handled_at = now
            alert.version = int(alert.version) + 1
            alert.updated_by = user.id
            if payload.remark is not None:
                alert.remark = payload.remark
            await write_oper_log(
                self._db,
                tenant_id=self._tenant_id,
                operator_id=user.id,
                action="处理库存预警",
                module=self.OPER_MODULE,
                params={
                    "alertId": int(alert.id),
                    "warehouseId": int(alert.warehouse_id),
                    "goodsId": int(alert.goods_id),
                    "alertType": int(alert.alert_type),
                },
            )
            await self._db.flush()
            row = await self._repo.get_out_row(alert.id)
            if row is None:
                raise AppException(ErrorCode.NOT_FOUND, "库存预警不存在")
            result = self._row_to_out(row)
            if commit:
                await self._db.commit()
            return result
        except Exception:
            if commit:
                await self._db.rollback()
            raise

    # ---------- 库存变动后实时评估 ----------

    async def evaluate_stock(
        self,
        warehouse_id: int,
        goods_id: int,
        current_qty: Decimal | int | str,
        *,
        outbound: bool = False,
        created_by: int = 0,
        trigger_time: datetime | None = None,
    ) -> None:
        """评估单个仓库+商品的上下限；出库时同步关闭呆滞预警。

        由库存写路径在持有 inv_stock 行锁的同一事务内调用，
        同一库存行的并发写被串行化，因此未处理预警不会重复插入。
        """
        thresholds = await self._repo.get_goods_thresholds(goods_id)
        if thresholds is None:
            return
        lower, upper = thresholds
        qty = Decimal(str(current_qty))
        now = trigger_time or datetime.now(UTC)

        await self._sync_alert(
            warehouse_id,
            goods_id,
            ALERT_LOW,
            lower > 0 and qty < lower,
            qty,
            lower,
            now,
            created_by,
        )
        await self._sync_alert(
            warehouse_id,
            goods_id,
            ALERT_HIGH,
            upper > 0 and qty > upper,
            qty,
            upper,
            now,
            created_by,
        )
        if outbound:
            await self._sync_alert(
                warehouse_id,
                goods_id,
                ALERT_STALE,
                False,
                qty,
                Decimal("0"),
                now,
                created_by,
                close_remark="已发生出库，呆滞条件消失",
            )

    # ---------- 呆滞扫描 ----------

    async def scan_stale(
        self, *, operator_id: int | None = None, commit: bool = True
    ) -> StaleScanResult:
        """扫描呆滞库存：按最近出库日（无出库按首次入库日）与配置天数比较。

        可在每日定时任务中调用；也提供 HTTP 手动触发入口。
        """
        try:
            days = await self._stale_days()
            rows = await self._repo.list_stock_reference_rows()
            today = date.today()
            now = datetime.now(UTC)
            created = updated = closed = 0

            for stock, last_out_time, first_in_time in rows:
                stock: InvStock
                last_out = stock.last_out_date or _as_date(last_out_time)
                first_in = stock.first_in_date or _as_date(first_in_time)
                # 历史数据回填：后续扫描与 R-04 呆滞报表直接读库存表字段
                if stock.last_out_date is None and last_out is not None:
                    stock.last_out_date = last_out
                if stock.first_in_date is None and first_in is not None:
                    stock.first_in_date = first_in

                reference = last_out or first_in
                active = (
                    Decimal(str(stock.qty)) > 0
                    and reference is not None
                    and (today - reference).days >= days
                )
                status = await self._sync_alert(
                    int(stock.warehouse_id),
                    int(stock.goods_id),
                    ALERT_STALE,
                    active,
                    Decimal(str(stock.qty)),
                    Decimal(days),
                    now,
                    int(stock.created_by or 0),
                    close_remark="呆滞条件消失，系统自动关闭",
                )
                if status == "created":
                    created += 1
                elif status == "updated":
                    updated += 1
                elif status == "closed":
                    closed += 1

            await self._db.flush()
            if operator_id is not None:
                await write_oper_log(
                    self._db,
                    tenant_id=self._tenant_id,
                    operator_id=operator_id,
                    action="扫描呆滞库存预警",
                    module=self.OPER_MODULE,
                    params={
                        "days": days,
                        "scanned": len(rows),
                        "created": created,
                        "updated": updated,
                        "closed": closed,
                    },
                )
            result = StaleScanResult(
                days=days,
                scanned=len(rows),
                created=created,
                updated=updated,
                closed=closed,
            )
            if commit:
                await self._db.commit()
            return result
        except Exception:
            if commit:
                await self._db.rollback()
            raise

    # ---------- 内部辅助 ----------

    async def _sync_alert(
        self,
        warehouse_id: int,
        goods_id: int,
        alert_type: int,
        active: bool,
        current_qty: Decimal,
        threshold: Decimal,
        now: datetime,
        created_by: int,
        *,
        close_remark: str | None = None,
    ) -> str:
        """按条件同步未处理预警，返回 created / updated / closed / unchanged。"""
        existing = await self._repo.find_unhandled(
            warehouse_id, goods_id, alert_type, for_update=True
        )
        if active:
            if existing is None:
                self._db.add(
                    InvAlert(
                        tenant_id=self._tenant_id,
                        warehouse_id=warehouse_id,
                        goods_id=goods_id,
                        alert_type=alert_type,
                        current_qty=current_qty,
                        threshold=threshold,
                        handled=False,
                        trigger_time=now,
                        created_by=created_by or None,
                        updated_by=created_by or None,
                    )
                )
                await self._db.flush()
                return "created"
            changed = (
                Decimal(str(existing.current_qty)) != current_qty
                or Decimal(str(existing.threshold)) != threshold
            )
            if changed:
                existing.current_qty = current_qty
                existing.threshold = threshold
                existing.version = int(existing.version) + 1
                await self._db.flush()
                return "updated"
            return "unchanged"

        if existing is None:
            return "unchanged"
        # 条件消失：置为已处理释放部分唯一索引，保留历史可追溯
        existing.handled = True
        existing.handled_by = None
        existing.handled_at = now
        existing.remark = close_remark or "条件已消失，系统自动关闭"
        existing.version = int(existing.version) + 1
        await self._db.flush()
        return "closed"

    async def _stale_days(self) -> int:
        raw = await ConfigService(self._db).get_value(STALE_CONFIG_KEY, str(DEFAULT_STALE_DAYS))
        try:
            days = int(str(raw).strip())
        except (TypeError, ValueError):
            days = DEFAULT_STALE_DAYS
        return max(1, min(days, MAX_STALE_DAYS))

    @staticmethod
    def _row_to_out(row: Any) -> AlertOut:
        return AlertOut(
            id=int(row.id),
            warehouse_id=int(row.warehouse_id),
            warehouse_name=row.warehouse_name,
            goods_id=int(row.goods_id),
            goods_code=row.goods_code,
            goods_name=row.goods_name,
            goods_spec=row.goods_spec,
            category_id=int(row.category_id) if row.category_id else None,
            category_name=row.category_name,
            alert_type=int(row.alert_type),
            alert_type_name=ALERT_TYPE_NAMES.get(int(row.alert_type), "未知"),
            current_qty=Decimal(str(row.current_qty)),
            threshold=Decimal(str(row.threshold)),
            handled=bool(row.handled),
            handled_by=int(row.handled_by) if row.handled_by else None,
            handled_at=row.handled_at,
            trigger_time=row.trigger_time,
            remark=row.remark,
            created_at=row.created_at,
        )
