/** 库存报表类型（R-04，与后端 camelCase 契约对齐）。 */

export type InventoryReportType = 'balance' | 'flow' | 'alert' | 'aged'

export interface InventoryReportQuery {
  page: number
  pageSize: number
  reportType: InventoryReportType
  warehouseId: number | null
  categoryId: number | null
  goodsId: number | null
  startDate: string | null
  endDate: string | null
  keyword: string | null
}

export interface InventoryReportTotals {
  totalQty: number | string
  totalAmount: number | string
  rowCount: number
}

/** 后端 items 随视图变化；这里用宽松结构承载四视图字段。 */
export interface InventoryReportRow {
  warehouseCode?: string | null
  warehouseName?: string | null
  goodsCode?: string | null
  goodsName?: string | null
  goodsSpec?: string | null
  unitName?: string | null
  qty?: number | string
  lockedQty?: number | string
  availableQty?: number | string
  avgCost?: number | string
  amount?: number | string
  bizTime?: string
  flowType?: string
  direction?: number
  beforeQty?: number | string
  afterQty?: number | string
  unitCost?: number | string
  sourceNo?: string | null
  alertType?: string
  currentQty?: number | string
  threshold?: number | string
  handled?: boolean
  triggerTime?: string
  lastOutDate?: string
  agedDays?: number
}

export interface InventoryReportOut {
  reportType: InventoryReportType
  total: number
  page: number
  pageSize: number
  items: InventoryReportRow[]
  totals: InventoryReportTotals
}
