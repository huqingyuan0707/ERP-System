/** 库存报表接口（R-04）：查询与异步导出。 */

import { request } from '@/utils/request'
import type {
  InventoryReportOut,
  InventoryReportQuery,
} from '@/types/inventoryReport'

interface ExportTaskAccepted {
  taskId: string
  taskType: string
  status: number
}

const toParams = (params: InventoryReportQuery): Record<string, unknown> => {
  const result: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== '') result[key] = value
  }
  return result
}

export const getInventoryReport = (
  params: InventoryReportQuery,
): Promise<InventoryReportOut> =>
  request({ url: '/reports/inventory', method: 'get', params: toParams(params) })

export const exportInventoryReport = (
  params: InventoryReportQuery,
): Promise<ExportTaskAccepted> =>
  request({ url: '/reports/inventory/export', method: 'post', params: toParams(params) })
