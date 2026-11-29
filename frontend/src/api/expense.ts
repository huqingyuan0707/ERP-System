/** 费用管理接口（F-05）：列表、汇总、详情、CRUD 与导出。 */

import { request } from '@/utils/request'
import type { PageResult } from '@/types/common'
import type {
  Expense,
  ExpenseCreatePayload,
  ExpenseQuery,
  ExpenseSummary,
  ExpenseUpdatePayload,
} from '@/types/expense'

const toParams = (params: ExpenseQuery): Record<string, unknown> => {
  const result: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== '') result[key] = value
  }
  return result
}

export const getExpenseList = (params: ExpenseQuery): Promise<PageResult<Expense>> =>
  request({ url: '/finance/expenses', method: 'get', params: toParams(params) })

export const getExpenseSummary = (params: ExpenseQuery): Promise<ExpenseSummary> =>
  request({ url: '/finance/expenses/summary', method: 'get', params: toParams(params) })

export const getExpenseDetail = (id: number): Promise<Expense> =>
  request({ url: `/finance/expenses/${id}`, method: 'get' })

export const createExpense = (
  payload: ExpenseCreatePayload,
  idempotencyKey?: string,
): Promise<Expense> =>
  request({
    url: '/finance/expenses',
    method: 'post',
    data: payload,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

export const updateExpense = (
  id: number,
  payload: ExpenseUpdatePayload,
  idempotencyKey?: string,
): Promise<Expense> =>
  request({
    url: `/finance/expenses/${id}`,
    method: 'put',
    data: payload,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

export const deleteExpense = (id: number, idempotencyKey?: string): Promise<null> =>
  request({
    url: `/finance/expenses/${id}`,
    method: 'delete',
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

export const exportExpenses = (params: ExpenseQuery): Promise<{
  taskId: string
  taskType: string
  status: number
}> => request({ url: '/finance/expenses/export', method: 'post', params: toParams(params) })
