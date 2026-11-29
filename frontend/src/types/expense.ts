/** 费用管理类型（F-05，与后端 camelCase 契约对齐）。 */

import type { DecimalValue } from './goods'

export interface Expense {
  id: number
  expenseNo: string
  type: string
  amount: DecimalValue
  expenseDate: string
  deptId: number
  deptName: string | null
  applicantId: number
  applicantName: string | null
  status: number
  remark: string | null
  version: number
  createdAt: string | null
}

export interface ExpenseQuery {
  page: number
  pageSize: number
  type: string | null
  deptId: number | null
  applicantId: number | null
  expenseDateStart: string | null
  expenseDateEnd: string | null
  keyword: string | null
}

export interface ExpenseSummary {
  totalAmount: DecimalValue
  count: number
}

export interface ExpenseCreatePayload {
  type: string
  amount: string
  expenseDate: string
  deptId: number
  applicantId: number
  remark: string | null
}

export interface ExpenseUpdatePayload extends ExpenseCreatePayload {
  version: number
}
