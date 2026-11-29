/** 财务报表类型（R-05，与后端 camelCase 契约对齐）。 */

export type FinanceReportType =
  | 'receivable'
  | 'payable'
  | 'receipt'
  | 'payment'
  | 'profit'

export interface FinanceReportQuery {
  page: number
  pageSize: number
  reportType: FinanceReportType
  startDate: string | null
  endDate: string | null
  customerId: number | null
  supplierId: number | null
  deptId: number | null
  keyword: string | null
}

export interface FinanceReportTotals {
  totalAmount: number | string
  rowCount: number
  revenue?: number | string
  cost?: number | string
  expense?: number | string
  profit?: number | string
}

export interface FinanceReportRow {
  billDate?: string
  sourceNo?: string
  customerName?: string
  supplierName?: string
  amount?: number | string
  receivedAmount?: number | string
  unreceivedAmount?: number | string
  paidAmount?: number | string
  unpaidAmount?: number | string
  status?: number
  receiptNo?: string
  receiptDate?: string
  paymentNo?: string
  paymentDate?: string
  allocatedAmount?: number | string
  unallocatedAmount?: number | string
  method?: string
  account?: string
  period?: string
  revenue?: number | string
  cost?: number | string
  expense?: number | string
  profit?: number | string
  note?: string
}

export interface FinanceReportOut {
  reportType: FinanceReportType
  total: number
  page: number
  pageSize: number
  items: FinanceReportRow[]
  totals: FinanceReportTotals
}
