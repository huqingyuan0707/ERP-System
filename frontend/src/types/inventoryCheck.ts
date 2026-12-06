/** 库存盘点类型（I-04，字段 camelCase，与后端 CheckOut/Create/Update/Query 对齐）。 */

import type { PageQuery } from './common' // 复用分页查询基类（page / pageSize / keyword）。
import type { DecimalValue } from './goods' // 数量与金额统一用字符串或数字承载，兼容后端 Decimal 序列化。

/** 库存盘点状态：0 草稿 / 1 已确认。 */
export const CHECK_STATUS = {
  DRAFT: 0, // 草稿：可编辑、可确认、可删除。
  CONFIRMED: 1, // 已确认：已按实盘调整库存，只读。
} as const

/** 状态中文标签：列表、详情与打印统一展示口径。 */
export const CHECK_STATUS_LABEL: Record<number, string> = {
  [CHECK_STATUS.DRAFT]: '草稿',
  [CHECK_STATUS.CONFIRMED]: '已确认',
}

/** 状态标签颜色：草稿灰、已确认绿。 */
export const CHECK_STATUS_TAG: Record<number, 'info' | 'success'> = {
  [CHECK_STATUS.DRAFT]: 'info',
  [CHECK_STATUS.CONFIRMED]: 'success',
}

/** 可编辑 / 可删除 / 可确认的状态：只有草稿可以。 */
export const isCheckDraft = (status: number): boolean => status === CHECK_STATUS.DRAFT

/** 盘点明细行（对应后端 CheckItemOut）：账面数量为草稿快照，差异在确认时重算。 */
export interface CheckItem {
  id: number // 明细行主键。
  checkId: number // 所属盘点单 ID。
  goodsId: number // 商品 ID。
  goodsCode: string | null // 商品编码（由后端按商品档案回填）。
  goodsName: string | null // 商品名称。
  goodsSpec: string | null // 商品规格。
  bookQty: DecimalValue // 账面数量（建单时的库存快照）。
  realQty: DecimalValue // 实盘数量，必须大于等于 0。
  diffQty: DecimalValue // 差异数量 = 实盘 - 账面，确认时按当前账面重算。
  cost: DecimalValue // 单位成本（当前平均成本，用于差异金额参考）。
}

/** 库存盘点单（对应后端 CheckOut）。 */
export interface Check {
  id: number // 盘点单主键。
  checkNo: string // 盘点单号，由后端统一生成。
  warehouseId: number // 盘点仓库 ID。
  warehouseName: string | null // 盘点仓库名称。
  checkDate: string // 盘点日期（YYYY-MM-DD）。
  status: number // 状态：0 草稿 / 1 已确认。
  totalDiffQty: DecimalValue // 差异数量合计（正数盘盈、负数盘亏）。
  totalDiffAmount: DecimalValue // 差异金额合计。
  adjustBy: number | null // 盘点调整人 ID（确认时写入）。
  remark: string | null // 备注。
  createdBy: number | null // 创建人 ID。
  createdAt: string // 单据创建时间。
  version: number // 乐观锁版本号，修改时回传用于并发冲突检测。
  items: CheckItem[] // 盘点明细行。
}

/** 盘点明细行入参（对应后端 CheckItemIn）：只提交商品与实盘数量。 */
export interface CheckItemPayload {
  goodsId: number // 商品 ID。
  realQty: string // 实盘数量，后端要求大于等于 0。
}

/** 新增盘点单入参（对应后端 CheckCreate）。 */
export interface CheckCreatePayload {
  warehouseId: number // 盘点仓库 ID。
  checkDate: string // 盘点日期（YYYY-MM-DD）。
  items: CheckItemPayload[] // 明细行，至少 1 行。
  remark?: string | null // 备注，可空。
}

/** 修改盘点单草稿入参（对应后端 CheckUpdate），version 必填用于乐观锁冲突检测。 */
export interface CheckUpdatePayload {
  warehouseId?: number // 盘点仓库 ID。
  checkDate?: string // 盘点日期（YYYY-MM-DD）。
  items?: CheckItemPayload[] // 明细行，整单替换。
  remark?: string | null // 备注。
  version: number // 乐观锁版本号，后端必填。
}

/** 确认盘点入参（对应后端 CheckConfirm）。 */
export interface CheckConfirmPayload {
  version: number // 乐观锁版本号。
}

/** 列表查询参数（对应后端 CheckQuery）。 */
export interface CheckQuery extends PageQuery {
  warehouseId?: number | null // 仓库 ID。
  goodsId?: number | null // 商品 ID。
  status?: number | null // 状态：0 草稿 / 1 已确认。
  startDate?: string | null // 盘点日期起（含）。
  endDate?: string | null // 盘点日期止（含）。
}

/** 盘点预填明细项（对应后端 CheckSourceItem）：按仓库带出的当前库存快照，只读。 */
export interface CheckSourceItem {
  goodsId: number // 商品 ID。
  goodsCode: string | null // 商品编码。
  goodsName: string | null // 商品名称。
  goodsSpec: string | null // 商品规格。
  unitName: string | null // 计量单位。
  bookQty: DecimalValue // 当前账面数量，作为草稿初始实盘数量。
  lockedQty: DecimalValue // 锁定数量（已被其它单据占用），仅作提示。
  availableQty: DecimalValue // 可用数量。
  avgCost: DecimalValue // 当前平均成本，用于差异金额参考。
}

/** 盘点预填清单（对应后端 CheckSourceOut）。 */
export interface CheckSource {
  warehouseId: number // 仓库 ID。
  warehouseName: string | null // 仓库名称。
  items: CheckSourceItem[] // 该仓库当前有库存的商品清单。
}
