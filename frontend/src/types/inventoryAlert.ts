/** 库存预警类型（I-05，字段 camelCase，与后端 AlertOut/AlertQuery/AlertHandleIn 对齐）。 */

import type { PageQuery } from './common' // 复用分页查询基类（page / pageSize / keyword）。
import type { DecimalValue } from './goods' // 数量统一用字符串或数字承载，兼容后端 Decimal 序列化。

/** 预警类型枚举：与后端 AlertQuery 的 ge=1 le=3 及《数据库表设计.md》8.7 一致。 */
export const ALERT_TYPE = {
  LOW: 1, // 低于下限：当前数量跌破商品库存下限。
  HIGH: 2, // 高于上限：当前数量超过商品库存上限。
  STALE: 3, // 呆滞：长期无出入库，由呆滞扫描生成。
} as const

/** 预警类型中文标签：列表与筛选下拉统一展示口径。 */
export const ALERT_TYPE_LABEL: Record<number, string> = {
  [ALERT_TYPE.LOW]: '低于下限',
  [ALERT_TYPE.HIGH]: '高于上限',
  [ALERT_TYPE.STALE]: '呆滞',
}

/** 预警类型标签颜色：低于下限橙、高于上限红、呆滞灰。 */
export const ALERT_TYPE_TAG: Record<number, 'warning' | 'danger' | 'info'> = {
  [ALERT_TYPE.LOW]: 'warning',
  [ALERT_TYPE.HIGH]: 'danger',
  [ALERT_TYPE.STALE]: 'info',
}

/** 库存预警行（对应后端 AlertOut）：一条预警对应一个仓库下的一个商品。 */
export interface AlertItem {
  id: number // 预警主键。
  warehouseId: number // 触发仓库 ID。
  warehouseName: string | null // 触发仓库名称。
  goodsId: number // 商品 ID。
  goodsCode: string | null // 商品编码。
  goodsName: string | null // 商品名称。
  goodsSpec: string | null // 商品规格。
  categoryId: number | null // 商品分类 ID。
  categoryName: string | null // 商品分类名称。
  alertType: number // 预警类型：1 低于下限 / 2 高于上限 / 3 呆滞。
  alertTypeName: string // 预警类型名称（后端回填，前端直接展示）。
  currentQty: DecimalValue // 触发时的当前库存数量。
  threshold: DecimalValue // 触发阈值（下限/上限/呆滞天数口径由类型决定）。
  handled: boolean // 处理状态：true 已处理 / false 未处理。
  handledBy: number | null // 处理人 ID（处理时写入）。
  handledAt: string | null // 处理时间（处理时写入）。
  triggerTime: string // 预警触发时间。
  remark: string | null // 处理说明。
  createdAt: string // 预警记录创建时间。
}

/** 列表查询参数（对应后端 AlertQuery）。 */
export interface AlertQuery extends PageQuery {
  warehouseId?: number | null // 仓库 ID。
  categoryId?: number | null // 商品分类 ID。
  goodsId?: number | null // 商品 ID。
  alertType?: number | null // 预警类型：1 低于下限 / 2 高于上限 / 3 呆滞。
  handled?: boolean | null // 处理状态：true 已处理 / false 未处理。
  startDate?: string | null // 触发日期起（含）。
  endDate?: string | null // 触发日期止（含）。
}

/** 处理预警入参（对应后端 AlertHandleIn）：处理说明可选。 */
export interface AlertHandlePayload {
  remark?: string | null // 处理说明，最长 255 字。
}

/** 呆滞扫描结果（对应后端 StaleScanResult）：扫描后弹窗展示四项统计。 */
export interface StaleScanResult {
  days: number // 本次使用的呆滞天数阈值。
  scanned: number // 扫描的库存行数。
  created: number // 新建预警数。
  updated: number // 更新预警数。
  closed: number // 条件消失自动关闭的预警数。
}
