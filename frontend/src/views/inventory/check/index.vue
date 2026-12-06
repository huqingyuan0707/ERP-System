<script setup lang="ts">
/**
 * I-04 库存盘点页。
 * 结构：查询条件 + 盘点单列表 + 新增/编辑草稿抽屉 + 详情/打印抽屉。
 * 与后端保持一致：
 *   - 新建即草稿；选择盘点仓库后按「库存快照」接口带出账面数量，用户只填实盘数量；
 *   - 确认后同一事务「按实盘调整库存 + 写盘盈/盘亏流水」，不可再改；
 *   - 修改与确认都要回传 version 做乐观锁校验；
 *   - 差异数量与差异金额由后端在确认时重算，页面草稿阶段只做本地预估展示。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'

import { getGoodsList } from '@/api/goods'
import {
  confirmCheck,
  createCheck,
  deleteCheck,
  getCheckDetail,
  getCheckList,
  getCheckSource,
  updateCheck,
} from '@/api/inventoryCheck'
import { getWarehouseList } from '@/api/warehouse'
import BaseCard from '@/components/BaseCard.vue'
import type { Goods } from '@/types/goods'
import {
  CHECK_STATUS,
  CHECK_STATUS_LABEL,
  CHECK_STATUS_TAG,
  isCheckDraft,
  type Check,
  type CheckItemPayload,
  type CheckQuery,
} from '@/types/inventoryCheck'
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
const formatMoney = (value: string | number | null | undefined): string =>
  toNum(value).toFixed(2)

// ---------- 列表与筛选 ----------

const loading = ref(false)
const rows = ref<Check[]>([])
const total = ref(0)
const query = reactive<CheckQuery>({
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
    const result = await getCheckList(query)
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

const statusLabel = (status: number): string => CHECK_STATUS_LABEL[status] ?? '未知'
const statusTag = (status: number): 'info' | 'success' => CHECK_STATUS_TAG[status] ?? 'info'

// ---------- 新增 / 编辑草稿 ----------

/** 抽屉内的明细行：账面数量来自库存快照，实盘数量由用户填写。 */
interface CheckItemForm {
  /** 表格渲染用的稳定 key，不提交给后端 */
  key: number
  goodsId: number | null
  goodsCode: string | null
  goodsName: string | null
  goodsSpec: string | null
  bookQty: string
  realQty: string
}

interface CheckForm {
  id: number | null
  warehouseId: number | null
  checkDate: string
  remark: string
  version: number | null
}

const drawerVisible = ref(false)
const drawerMode = ref<'create' | 'edit'>('create')
const submitting = ref(false)
const sourceLoading = ref(false)
const formRef = ref<FormInstance>()
const form = reactive<CheckForm>({
  id: null,
  warehouseId: null,
  checkDate: '',
  remark: '',
  version: null,
})
const itemForms = ref<CheckItemForm[]>([])
/** 明细行 key 自增计数器，保证表格渲染 key 唯一 */
let itemKeySeed = 0

const formRules: FormRules = {
  warehouseId: [{ required: true, message: '请选择盘点仓库', trigger: 'change' }],
  checkDate: [{ required: true, message: '请选择盘点日期', trigger: 'change' }],
}

/** 本地预估差异数量：实盘 - 账面，正数为盘盈、负数为盘亏，后端确认时会重算。 */
const rowDiff = (item: CheckItemForm): number => toNum(item.realQty) - toNum(item.bookQty)

/** 草稿阶段的差异合计预估。 */
const diffQtyTotal = computed<number>(() =>
  itemForms.value.reduce((sum, item) => sum + rowDiff(item), 0),
)

const createEmptyItem = (): CheckItemForm => {
  itemKeySeed += 1
  return {
    key: itemKeySeed,
    goodsId: null,
    goodsCode: null,
    goodsName: null,
    goodsSpec: null,
    bookQty: '0',
    realQty: '',
  }
}

const addItem = (): void => {
  itemForms.value.push(createEmptyItem())
}

const removeItem = (index: number): void => {
  itemForms.value.splice(index, 1)
}

/** 手工添加明细时回填商品编码、名称与规格。 */
const handleGoodsChange = (item: CheckItemForm, goodsId: number): void => {
  const goods = goodsOptions.value.find((option) => option.id === goodsId)
  item.goodsId = goodsId
  item.goodsCode = goods?.code ?? null
  item.goodsName = goods?.name ?? null
  item.goodsSpec = goods?.spec ?? null
}

/**
 * 选择仓库后拉取该仓当前库存快照作为盘点底稿。
 * 注意：后端该接口的查询参数名是 snake_case 的 warehouse_id，与其它接口不同，
 * 这里通过 api 层的 getCheckSource 处理，页面无需关心差异。
 */
const handleWarehouseChange = async (warehouseId: number): Promise<void> => {
  sourceLoading.value = true
  try {
    const source = await getCheckSource(warehouseId)
    itemForms.value = source.items.map((sourceItem) => {
      itemKeySeed += 1
      return {
        key: itemKeySeed,
        goodsId: sourceItem.goodsId,
        goodsCode: sourceItem.goodsCode,
        goodsName: sourceItem.goodsName,
        goodsSpec: sourceItem.goodsSpec,
        bookQty: formatQty(sourceItem.bookQty),
        realQty: formatQty(sourceItem.bookQty),
      }
    })
    ElMessage.success(`已带出 ${source.items.length} 条库存快照，请核对实盘数量`)
  } catch {
    // 统一拦截
  } finally {
    sourceLoading.value = false
  }
}

const resetForm = (): void => {
  form.id = null
  form.warehouseId = null
  form.checkDate = ''
  form.remark = ''
  form.version = null
  itemForms.value = []
  formRef.value?.clearValidate()
}

const openCreate = (): void => {
  drawerMode.value = 'create'
  resetForm()
  form.checkDate = new Date().toISOString().slice(0, 10)
  drawerVisible.value = true
}

const openEdit = async (row: Check): Promise<void> => {
  drawerMode.value = 'edit'
  resetForm()
  try {
    const detail = await getCheckDetail(row.id)
    form.id = detail.id
    form.warehouseId = detail.warehouseId
    form.checkDate = detail.checkDate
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
        bookQty: formatQty(item.bookQty),
        realQty: formatQty(item.realQty),
      }
    })
    drawerVisible.value = true
  } catch {
    // 统一拦截
  }
}

/** 组装提交给后端的明细入参：只提交商品与实盘数量，账面数量由后端按当前库存取。 */
const buildItemPayloads = (): CheckItemPayload[] =>
  itemForms.value
    .filter((item) => item.goodsId !== null && item.realQty !== '')
    .map((item) => ({ goodsId: item.goodsId as number, realQty: formatQty(item.realQty) }))

const handleSubmit = async (): Promise<void> => {
  if (!formRef.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return
  const payloads = buildItemPayloads()
  if (payloads.length === 0) {
    ElMessage.warning('请至少填写一行商品的实盘数量')
    return
  }
  submitting.value = true
  try {
    if (drawerMode.value === 'create') {
      await createCheck({
        warehouseId: form.warehouseId as number,
        checkDate: form.checkDate,
        remark: form.remark || null,
        items: payloads,
      })
      ElMessage.success('盘点单已保存为草稿')
    } else {
      await updateCheck(form.id as number, {
        warehouseId: form.warehouseId as number,
        checkDate: form.checkDate,
        remark: form.remark || null,
        items: payloads,
        version: form.version as number,
      })
      ElMessage.success('盘点单草稿已更新')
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

const handleConfirm = async (row: Check): Promise<void> => {
  try {
    await ElMessageBox.confirm(
      '确认后将按实盘数量调整库存，并生成盘盈或盘亏流水，是否继续？',
      '确认盘点',
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await confirmCheck(row.id, { version: row.version })
    ElMessage.success('盘点已确认')
    await fetchList()
  } catch {
    // 统一拦截
  }
}

const handleDelete = async (row: Check): Promise<void> => {
  try {
    await ElMessageBox.confirm(`确定删除盘点单 ${row.checkNo} 吗？`, '删除确认', {
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await deleteCheck(row.id)
    ElMessage.success('盘点单已删除')
    await fetchList()
  } catch {
    // 统一拦截
  }
}

// ---------- 详情与打印 ----------

const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref<Check | null>(null)

const openDetail = async (row: Check): Promise<void> => {
  detailVisible.value = true
  detailLoading.value = true
  try {
    detail.value = await getCheckDetail(row.id)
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
  <div class="check-page">
    <!-- 查询条件 -->
    <BaseCard title="查询条件" subtitle="按单号、仓库、状态与盘点日期筛选库存盘点单">
      <el-form :inline="true" class="filter-form" @submit.prevent="handleSearch">
        <el-form-item label="关键字">
          <el-input v-model="query.keyword" clearable placeholder="盘点单号" style="width: 170px" />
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
            <el-option label="草稿" :value="CHECK_STATUS.DRAFT" />
            <el-option label="已确认" :value="CHECK_STATUS.CONFIRMED" />
          </el-select>
        </el-form-item>
        <el-form-item label="盘点日期">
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
        <el-button v-perm="'inv:check:add'" type="primary" @click="openCreate">新增盘点单</el-button>
      </template>

      <el-table :data="rows" border stripe style="width: 100%">
        <el-table-column prop="checkNo" label="盘点单号" width="180" />
        <el-table-column prop="warehouseName" label="盘点仓" width="120" />
        <el-table-column prop="checkDate" label="盘点日期" width="120" />
        <el-table-column label="状态" width="90">
          <template #default="{ row }: { row: Check }">
            <el-tag :type="statusTag(row.status)" size="small">{{ statusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="差异数量" width="110" align="right">
          <template #default="{ row }: { row: Check }">{{ formatQty(row.totalDiffQty) }}</template>
        </el-table-column>
        <el-table-column label="差异金额" width="120" align="right">
          <template #default="{ row }: { row: Check }">{{ formatMoney(row.totalDiffAmount) }}</template>
        </el-table-column>
        <el-table-column prop="remark" label="备注" min-width="130" />
        <el-table-column label="操作" width="260" fixed="right">
          <template #default="{ row }: { row: Check }">
            <el-button link type="primary" @click="openDetail(row)">详情</el-button>
            <el-button
              v-if="isCheckDraft(row.status)"
              v-perm="'inv:check:edit'"
              link
              type="primary"
              @click="openEdit(row)"
            >
              编辑
            </el-button>
            <el-button
              v-if="isCheckDraft(row.status)"
              v-perm="'inv:check:confirm'"
              link
              type="primary"
              @click="handleConfirm(row)"
            >
              确认
            </el-button>
            <el-button
              v-if="isCheckDraft(row.status)"
              v-perm="'inv:check:edit'"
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
      :title="drawerMode === 'create' ? '新增库存盘点单' : '编辑库存盘点单草稿'"
      size="1000px"
      destroy-on-close
    >
      <el-form ref="formRef" :model="form" :rules="formRules" label-width="100px">
        <el-row :gutter="20">
          <el-col :span="8">
            <el-form-item label="盘点仓库" prop="warehouseId">
              <el-select
                v-model="form.warehouseId"
                placeholder="请选择盘点仓库"
                filterable
                :loading="sourceLoading"
                style="width: 100%"
                @change="handleWarehouseChange"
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
            <el-form-item label="盘点日期" prop="checkDate">
              <el-date-picker
                v-model="form.checkDate"
                type="date"
                value-format="YYYY-MM-DD"
                style="width: 100%"
              />
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="差异合计">
              <el-input :model-value="formatQty(diffQtyTotal)" disabled />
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

        <!-- 明细行：账面数量来自库存快照，实盘数量由盘点人填写 -->
        <el-form-item label="盘点明细">
          <div class="items-wrap">
            <el-table v-loading="sourceLoading" :data="itemForms" border size="small" style="width: 100%">
              <el-table-column label="商品" min-width="240">
                <template #default="{ row }: { row: CheckItemForm }">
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
              <el-table-column label="规格" width="120">
                <template #default="{ row }: { row: CheckItemForm }">
                  {{ row.goodsSpec ?? '-' }}
                </template>
              </el-table-column>
              <el-table-column label="账面数量" width="110" align="right">
                <template #default="{ row }: { row: CheckItemForm }">{{ formatQty(row.bookQty) }}</template>
              </el-table-column>
              <el-table-column label="实盘数量" width="130">
                <template #default="{ row }: { row: CheckItemForm }">
                  <el-input v-model="row.realQty" placeholder="大于等于 0" />
                </template>
              </el-table-column>
              <el-table-column label="差异" width="100" align="right">
                <template #default="{ row }: { row: CheckItemForm }">{{ formatQty(rowDiff(row)) }}</template>
              </el-table-column>
              <el-table-column label="操作" width="80">
                <template #default="{ $index }: { $index: number }">
                  <el-button link type="danger" @click="removeItem($index)">删除</el-button>
                </template>
              </el-table-column>
            </el-table>
            <div class="items-footer">
              <el-button type="primary" plain size="small" @click="addItem">添加明细</el-button>
              <span class="items-total">差异合计：{{ formatQty(diffQtyTotal) }}</span>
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
    <el-drawer v-model="detailVisible" title="库存盘点单详情" size="1000px" destroy-on-close>
      <div v-loading="detailLoading" class="print-area">
        <template v-if="detail">
          <div class="print-header">
            <h2 class="print-title">库存盘点单</h2>
            <div class="print-meta">
              <span>盘点单号：{{ detail.checkNo }}</span>
              <span>盘点日期：{{ detail.checkDate }}</span>
              <span>状态：{{ statusLabel(detail.status) }}</span>
            </div>
          </div>

          <el-descriptions :column="2" border class="print-desc">
            <el-descriptions-item label="盘点仓">{{ detail.warehouseName ?? '-' }}</el-descriptions-item>
            <el-descriptions-item label="差异合计">{{ formatQty(detail.totalDiffQty) }}</el-descriptions-item>
            <el-descriptions-item label="差异金额">{{ formatMoney(detail.totalDiffAmount) }}</el-descriptions-item>
            <el-descriptions-item label="备注">{{ detail.remark ?? '-' }}</el-descriptions-item>
          </el-descriptions>

          <el-table :data="detail.items" border size="small" class="print-table">
            <el-table-column prop="goodsCode" label="商品编码" width="120" />
            <el-table-column prop="goodsName" label="商品名称" min-width="150" />
            <el-table-column prop="goodsSpec" label="规格" width="110" />
            <el-table-column label="账面数量" width="100" align="right">
              <template #default="{ row }: { row: Check['items'][number] }">
                {{ formatQty(row.bookQty) }}
              </template>
            </el-table-column>
            <el-table-column label="实盘数量" width="100" align="right">
              <template #default="{ row }: { row: Check['items'][number] }">
                {{ formatQty(row.realQty) }}
              </template>
            </el-table-column>
            <el-table-column label="差异数量" width="100" align="right">
              <template #default="{ row }: { row: Check['items'][number] }">
                {{ formatQty(row.diffQty) }}
              </template>
            </el-table-column>
          </el-table>

          <div class="print-footer">
            <span>盘点调整人：{{ detail.adjustBy ?? '-' }}</span>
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
.check-page {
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
