/** 实时数据流事件类型：与后端 app/core/simulator.py 的事件信封约定一一对应。 */

/** 后端广播的全部事件类型（connected/heartbeat/sim.tick 为控制帧，其余为业务帧）。 */
export type LiveEventType =
  | 'connected'
  | 'heartbeat'
  | 'sim.tick'
  | 'document.created'
  | 'document.audited'
  | 'document.confirmed'
  | 'stock.changed'
  | 'finance.updated'
  | 'sim.skipped'

/** 业务事件 data：text 为页面直接展示的文案，其余字段按事件类型可选携带。 */
export interface LiveEventData {
  /** 页面展示文案（业务帧必带）。 */
  text?: string
  /** 单据类型，如「采购订单」「采购入库单」。 */
  docType?: string
  /** 单据编号，用于跳转或去重。 */
  docNo?: string
  /** 单据金额（字符串，后端 Decimal 序列化口径）。 */
  amount?: string
  /** 往来单位/仓库等辅助信息。 */
  party?: string
  /** 库存变动类型：purchase_in / sale_out / transfer。 */
  flowType?: string
  /** 变动方向：1 入库 / -1 出库 / 0 调拨（两仓互抵）。 */
  direction?: number
  /** 发生变动的仓库（调拨时为「A → B」）。 */
  warehouse?: string
  /** 变动数量（字符串）。 */
  deltaQty?: string
  /** 应付增加额（入库事件携带）。 */
  payableDelta?: string
  /** 应收增加额（出库事件携带）。 */
  receivableDelta?: string
  /** 被跳过的模拟操作名（sim.skipped 携带）。 */
  op?: string
}

/** 统一事件信封：所有帧均为 {type, at, data} 结构。 */
export interface LiveEvent {
  /** 事件类型。 */
  type: LiveEventType
  /** 事件产生时间（ISO 8601）。 */
  at: string
  /** 事件数据。 */
  data: LiveEventData
}

/** connected 首帧 data：模拟器运行状态 + 近期事件回放。 */
export interface LiveConnectedData {
  /** 模拟器常驻循环是否在跑。 */
  simRunning: boolean
  /** 每轮间隔（秒）。 */
  intervalSeconds: number
  /** 累计执行轮次。 */
  ticks: number
  /** 最近一轮完成时间（ISO 8601），null 表示尚未跑过。 */
  lastTickAt: string | null
  /** 服务端环形缓冲回放的近期业务事件（旧 → 新）。 */
  recentEvents: LiveEvent[]
}

/** 连接状态：驱动页面状态灯与提示文案。 */
export type LiveStatus = 'connecting' | 'open' | 'closed' | 'unauthorized' | 'forbidden'
