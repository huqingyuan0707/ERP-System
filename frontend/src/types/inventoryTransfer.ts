/** 库存调拨类型（I-03，字段 camelCase，与后端 TransferOut/Create/Update/Query 对齐）。 */

import type { PageQuery } from './common' // 复用分页查询基类（page / pageSize / keyword）。
import type { DecimalValue } from './goods' // 金额与数量统一用字符串或数字承载，兼容后端 Decimal 序列化。

/** 库存调拨状态：0 草稿 / 1 已确认。 */
export const TRANSFER_STATUS = {
  DRAFT: 0, // 草稿：可编辑、可确认、可删除。
  CONFIRMED: 1, // 已确认：已做库存调拨，只读。
} as const

/** 状态中文标签：列表、详情与打印统一展示口径。 */
export const TRANSFER_STATUS_LABEL: Record<number, string> = {
  [TRANSFER_STATUS.DRAFT]: '草稿',
  [TRANSFER_STATUS.CONFIRMED]: '已确认',
}

/** 状态标签颜色：草稿灰、已确认绿。 */
export const TRANSFER_STATUS_TAG: Record<number, 'info' | 'success'> = {
  [TRANSFER_STATUS.DRAFT]: 'info',
  [TRANSFER_STATUS.CONFIRMED]: 'success',
}

/** 可编辑 / 可删除 / 可确认的状态：只有草稿可以。 */
export const isTransferDraft = (status: number): boolean => status === TRANSFER_STATUS.DRAFT

/** 调拨明细行（对应后端 TransferItemOut）：成本为调出仓结转成本，确认后才最终确定。 */
export interface TransferItem {
  id: number // 明细行主键。
  transferId: number // 所属调拨单 ID。
  goodsId: number // 商品 ID。
  goodsCode: string | null // 商品编码（由后端按商品档案回填）。
  goodsName: string | null // 商品名称。
  goodsSpec: string | null // 商品规格。
  qty: DecimalValue // 调拨数量，必须大于 0。
  cost: DecimalValue // 单位成本（草稿为 0，确认时按调出仓平均成本结转）。
}

/** 库存调拨单（对应后端 TransferOut）。 */
export interface Transfer {
  id: number // 调拨单主键。
  transferNo: string // 调拨单号，由后端统一生成。
  fromWarehouseId: number // 调出仓库 ID（库存减少方）。
  fromWarehouseName: string | null // 调出仓库名称。
  toWarehouseId: number // 调入仓库 ID（库存增加方）。
  toWarehouseName: string | null // 调入仓库名称。
  transferDate: string // 调拨日期（YYYY-MM-DD）。
  status: number // 状态：0 草稿 / 1 已确认。
  totalQty: DecimalValue // 调拨总数量（后端按明细汇总）。
  remark: string | null // 备注。
  createdBy: number | null // 创建人 ID。
  createdAt: string // 单据创建时间。
  version: number // 乐观锁版本号，修改时回传用于并发冲突检测。
  items: TransferItem[] // 调拨明细行。
}

/** 调拨明细行入参（对应后端 TransferItemIn）：只提交商品与数量。 */
export interface TransferItemPayload {
  goodsId: number // 商品 ID。
  qty: string // 调拨数量，后端要求大于 0。
}

/** 新增调拨单入参（对应后端 TransferCreate）。 */
export interface TransferCreatePayload {
  fromWarehouseId: number // 调出仓库 ID。
  toWarehouseId: number // 调入仓库 ID，与调出仓不能相同。
  transferDate: string // 调拨日期（YYYY-MM-DD）。
  remark?: string | null // 备注，可空。
  items: TransferItemPayload[] // 明细行，至少 1 行。
}

/** 修改调拨单草稿入参（对应后端 TransferUpdate），version 用于乐观锁冲突检测。 */
export interface TransferUpdatePayload {
  fromWarehouseId?: number // 调出仓库 ID。
  toWarehouseId?: number // 调入仓库 ID。
  transferDate?: string // 调拨日期（YYYY-MM-DD）。
  remark?: string | null // 备注。
  items?: TransferItemPayload[] // 明细行，整单替换。
  version: number // 乐观锁版本号，后端必填（gt=0）。
}

/** 确认调拨入参（对应后端 TransferConfirm）。 */
export interface TransferConfirmPayload {
  version: number // 乐观锁版本号。
}

/** 列表查询参数（对应后端 TransferQuery）。 */
export interface TransferQuery extends PageQuery {
  warehouseId?: number | null // 仓库 ID（调出或调入都算命中）。
  goodsId?: number | null // 商品 ID。
  status?: number | null // 状态：0 草稿 / 1 已确认。
  startDate?: string | null // 调拨日期起（含）。
  endDate?: string | null // 调拨日期止（含）。
}
