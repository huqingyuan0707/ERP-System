/** 库存调拨接口（I-03）：/inventory/transfers 的列表、详情、草稿 CRUD 与确认。 */

import { request } from '@/utils/request'
import type { PageResult } from '@/types/common'
import type {
  Transfer,
  TransferConfirmPayload,
  TransferCreatePayload,
  TransferQuery,
  TransferUpdatePayload,
} from '@/types/inventoryTransfer'

/** 过滤空值，避免 axios 把 null 序列化成空字符串导致后端 date/int 参数 422。 */
const toParams = (params: TransferQuery): Record<string, unknown> => {
  const result: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== '') result[key] = value
  }
  return result
}

/** 分页查询库存调拨单（后端自动叠加角色数据范围）。 */
export const getTransferList = (params: TransferQuery): Promise<PageResult<Transfer>> =>
  request({ url: '/inventory/transfers', method: 'get', params: toParams(params) })

/** 库存调拨单详情（含明细，供详情与打印取单据快照）。 */
export const getTransferDetail = (id: number): Promise<Transfer> =>
  request({ url: `/inventory/transfers/${id}`, method: 'get' })

/** 新增库存调拨单（保存即草稿），调出仓与调入仓不能相同。 */
export const createTransfer = (
  payload: TransferCreatePayload,
  idempotencyKey?: string,
): Promise<Transfer> =>
  request({
    url: '/inventory/transfers',
    method: 'post',
    data: payload,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

/** 修改草稿（非草稿或版本冲突返回 409）。 */
export const updateTransfer = (
  id: number,
  payload: TransferUpdatePayload,
  idempotencyKey?: string,
): Promise<Transfer> =>
  request({
    url: `/inventory/transfers/${id}`,
    method: 'put',
    data: payload,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

/** 删除草稿（后端软删除，已产生的库存流水保留）。 */
export const deleteTransfer = (id: number, idempotencyKey?: string): Promise<null> =>
  request({
    url: `/inventory/transfers/${id}`,
    method: 'delete',
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })

/** 确认调拨：同一事务扣减调出仓、增加调入仓并写两条流水（重复确认 409）。 */
export const confirmTransfer = (
  id: number,
  payload: TransferConfirmPayload,
  idempotencyKey?: string,
): Promise<Transfer> =>
  request({
    url: `/inventory/transfers/${id}/confirm`,
    method: 'post',
    data: payload,
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
  })
