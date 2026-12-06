<script setup lang="ts">
/**
 * I-03 库存调拨页。
 * 结构：查询条件 + 调拨单列表 + 新增/编辑草稿抽屉 + 详情/打印抽屉。
 * 与后端保持一致：
 *   - 新建即草稿；确认后同一事务「扣调出仓库存 + 加调入仓库存 + 写 2 条流水」，不可再改；
 *   - 调出仓与调入仓不能相同（后端校验返回 422）；
 *   - 调出仓可用量不足由后端拦截返回 409，前端直接展示后端提示；
 *   - 修改与确认都要回传 version 做乐观锁校验。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'

import { getGoodsList } from '@/api/goods'
import {
  confirmTransfer,
  createTransfer,
  deleteTransfer,
  getTransferDetail,
  getTransferList,
  updateTransfer,
} from '@/api/inventoryTransfer'
import { getWarehouseList } from '@/api/warehouse'
import BaseCard from '@/components/BaseCard.vue'
import type { Goods } from '@/types/goods'
import {
  TRANSFER_STATUS,
  TRANSFER_STATUS_LABEL,
  TRANSFER_STATUS_TAG,
  isTransferDraft,
  type Transfer,
  type TransferItemPayload,
  type TransferQuery,
} from '@/types/inventoryTransfer'
import type { Warehouse } from '@/types/warehouse'

// ---------- 通用格式化（数量最多 4 位小数，与后端 NUMERIC(18,4) 对齐） ----------

const toNum = (value: string | number | null | undefined): number => {
  const num = Number(value ?? 0)
  return Number.isFinite(num) ? num : 0
}
const formatQty = (value: string | number | null | undefined): string => {
  const num = toNum(value)
  return Number.isFinite(num) ? String(Number(num.toFixed(4))) : '0'
}

// ---------- 列表与筛选 ----------

const loading = ref(false)
const rows = ref<Transfer[]>([])
const total = ref(0)
const query = reactive<TransferQuery>({
  page: 1,
  pageSize: 20,
  keyword: '',
  warehouseId: null,
  goodsId: null,
  status: null,
  startDate: null,
  endDate: null,
})
const dateRange = ref<[string, string] | null>(null)

const warehouseOptions = ref<Warehouse[]>([])
const goodsOptions = ref<Goods[]>([])

const fetchWarehouseOptions = async (): Promise<void> => {
  const result = await getWarehouseList({ page: 1, pageSize: 100, status: 1 })
  warehouseOptions.value = result.items
}

const fetchGoodsOptions = async (): Promise<void> => {
  // pageSize 上限为后端 MAX_PAGE_SIZE=100，传 200 会 422 导致下拉空载
  const result = await getGoodsList({ page: 1, pageSize: 100, status: 1 })
  goodsOptions.value = result.items
}

const fetchList = async (): Promise<void> => {
  loading.value = true
  try {
    query.startDate = dateRange.value?.[0] ?? null
    query.endDate = dateRange.value?.[1] ?? null
    const result = await getTransferList(query)
    rows.value = result.items
    total.value = result.total
  } catch {
    // 统一拦截，错误提示由 request 封装处理
  } finally {
    loading.value = false
  }
}

const handleSearch = (): void => {
  query.page = 1
  void fetchList()
}

const handleReset = (): void => {
  query.keyword = ''
  query.warehouseId = null
  query.goodsId = null
  query.status = null
  dateRange.value = null
  handleSearch()
}

const handlePageChange = (page: number): void => {
  query.page = page
  void fetchList()
}

const handleSizeChange = (size: number): void => {
  query.pageSize = size
  query.page = 1
  void fetchList()
}

const statusLabel = (status: number): string => TRANSFER_STATUS_LABEL[status] ?? '未知'
const statusTag = (status: number): 'info' | 'success' => TRANSFER_STATUS_TAG[status] ?? 'info'

// ---------- 新增 / 编辑草稿 ----------

/** 抽屉内的明细行：只保留提交所需的 goodsId 与 qty，其余字段仅用于表格展示。 */
interface TransferItemForm {
  /** 表格渲染用的稳定 key，不提交给后端 */
  key: number
  goodsId: number | null
  goodsCode: string | null
  goodsName: string | null
  goodsSpec: string | null
  qty: string
}

interface TransferForm {
  id: number | null
  fromWarehouseId: number | null
  toWarehouseId: number | null
  transferDate: string
  remark: string
  version: number | null
}

const drawerVisible = ref(false)
const drawerMode = ref<'create' | 'edit'>('create')
const submitting = ref(false)
const formRef = ref<FormInstance>()
const form = reactive<TransferForm>({
  id: null,
  fromWarehouseId: null,
  toWarehouseId: null,
  transferDate: '',
  remark: '',
  version: null,
})
const itemForms = ref<TransferItemForm[]>([])
/** 明细行 key 自增计数器，保证表格渲染 key 唯一 */
let itemKeySeed = 0

const formRules: FormRules = {
  fromWarehouseId: [{ required: true, message: '请选择调出仓库', trigger: 'change' }],
  toWarehouseId: [{ required: true, message: '请选择调入仓库', trigger: 'change' }],
  transferDate: [{ required: true, message: '请选择调拨日期', trigger: 'change' }],
}

/** 明细总数量：与后端 total_qty 的汇总口径一致，仅用于页面展示。 */
const totalQty = computed<number>(() =>
  itemForms.value.reduce((sum, item) => sum + toNum(item.qty), 0),
)

const createEmptyItem = (): TransferItemForm => {
  itemKeySeed += 1
  return {
    key: itemKeySeed,
    goodsId: null,
    goodsCode: null,
    goodsName: null,
    goodsSpec: null,
    qty: '',
  }
}

const addItem = (): void => {
  itemForms.value.push(createEmptyItem())
}

const removeItem = (index: number): void => {
  itemForms.value.splice(index, 1)
}

/** 选择商品后回填编码、名称与规格，提交时只用 goodsId。 */
const handleGoodsChange = (item: TransferItemForm, goodsId: number): void => {
  const goods = goodsOptions.value.find((option) => option.id === goodsId)
  item.goodsId = goodsId
  item.goodsCode = goods?.code ?? null
  item.goodsName = goods?.name ?? null
  item.goodsSpec = goods?.spec ?? null
}

const resetForm = (): void => {
  form.id = null
  form.fromWarehouseId = null
  form.toWarehouseId = null
  form.transferDate = ''
  form.remark = ''
  form.version = null
  itemForms.value = []
  formRef.value?.clearValidate()
}

const openCreate = (): void => {
  drawerMode.value = 'create'
  resetForm()
  form.transferDate = new Date().toISOString().slice(0, 10)
  addItem()
  drawerVisible.value = true
}

const openEdit = async (row: Transfer): Promise<void> => {
  drawerMode.value = 'edit'
  resetForm()
  try {
    const detail = await getTransferDetail(row.id)
    form.id = detail.id
    form.fromWarehouseId = detail.fromWarehouseId
    form.toWarehouseId = detail.toWarehouseId
    form.transferDate = detail.transferDate
    form.remark = detail.remark ?? ''
    form.version = detail.version
    itemForms.value = detail.items.map((item) => {
      itemKeySeed += 1
      return {
        key: itemKeySeed,
        goodsId: item.goodsId,
        goodsCode: item.goodsCode,
        goodsName: item.goodsName,
        goodsSpec: item.goodsSpec,
        qty: formatQty(item.qty),
      }
    })
    if (itemForms.value.length === 0) addItem()
    drawerVisible.value = true
  } catch {
    // 统一拦截
  }
}

/** 组装提交给后端的明细入参：过滤掉未选商品或数量非法的行。 */
const buildItemPayloads = (): TransferItemPayload[] =>
  itemForms.value
    .filter((item) => item.goodsId !== null && toNum(item.qty) > 0)
    .map((item) => ({ goodsId: item.goodsId as number, qty: formatQty(item.qty) }))

const handleSubmit = async (): Promise<void> => {
  if (!formRef.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return
  const payloads = buildItemPayloads()
  if (payloads.length === 0) {
    ElMessage.warning('请至少填写一行商品与调拨数量')
    return
  }
  submitting.value = true
  try {
    if (drawerMode.value === 'create') {
      await createTransfer({
        fromWarehouseId: form.fromWarehouseId as number,
        toWarehouseId: form.toWarehouseId as number,
        transferDate: form.transferDate,
        remark: form.remark || null,
        items: payloads,
      })
      ElMessage.success('调拨单已保存为草稿')
    } else {
      await updateTransfer(form.id as number, {
        fromWarehouseId: form.fromWarehouseId as number,
        toWarehouseId: form.toWarehouseId as number,
        transferDate: form.transferDate,
        remark: form.remark || null,
        items: payloads,
        version: form.version as number,
      })
      ElMessage.success('调拨单草稿已更新')
    }
    drawerVisible.value = false
    await fetchList()
  } catch {
    // 统一拦截
  } finally {
    submitting.value = false
  }
}

// ---------- 确认 / 删除 ----------

const handleConfirm = async (row: Transfer): Promise<void> => {
  try {
    await ElMessageBox.confirm(
      '确认后将扣减调出仓库存、增加调入仓库存，并生成 2 条出入库流水，是否继续？',
      '确认调拨',
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await confirmTransfer(row.id, { version: row.version })
    ElMessage.success('调拨已确认')
    await fetchList()
  } catch {
    // 统一拦截
  }
}

const handleDelete = async (row: Transfer): Promise<void> => {
  try {
    await ElMessageBox.confirm(`确定删除调拨单 ${row.transferNo} 吗？`, '删除确认', {
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await deleteTransfer(row.id)
    ElMessage.success('调拨单已删除')
    await fetchList()
  } catch {
    // 统一拦截
  }
}

// ---------- 详情与打印 ----------

const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref<Transfer | null>(null)

const openDetail = async (row: Transfer): Promise<void> => {
  detailVisible.value = true
  detailLoading.value = true
  try {
    detail.value = await getTransferDetail(row.id)
  } catch {
    // 统一拦截
  } finally {
    detailLoading.value = false
  }
}

/** 打印：浏览器打印当前页，@media print 只保留打印区内容。 */
const handlePrint = (): void => {
  window.print()
}

onMounted(async () => {
  try {
    await Promise.all([fetchWarehouseOptions(), fetchGoodsOptions()])
  } catch {
    // 统一拦截
  }
  await fetchList()
})
</script>

<template>
  <div class="transfer-page">
    <!-- 查询条件 -->
    <BaseCard title="查询条件" subtitle="按单号、仓库、状态与调拨日期筛选库存调拨单">
      <el-form :inline="true" class="filter-form" @submit.prevent="handleSearch">
        <el-form-item label="关键字">
          <el-input v-model="query.keyword" clearable placeholder="调拨单号" style="width: 170px" />
        </el-form-item>
        <el-form-item label="仓库">
          <el-select v-model="query.warehouseId" clearable filterable placeholder="全部" style="width: 160px">
            <el-option v-for="w in warehouseOptions" :key="w.id" :label="w.name" :value="w.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="商品">
          <el-select v-model="query.goodsId" clearable filterable placeholder="全部" style="width: 170px">
            <el-option
              v-for="g in goodsOptions"
              :key="g.id"
              :label="`${g.code} ${g.name}`"
              :value="g.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="状态">
          <el-select v-model="query.status" clearable placeholder="全部" style="width: 130px">
            <el-option label="草稿" :value="TRANSFER_STATUS.DRAFT" />
            <el-option label="已确认" :value="TRANSFER_STATUS.CONFIRMED" />
          </el-select>
        </el-form-item>
        <el-form-item label="调拨日期">
          <el-date-picker
            v-model="dateRange"
            type="daterange"
            value-format="YYYY-MM-DD"
            range-separator="~"
            start-placeholder="起"
            end-placeholder="止"
            style="width: 230px"
          />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="handleSearch">查询</el-button>
          <el-button @click="handleReset">重置</el-button>
        </el-form-item>
      </el-form>
    </BaseCard>

    <!-- 查询结果 -->
    <BaseCard title="查询结果" body-padding="0" :loading="loading" class="result-card">
      <template #extra>
        <el-button
          v-perm="'inv:transfer:add'"
          type="primary"
          @click="openCreate"
        >
          新增调拨单
        </el-button>
      </template>

      <el-table :data="rows" border stripe style="width: 100%">
        <el-table-column prop="transferNo" label="调拨单号" width="180" />
        <el-table-column prop="fromWarehouseName" label="调出仓" width="120" />
        <el-table-column prop="toWarehouseName" label="调入仓" width="120" />
        <el-table-column prop="transferDate" label="调拨日期" width="120" />
        <el-table-column label="状态" width="90">
          <template #default="{ row }: { row: Transfer }">
            <el-tag :type="statusTag(row.status)" size="small">{{ statusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="总数量" width="110" align="right">
          <template #default="{ row }: { row: Transfer }">{{ formatQty(row.totalQty) }}</template>
        </el-table-column>
        <el-table-column prop="remark" label="备注" min-width="140" />
        <el-table-column label="操作" width="260" fixed="right">
          <template #default="{ row }: { row: Transfer }">
            <el-button link type="primary" @click="openDetail(row)">详情</el-button>
            <el-button
              v-if="isTransferDraft(row.status)"
              v-perm="'inv:transfer:edit'"
              link
              type="primary"
              @click="openEdit(row)"
            >
              编辑
            </el-button>
            <el-button
              v-if="isTransferDraft(row.status)"
              v-perm="'inv:transfer:confirm'"
              link
              type="primary"
              @click="handleConfirm(row)"
            >
              确认
            </el-button>
            <el-button
              v-if="isTransferDraft(row.status)"
              v-perm="'inv:transfer:edit'"
              link
              type="danger"
              @click="handleDelete(row)"
            >
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <template #footer>
        <div class="pagination">
          <el-pagination
            background
            layout="total, sizes, prev, pager, next, jumper"
            :current-page="query.page"
            :page-size="query.pageSize"
            :page-sizes="[10, 20, 50, 100]"
            :total="total"
            @current-change="handlePageChange"
            @size-change="handleSizeChange"
          />
        </div>
      </template>
    </BaseCard>

    <!-- 新增 / 编辑草稿抽屉 -->
    <el-drawer
      v-model="drawerVisible"
      :title="drawerMode === 'create' ? '新增库存调拨单' : '编辑库存调拨单草稿'"
      size="1000px"
      destroy-on-close
    >
      <el-form ref="formRef" :model="form" :rules="formRules" label-width="100px">
        <el-row :gutter="20">
          <el-col :span="8">
            <el-form-item label="调出仓库" prop="fromWarehouseId">
              <el-select
                v-model="form.fromWarehouseId"
                placeholder="请选择调出仓库"
                filterable
                style="width: 100%"
              >
                <el-option
                  v-for="warehouse in warehouseOptions"
                  :key="warehouse.id"
                  :label="warehouse.name"
                  :value="warehouse.id"
                />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="调入仓库" prop="toWarehouseId">
              <el-select
                v-model="form.toWarehouseId"
                placeholder="请选择调入仓库"
                filterable
                style="width: 100%"
              >
                <el-option
                  v-for="warehouse in warehouseOptions"
                  :key="warehouse.id"
                  :label="warehouse.name"
                  :value="warehouse.id"
                />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="调拨日期" prop="transferDate">
              <el-date-picker
                v-model="form.transferDate"
                type="date"
                value-format="YYYY-MM-DD"
                style="width: 100%"
              />
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="20">
          <el-col :span="24">
            <el-form-item label="备注">
              <el-input v-model="form.remark" maxlength="255" placeholder="可选" />
            </el-form-item>
          </el-col>
        </el-row>

        <!-- 明细行：商品与调拨数量，可增删 -->
        <el-form-item label="调拨明细">
          <div class="items-wrap">
            <el-table :data="itemForms" border size="small" style="width: 100%">
              <el-table-column label="商品" min-width="260">
                <template #default="{ row }: { row: TransferItemForm }">
                  <el-select
                    v-model="row.goodsId"
                    placeholder="请选择商品"
                    filterable
                    style="width: 100%"
                    @change="(value: number) => handleGoodsChange(row, value)"
                  >
                    <el-option
                      v-for="goods in goodsOptions"
                      :key="goods.id"
                      :label="`${goods.code} ${goods.name}`"
                      :value="goods.id"
                    />
                  </el-select>
                </template>
              </el-table-column>
              <el-table-column label="规格" width="130">
                <template #default="{ row }: { row: TransferItemForm }">
                  {{ row.goodsSpec ?? '-' }}
                </template>
              </el-table-column>
              <el-table-column label="调拨数量" width="150">
                <template #default="{ row }: { row: TransferItemForm }">
                  <el-input v-model="row.qty" placeholder="大于 0" />
                </template>
              </el-table-column>
              <el-table-column label="操作" width="80">
                <template #default="{ $index }: { $index: number }">
                  <el-button link type="danger" @click="removeItem($index)">删除</el-button>
                </template>
              </el-table-column>
            </el-table>
            <div class="items-footer">
              <el-button type="primary" plain size="small" @click="addItem">添加明细</el-button>
              <span class="items-total">合计数量：{{ formatQty(totalQty) }}</span>
            </div>
          </div>
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="drawerVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="handleSubmit">保存草稿</el-button>
      </template>
    </el-drawer>

    <!-- 详情 + 打印：打印区单独包裹，@media print 只显示该区域 -->
    <el-drawer v-model="detailVisible" title="库存调拨单详情" size="1000px" destroy-on-close>
      <div v-loading="detailLoading" class="print-area">
        <template v-if="detail">
          <div class="print-header">
            <h2 class="print-title">库存调拨单</h2>
            <div class="print-meta">
              <span>调拨单号：{{ detail.transferNo }}</span>
              <span>调拨日期：{{ detail.transferDate }}</span>
              <span>状态：{{ statusLabel(detail.status) }}</span>
            </div>
          </div>

          <el-descriptions :column="2" border class="print-desc">
            <el-descriptions-item label="调出仓">{{ detail.fromWarehouseName ?? '-' }}</el-descriptions-item>
            <el-descriptions-item label="调入仓">{{ detail.toWarehouseName ?? '-' }}</el-descriptions-item>
            <el-descriptions-item label="总数量">{{ formatQty(detail.totalQty) }}</el-descriptions-item>
            <el-descriptions-item label="备注">{{ detail.remark ?? '-' }}</el-descriptions-item>
          </el-descriptions>

          <el-table :data="detail.items" border size="small" class="print-table">
            <el-table-column prop="goodsCode" label="商品编码" width="120" />
            <el-table-column prop="goodsName" label="商品名称" min-width="160" />
            <el-table-column prop="goodsSpec" label="规格" width="120" />
            <el-table-column label="调拨数量" width="110" align="right">
              <template #default="{ row }: { row: Transfer['items'][number] }">
                {{ formatQty(row.qty) }}
              </template>
            </el-table-column>
            <el-table-column label="结转成本" width="110" align="right">
              <template #default="{ row }: { row: Transfer['items'][number] }">
                {{ formatQty(row.cost) }}
              </template>
            </el-table-column>
          </el-table>

          <div class="print-footer">
            <span>制单人：{{ detail.createdBy ?? '-' }}</span>
            <span>制单时间：{{ detail.createdAt }}</span>
          </div>
        </template>
      </div>

      <template #footer>
        <el-button @click="detailVisible = false">关闭</el-button>
        <el-button type="primary" class="no-print" @click="handlePrint">打印</el-button>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.transfer-page {
  padding: 8px;
}
.filter-form {
  flex-wrap: wrap;
  gap: 4px;
}
.result-card {
  margin-top: 8px;
}
.pagination {
  display: flex;
  justify-content: flex-end;
  margin-top: 16px;
}
.items-wrap {
  width: 100%;
}
.items-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 8px;
}
.items-total {
  font-size: 13px;
  color: #606266;
}
.print-header {
  margin-bottom: 12px;
}
.print-title {
  margin: 0 0 8px;
  font-size: 20px;
  text-align: center;
}
.print-meta {
  display: flex;
  justify-content: space-between;
  font-size: 13px;
  color: #606266;
}
.print-desc {
  margin-bottom: 12px;
}
.print-table {
  margin-bottom: 12px;
}
.print-footer {
  display: flex;
  justify-content: space-between;
  margin-top: 24px;
  font-size: 13px;
  color: #303133;
}

@media print {
  :global(body *) {
    visibility: hidden;
  }

  .print-area,
  .print-area * {
    visibility: visible;
  }

  .print-area .no-print {
    display: none !important;
  }

  .print-area {
    position: absolute;
    top: 0;
    left: 0;
    width: 100%;
    padding: 0 8mm;
  }
}
</style>
