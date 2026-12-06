/** 库存盘点接口（I-04）：/inventory/checks 的列表、详情、预填、草稿 CRUD 与确认。 */

import { request } from '@/utils/request'
import type { PageResult } from '@/types/common'
import type {
  Check,
  CheckConfirmPayload,
  CheckCreatePayload,
  CheckQuery,
  CheckSource,
  CheckUpdatePayload,
} from '@/types/inventoryCheck'

/** 过滤空值，避免 axios 把 null 序列化成空字符串导致后端 date/int 参数 422。 */
const toParams = (params: CheckQuery): Record<string, unknown> => {
  const result: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== '') result[key] = value
  }
  return result
}

/** 分页查询库存盘点单（后端自动叠加角色数据范围）。 */
export const getCheckList = (params: CheckQuery): Promise<PageResult<Check>> =>
  request({ url: '/inventory/checks', method: 'get', params: toParams(params) })

/**
 * 按仓库带出当前库存快照（盘点预填）。
 * 注意：后端该接口的查询参数名是 snake_case 的 warehouse_id（历史遗留口径），
 * 与其它接口的 camelCase 不同，这里必须按 warehouse_id 传，否则后端会报 422。
 */
export const getCheckSource = (warehouseId: number): Promise<CheckSource> =>
  request({ url: '/inventory/checks/source', method: 'get', params: { warehouse_id: warehouseId } })

/** 库存盘点单详情（含明细，供详情与打印取单据快照）。 */
export const getCheckDetail = (id: number): Promise<Check> =>
  request({ url: `/inventory/checks/${id}`, method: 'get' })

/** 新增库存盘点单（保存即草稿），账面数量由后端按当前库存快照。 */
export const createCheck = (
  payload: CheckCreatePayload,
  idempotencyKey?: string,
): Promise<Check> =>
  request({
    url: '/inventory/checks',
    method: 'post',
    data: payload,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

/** 修改草稿（非草稿或版本冲突返回 409）。 */
export const updateCheck = (
  id: number,
  payload: CheckUpdatePayload,
  idempotencyKey?: string,
): Promise<Check> =>
  request({
    url: `/inventory/checks/${id}`,
    method: 'put',
    data: payload,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

/** 删除草稿（后端软删除，已产生的库存流水保留）。 */
export const deleteCheck = (id: number, idempotencyKey?: string): Promise<null> =>
  request({
    url: `/inventory/checks/${id}`,
    method: 'delete',
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

/** 确认盘点：同一事务按实盘调整库存并写流水（重复确认 409）。 */
export const confirmCheck = (
  id: number,
  payload: CheckConfirmPayload,
  idempotencyKey?: string,
): Promise<Check> =>
  request({
    url: `/inventory/checks/${id}/confirm`,
    method: 'post',
    data: payload,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })
