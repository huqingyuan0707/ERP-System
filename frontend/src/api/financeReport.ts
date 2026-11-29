/** 财务报表接口（R-05）：查询与异步导出。 */

import { request } from '@/utils/request'
import type { FinanceReportOut, FinanceReportQuery } from '@/types/financeReport'

interface ExportTaskAccepted {
  taskId: string
  taskType: string
  status: number
}

const toParams = (params: FinanceReportQuery): Record<string, unknown> => {
  const result: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== '') result[key] = value
  }
  return result
}

export const getFinanceReport = (
  params: FinanceReportQuery,
): Promise<FinanceReportOut> =>
  request({ url: '/reports/finance', method: 'get', params: toParams(params) })

export const exportFinanceReport = (
  params: FinanceReportQuery,
): Promise<ExportTaskAccepted> =>
  request({ url: '/reports/finance/export', method: 'post', params: toParams(params) })
