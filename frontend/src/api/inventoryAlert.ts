/** 库存预警接口（I-05）：/inventory/alerts 的列表、处理与呆滞扫描。 */

import { request } from '@/utils/request'
import type { PageResult } from '@/types/common'
import type {
  AlertHandlePayload,
  AlertItem,
  AlertQuery,
  StaleScanResult,
} from '@/types/inventoryAlert'

/** 过滤空值，避免 axios 把 null 序列化成空字符串导致后端 date/int 参数 422。 */
const toParams = (params: AlertQuery): Record<string, unknown> => {
  const result: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== '') result[key] = value
  }
  return result
}

/** 分页查询库存预警（后端自动叠加角色数据范围，未处理优先排序）。 */
export const getAlertList = (params: AlertQuery): Promise<PageResult<AlertItem>> =>
  request({ url: '/inventory/alerts', method: 'get', params: toParams(params) })

/** 处理预警：写入处理人、处理时间与处理说明，已处理的预警不可重复处理（后端 409）。 */
export const handleAlert = (
  id: number,
  payload: AlertHandlePayload,
  idempotencyKey?: string,
): Promise<AlertItem> =>
  request({
    url: `/inventory/alerts/${id}/handle`,
    method: 'put',
    data: payload,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

/** 扫描呆滞库存：按呆滞天数阈值生成新预警、更新已有预警并自动关闭条件消失的预警。 */
export const scanStaleAlerts = (idempotencyKey?: string): Promise<StaleScanResult> =>
  request({
    url: '/inventory/alerts/stale-scan',
    method: 'post',
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })
