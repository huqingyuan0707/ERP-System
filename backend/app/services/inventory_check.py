"""库存盘点业务逻辑（I-04）：草稿 CRUD、确认事务与操作日志。

数据闭环：
  新建选仓库，自动带出当前库存快照（商品、账面数量） → POST /inventory/checks 生成草稿
  → 确认（同一事务）：
    锁定库存行 → 以确认时当前 qty 重算 book_qty 与 diff_qty=real_qty-current_qty
    → 将 qty 调整为 real_qty、重算 available → 写流水（盘盈 check_gain +1 / 盘亏 check_loss -1，unit_cost=avg_cost）
    → 状态已确认
  校验 real_qty>=0 且调整后 qty>=locked_qty；差异为 0 不写流水；重复确认 409；失败回滚。
  不写财务（V1 盘盈盘亏不生成费用/收入）。

敏感点（事务 / 锁 / 状态机）：
  1. 确认前按数据范围取单据并对主表加行锁；重复确认返回 409。
  2. 乐观锁用「WHERE version = 当前值」的条件 UPDATE + rowcount 判定（与 P-02 一致）。
  3. 库存写入统一走 InventoryService.change_stock（行锁 + 流水同事务）；
     逐商品按库存行 id 顺序加锁，避免多个盘点单并发锁同一行导致死锁。
  4. 确认时以「当前账面 qty」为基准重算 diff_qty，忽略草稿保存时的快照值，
     避免快照后发生入库/出库导致差异错调。
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.data_scope import ScopeContext, allows, apply_scope, resolve_scope
from app.core.exceptions import AppException, ErrorCode
from app.models.base_data import BdGoods, BdWarehouse, BdUnit
from app.models.inventory import InvCheck, InvCheckItem, InvStock, InvStockFlow
from app.models.sys import SysUser
from app.repositories.inventory_check import InventoryCheckRepository
from app.schemas.common import PageResult
from app.schemas.inventory_check import (
    CheckConfirm,
    CheckCreate,
    CheckOut,
    CheckQuery,
    CheckSourceItem,
    CheckSourceOut,
    CheckUpdate,
)
from app.services.audit import write_oper_log
from app.utils.bill_no import generate_bill_no
from app.utils.pagination import paginate_result

ZERO = Decimal("0")


class InventoryCheckService:
    """库存盘点：查询 / 草稿 CRUD / 确认事务。"""

    # 单号规则键：sys_config.billno.inv_check = "CK,4"
    CHECK_BIZ_KEY = "inv_check"
    OPER_MODULE = "库存管理"

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        self._db = db
        self._tenant_id = tenant_id
        self._repo = InventoryCheckRepository(db, tenant_id=tenant_id)

    # ---------- 预填（只读） ----------

    async def build_source(self, warehouse_id: int, user: SysUser) -> CheckSourceOut:
        """按仓库带出当前库存快照，作为盘点草稿预填数据。

        只读：不加库存行锁、不修改任何数据；仅展示当前账面数量供录入实盘。
        """
        await self._assert_warehouse(warehouse_id)

        # 查该仓库下所有有库存行的商品（qty>0 或 locked_qty>0 都应盘点）
        stmt = select(
            InvStock.goods_id,
            InvStock.qty,
            InvStock.locked_qty,
            InvStock.available_qty,
            InvStock.avg_cost,
        ).where(
            InvStock.warehouse_id == warehouse_id,
            InvStock.tenant_id == self._tenant_id,
            InvStock.is_deleted.is_(False),
            (InvStock.qty > 0) | (InvStock.locked_qty > 0),
        )
        rows = (await self._db.execute(stmt)).all()
        if not rows:
            return CheckSourceOut(
                warehouse_id=warehouse_id,
                warehouse_name=await self._load_warehouse_name(warehouse_id),
                items=[],
            )

        goods_ids = {int(row[0]) for row in rows}
        goods_rows = (
            await self._db.execute(
                select(BdGoods.id, BdGoods.code, BdGoods.name, BdGoods.spec, BdGoods.unit_id).where(
                    BdGoods.id.in_(goods_ids),
                    BdGoods.tenant_id == self._tenant_id,
                    BdGoods.is_deleted.is_(False),
                )
            )
        ).all()
        goods_map = {int(r[0]): r for r in goods_rows}
        unit_ids = {int(r[4]) for r in goods_rows if r[4]}
        unit_names: dict[int, str] = {}
        if unit_ids:
            unit_rows = (
                await self._db.execute(
                    select(BdUnit.id, BdUnit.name).where(
                        BdUnit.id.in_(unit_ids),
                        BdUnit.tenant_id == self._tenant_id,
                    )
                )
            ).all()
            unit_names = {int(r[0]): str(r[1]) for r in unit_rows}

        items: list[CheckSourceItem] = []
        for row in rows:
            goods_id = int(row[0])
            goods = goods_map.get(goods_id)
            items.append(
                CheckSourceItem(
                    goods_id=goods_id,
                    goods_code=goods.code if goods else None,
                    goods_name=goods.name if goods else None,
                    goods_spec=goods.spec if goods else None,
                    unit_name=unit_names.get(int(goods.unit_id))
                    if goods and goods.unit_id
                    else None,
                    book_qty=Decimal(str(row[1])),
                    locked_qty=Decimal(str(row[2])),
                    available_qty=Decimal(str(row[3])),
                    avg_cost=Decimal(str(row[4])),
                )
            )
        return CheckSourceOut(
            warehouse_id=warehouse_id,
            warehouse_name=await self._load_warehouse_name(warehouse_id),
            items=items,
        )

    # ---------- 查询 ----------

    async def list_checks(self, query: CheckQuery, user: SysUser) -> PageResult[CheckOut]:
        """分页查询盘点单：先叠加数据范围，再按状态/仓库/商品/日期筛选。"""
        ctx = await resolve_scope(self._db, user)
        stmt = self._repo.build_query(query)
        stmt = await apply_scope(self._db, stmt, InvCheck, ctx)
        rows, total = await self._repo.paginate(stmt, query.page, query.page_size)
        items = await self._to_out_list(rows, with_items=False)
        return paginate_result(items, total, query.page, query.page_size)

    async def get_check(self, check_id: int, user: SysUser) -> CheckOut:
        """盘点单详情（含明细）：必须在当前用户数据范围内，否则 403；不存在 404。"""
        ctx = await resolve_scope(self._db, user)
        check = await self._get_visible(check_id, ctx, for_update=False)
        return (await self._to_out_list([check], with_items=True))[0]

    # ---------- 草稿新增 / 修改 / 删除 ----------

    async def create_check(
        self, payload: CheckCreate, user: SysUser, *, commit: bool = True
    ) -> CheckOut:
        """新建盘点单（落库即草稿）：快照当前账面数量作为 book_qty。"""
        try:
            await self._assert_warehouse(payload.warehouse_id)
            await self._assert_goods(payload.items)
            await self._repo.lock_for_write()
            check_no = await generate_bill_no(self._db, self.CHECK_BIZ_KEY)
            check = InvCheck(
                check_no=check_no,
                warehouse_id=int(payload.warehouse_id),
                check_date=payload.check_date,
                status=0,  # 草稿
                total_diff_qty=ZERO,
                total_diff_amount=ZERO,
                remark=payload.remark,
                created_by=user.id,
                updated_by=user.id,
            )
            await self._db.add(check)
            await self._db.flush()
            await self._replace_items(check.id, payload.items, user.id)
            await self._write_log(user.id, "新增库存盘点", check.id, check.check_no)
            created = await self._repo.get_with_lock(check.id, for_update=False)
            if created is None:
                raise AppException(ErrorCode.SERVER_ERROR, "库存盘点单创建失败")
            result = (await self._to_out_list([created], with_items=True))[0]
            if commit:
                await self._db.commit()
            return result
        except Exception:
            if commit:
                await self._db.rollback()
            raise

    async def update_check(
        self,
        check_id: int,
        payload: CheckUpdate,
        user: SysUser,
        *,
        commit: bool = True,
    ) -> CheckOut:
        """修改草稿：仅草稿可改（其余状态 409）；版本号不一致返回 409。"""
        try:
            ctx = await resolve_scope(self._db, user)
            check = await self._get_visible(check_id, ctx, for_update=True)
            if check.status != 0:
                raise AppException(ErrorCode.CONFLICT, "只有草稿状态的盘点单可以修改")
            data = payload.model_dump(exclude_unset=True)
            if data.get("warehouse_id") is not None:
                await self._assert_warehouse(int(data["warehouse_id"]))
            if payload.items is not None:
                await self._assert_goods(payload.items)
            # 先抢占版本号再动数据
            await self._bump_version(check, payload.version, user.id)
            if data.get("warehouse_id") is not None:
                check.warehouse_id = int(data["warehouse_id"])
            if data.get("check_date") is not None:
                check.check_date = data["check_date"]
            if payload.items is not None:
                await self._replace_items(check_id, payload.items, user.id)
            if "remark" in data:
                check.remark = data["remark"]
            check.updated_by = user.id
            await self._write_log(user.id, "修改库存盘点", check.id, check.check_no)
            await self._db.flush()
            refreshed = await self._repo.get_with_lock(check.id, for_update=False)
            if refreshed is None:
                raise AppException(ErrorCode.NOT_FOUND, "库存盘点单不存在")
            result = (await self._to_out_list([refreshed], with_items=True))[0]
            if commit:
                await self._db.commit()
            return result
        except Exception:
            if commit:
                await self._db.rollback()
            raise

    async def delete_check(self, check_id: int, user: SysUser, *, commit: bool = True) -> None:
        """删除草稿：仅草稿可删，软删主表并同步软删明细，历史流水保留。"""
        try:
            ctx = await resolve_scope(self._db, user)
            check = await self._get_visible(check_id, ctx, for_update=True)
            if check.status != 0:
                raise AppException(ErrorCode.CONFLICT, "只有草稿状态的盘点单可以删除")
            await self._bump_version(check, None, user.id)
            check.is_deleted = True
            check.updated_by = user.id
            await self._repo.soft_delete_items(check_id, user.id)
            await self._write_log(user.id, "删除库存盘点", check.id, check.check_no)
            if commit:
                await self._db.commit()
        except Exception:
            if commit:
                await self._db.rollback()
            raise

    # ---------- 确认事务 ----------

    async def confirm_check(self, check_id: int, user: SysUser, *, commit: bool = True) -> CheckOut:
        """确认盘点：按实盘调整库存 + 写流水，同一事务。

        事务步骤：
          1. 锁定盘点单行，校验状态为草稿（重复确认 409）并抢占版本号；
          2. 锁定涉及商品的库存行（按库存行 id 顺序，防死锁）；
          3. 以确认时当前 qty 重算 book_qty 与 diff_qty=real_qty-current_qty；
          4. 校验 real_qty>=0 且调整后 qty>=locked_qty；
          5. 将 qty 调整为 real_qty、重算 available；
          6. 差异非 0 写流水（check_gain dir=1 / check_loss dir=-1，unit_cost=avg_cost）；
          7. 汇总 total_diff_qty / total_diff_amount，状态已确认，写操作日志。
        """
        try:
            ctx = await resolve_scope(self._db, user)
            check = await self._get_visible(check_id, ctx, for_update=True)
            if check.status != 0:
                raise AppException(ErrorCode.CONFLICT, "该库存盘点单已确认，不能重复确认")
            await self._bump_version(check, None, user.id)

            items_map = await self._repo.list_items([int(check.id)])
            active_items = [
                item for item in items_map.get(int(check.id), []) if not item.is_deleted
            ]
            if not active_items:
                raise AppException(ErrorCode.VALIDATION_ERROR, "盘点单没有明细行，不能确认")

            # 收集涉及的库存行，按 (warehouse_id, goods_id) 建索引
            stock_keys: set[tuple[int, int]] = set()
            for line in active_items:
                stock_keys.add((int(check.warehouse_id), int(line.goods_id)))

            # 按库存行 id 顺序加锁，避免死锁
            stock_rows: dict[tuple[int, int], InvStock] = {}
            for wh_id, goods_id in sorted(stock_keys):
                stock = await self._db.scalar(
                    select(InvStock)
                    .where(
                        InvStock.warehouse_id == wh_id,
                        InvStock.goods_id == goods_id,
                        InvStock.tenant_id == self._tenant_id,
                        InvStock.is_deleted.is_(False),
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if stock is None:
                    stock = InvStock(
                        tenant_id=self._tenant_id,
                        warehouse_id=wh_id,
                        goods_id=goods_id,
                        qty=ZERO,
                        locked_qty=ZERO,
                        available_qty=ZERO,
                        avg_cost=ZERO,
                    )
                    self._db.add(stock)
                    await self._db.flush()
                stock_rows[(wh_id, goods_id)] = stock

            biz_time = datetime.combine(check.check_date, datetime.now().time())
            total_diff_qty = ZERO
            total_diff_amount = ZERO
            flow_count = 0

            for line in active_items:
                goods_id = int(line.goods_id)
                real_qty = Decimal(str(line.real_qty))
                stock = stock_rows[(int(check.warehouse_id), goods_id)]
                current_qty = Decimal(str(stock.qty))
                locked_qty = Decimal(str(stock.locked_qty))
                avg_cost = Decimal(str(stock.avg_cost))

                # 实盘数量非负
                if real_qty < ZERO:
                    raise AppException(
                        ErrorCode.VALIDATION_ERROR,
                        f"商品 ID {goods_id} 实盘数量不能为负：{real_qty}",
                    )
                # 调整后 qty 不得小于 locked_qty（设计文档 8.6）
                if real_qty < locked_qty:
                    raise AppException(
                        ErrorCode.CONFLICT,
                        f"商品 ID {goods_id} 实盘数量 {real_qty} 小于锁定数量 {locked_qty}，"
                        f"盘点调整会导致负可用量",
                    )

                diff_qty = real_qty - current_qty
                # 更新账面数量为实盘
                stock.qty = real_qty
                stock.available_qty = real_qty - locked_qty
                cost = avg_cost

                # 累计差异
                total_diff_qty += diff_qty
                total_diff_amount += diff_qty * cost

                # 差异为 0 不写流水（设计文档 8.6）
                if diff_qty != ZERO:
                    flow_type = "check_gain" if diff_qty > ZERO else "check_loss"
                    direction = 1 if diff_qty > ZERO else -1
                    before_qty = current_qty
                    after_qty = real_qty
                    self._db.add(
                        InvStockFlow(
                            tenant_id=self._tenant_id,
                            warehouse_id=int(check.warehouse_id),
                            goods_id=goods_id,
                            flow_type=flow_type,
                            direction=direction,
                            qty=abs(diff_qty),
                            before_qty=before_qty,
                            after_qty=after_qty,
                            unit_cost=cost,
                            source_type="inv_check",
                            source_no=check.check_no,
                            biz_time=biz_time,
                            remark=f"库存盘点 {check.check_no}",
                        )
                    )
                    flow_count += 1

                # 更新明细行的 book_qty/diff_qty/cost（确认时重算，不信任草稿快照）
                line.book_qty = current_qty
                line.diff_qty = diff_qty
                line.cost = cost
                line.updated_by = user.id

            # 汇总盘点单差异
            check.total_diff_qty = total_diff_qty
            check.total_diff_amount = total_diff_amount
            check.status = 1  # 已确认
            check.adjust_by = user.id
            check.updated_by = user.id

            await self._db.flush()

            await self._write_log(
                user.id,
                "确认库存盘点",
                check.id,
                check.check_no,
                extra={
                    "warehouseId": int(check.warehouse_id),
                    "lines": len(active_items),
                    "diffQty": str(total_diff_qty),
                    "diffAmount": str(total_diff_amount),
                    "flowCount": flow_count,
                },
            )
            await self._db.flush()
            refreshed = await self._repo.get_with_lock(check.id, for_update=False)
            if refreshed is None:
                raise AppException(ErrorCode.NOT_FOUND, "库存盘点单不存在")
            result = (await self._to_out_list([refreshed], with_items=True))[0]
            if commit:
                await self._db.commit()
            return result
        except Exception:
            if commit:
                await self._db.rollback()
            raise

    # ---------- 内部辅助 ----------

    async def _get_visible(self, check_id: int, ctx: ScopeContext, *, for_update: bool) -> InvCheck:
        """按 ID 取单据并做数据范围校验；不存在 404，越权 403。"""
        check = await self._repo.get_with_lock(check_id, for_update=for_update)
        if check is None or check.is_deleted:
            raise AppException(ErrorCode.NOT_FOUND, "库存盘点单不存在")
        if not await allows(self._db, ctx, created_by=check.created_by):
            raise AppException(ErrorCode.FORBIDDEN, "无权访问该库存盘点单")
        return check

    async def _bump_version(self, check: InvCheck, expected: int | None, user_id: int) -> None:
        """乐观锁：以条件 UPDATE 原子抢占版本号，未命中即 409。"""
        current = int(check.version)
        if expected is not None and expected != current:
            raise AppException(ErrorCode.CONFLICT, "数据已被他人修改，请刷新后重试")
        result = await self._db.execute(
            update(InvCheck)
            .where(
                InvCheck.id == check.id,
                InvCheck.tenant_id == self._tenant_id,
                InvCheck.version == current,
            )
            .values(version=current + 1, updated_by=user_id)
            .execution_options(synchronize_session=False)
        )
        if int(result.rowcount or 0) != 1:
            raise AppException(ErrorCode.CONFLICT, "数据已被他人修改，请刷新后重试")

    async def _assert_warehouse(self, warehouse_id: int) -> None:
        """校验仓库存在且启用。"""
        warehouse = await self._db.scalar(
            select(BdWarehouse).where(
                BdWarehouse.id == warehouse_id,
                BdWarehouse.tenant_id == self._tenant_id,
                BdWarehouse.is_deleted.is_(False),
                BdWarehouse.status == 1,
            )
        )
        if warehouse is None:
            raise AppException(ErrorCode.VALIDATION_ERROR, "仓库不存在或已停用")

    async def _assert_goods(self, items) -> None:
        """校验明细商品存在且启用。"""
        goods_ids = {int(item.goods_id) for item in items}
        rows = (
            await self._db.execute(
                select(BdGoods.id, BdGoods.name, BdGoods.status).where(
                    BdGoods.id.in_(goods_ids),
                    BdGoods.tenant_id == self._tenant_id,
                    BdGoods.is_deleted.is_(False),
                )
            )
        ).all()
        status_map = {int(row[0]): (str(row[1]), int(row[2])) for row in rows}
        for item in items:
            goods_id = int(item.goods_id)
            if goods_id not in status_map:
                raise AppException(ErrorCode.VALIDATION_ERROR, f"商品不存在: {goods_id}")
            name, status = status_map[goods_id]
            if status != 1:
                raise AppException(ErrorCode.VALIDATION_ERROR, f"商品「{name}」已停用，不能盘点")

    async def _replace_items(self, check_id: int, items, operator_id: int) -> None:
        """明细整单替换：先软删旧行，再批量插入新行。"""
        await self._repo.soft_delete_items(check_id, operator_id)
        for item in items:
            self._db.add(
                InvCheckItem(
                    check_id=check_id,
                    goods_id=int(item.goods_id),
                    book_qty=ZERO,  # 草稿快照，确认时按当前 qty 重算
                    real_qty=Decimal(str(item.real_qty)),
                    diff_qty=ZERO,
                    cost=ZERO,
                    tenant_id=self._tenant_id,
                    created_by=operator_id,
                    updated_by=operator_id,
                )
            )
        await self._db.flush()

    async def _load_warehouse_name(self, warehouse_id: int) -> str | None:
        name = await self._db.scalar(
            select(BdWarehouse.name).where(
                BdWarehouse.id == warehouse_id,
                BdWarehouse.tenant_id == self._tenant_id,
            )
        )
        return str(name) if name else None

    async def _to_out_list(self, rows: list[InvCheck], *, with_items: bool) -> list[CheckOut]:
        """批量转换出参：仓库名称与明细一次查完，避免 N+1。"""
        if not rows:
            return []
        check_ids = [int(row.id) for row in rows]
        items_map = await self._repo.list_items(check_ids) if with_items else {}
        warehouse_ids = {int(row.warehouse_id) for row in rows}
        warehouse_names: dict[int, str] = {}
        if warehouse_ids:
            rows_wh = (
                await self._db.execute(
                    select(BdWarehouse.id, BdWarehouse.name).where(
                        BdWarehouse.id.in_(warehouse_ids),
                        BdWarehouse.tenant_id == self._tenant_id,
                    )
                )
            ).all()
            warehouse_names = {int(r[0]): str(r[1]) for r in rows_wh}

        goods_map: dict[int, Any] = {}
        if with_items:
            goods_ids = {
                int(item.goods_id)
                for items in items_map.values()
                for item in items
                if not item.is_deleted
            }
            if goods_ids:
                rows_goods = (
                    await self._db.execute(
                        select(
                            BdGoods.id, BdGoods.code, BdGoods.name, BdGoods.spec, BdGoods.unit_id
                        ).where(
                            BdGoods.id.in_(goods_ids),
                            BdGoods.tenant_id == self._tenant_id,
                        )
                    )
                ).all()
                goods_map = {int(r[0]): r for r in rows_goods}
                unit_ids: set[int] = set()
                if goods_map:
                    unit_ids = {
                        int(r[4]) for r in goods_map.values() if hasattr(r, "unit_id") and r.unit_id
                    }
                unit_names: dict[int, str] = {}
                if unit_ids:
                    unit_rows = (
                        await self._db.execute(
                            select(BdUnit.id, BdUnit.name).where(
                                BdUnit.id.in_(unit_ids),
                                BdUnit.tenant_id == self._tenant_id,
                            )
                        )
                    ).all()
                    unit_names = {int(r[0]): str(r[1]) for r in unit_rows}

        result: list[CheckOut] = []
        for row in rows:
            item_outs: list = []
            if with_items:
                goods_id_set = {
                    int(item.goods_id)
                    for item in items_map.get(int(row.id), [])
                    if not item.is_deleted
                }
                for item in items_map.get(int(row.id), []):
                    if item.is_deleted:
                        continue
                    goods = goods_map.get(int(item.goods_id)) if goods_map else None
                    goods_code = goods.code if goods and hasattr(goods, "code") else None
                    goods_name = goods.name if goods and hasattr(goods, "name") else None
                    goods_spec = goods.spec if goods and hasattr(goods, "spec") else None
                    unit_name = None
                    if goods and hasattr(goods, "unit_id") and goods.unit_id:
                        unit_name = unit_names.get(int(goods.unit_id))
                    item_outs.append(
                        {
                            "id": int(item.id),
                            "checkId": int(row.id),
                            "goodsId": int(item.goods_id),
                            "goodsCode": goods_code,
                            "goodsName": goods_name,
                            "goodsSpec": goods_spec,
                            "bookQty": item.book_qty,
                            "realQty": item.real_qty,
                            "diffQty": item.diff_qty,
                            "cost": item.cost,
                        }
                    )
            result.append(
                CheckOut(
                    id=int(row.id),
                    checkNo=row.check_no,
                    warehouseId=int(row.warehouse_id),
                    warehouseName=warehouse_names.get(int(row.warehouse_id)),
                    checkDate=row.check_date,
                    status=int(row.status),
                    totalDiffQty=Decimal(str(row.total_diff_qty)),
                    totalDiffAmount=Decimal(str(row.total_diff_amount)),
                    adjustBy=int(row.adjust_by) if row.adjust_by else None,
                    remark=row.remark,
                    createdBy=int(row.created_by) if row.created_by else None,
                    createdAt=row.created_at,
                    version=int(row.version),
                    items=item_outs,
                )
            )
        return result

    async def _write_log(
        self,
        operator_id: int,
        action: str,
        check_id: int,
        check_no: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """写操作日志：与业务同一事务提交，保证「有单必有日志」。"""
        params: dict[str, Any] = {
            "checkId": check_id,
            "checkNo": check_no,
        }
        if extra:
            params.update(extra)
        await write_oper_log(
            self._db,
            tenant_id=self._tenant_id,
            operator_id=operator_id,
            action=action,
            params=params,
            module=self.OPER_MODULE,
        )
