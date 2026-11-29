<script setup lang="ts">
/** R-04 库存报表：余额/流水/预警/呆滞四视图，筛选、合计与异步导出。 */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { exportInventoryReport, getInventoryReport } from '@/api/inventoryReport'
import {
  downloadTaskFile,
  getTaskDetail,
  isTerminalTaskError,
} from '@/api/task'
import type {
  InventoryReportQuery,
  InventoryReportRow,
  InventoryReportTotals,
  InventoryReportType,
} from '@/types/inventoryReport'

const VIEW_OPTIONS: Array<{ label: string; value: InventoryReportType }> = [
  { label: '库存余额', value: 'balance' },
  { label: '出入库流水', value: 'flow' },
  { label: '库存预警', value: 'alert' },
  { label: '呆滞库存', value: 'aged' },
]

const query = reactive<InventoryReportQuery>({
  page: 1,
  pageSize: 20,
  reportType: 'balance',
  warehouseId: null,
  categoryId: null,
  goodsId: null,
  startDate: null,
  endDate: null,
  keyword: null,
})
const dateRange = ref<[string, string] | null>(null)
const rows = ref<InventoryReportRow[]>([])
const total = ref(0)
const totals = ref<InventoryReportTotals>({
  totalQty: 0,
  totalAmount: 0,
  rowCount: 0,
})
const loading = ref(false)
const exporting = ref(false)
const exportProgress = ref(0)

let exportTimer: ReturnType<typeof setTimeout> | null = null
let exportController: AbortController | null = null
let disposed = false
let polls = 0
let failures = 0
const MAX_POLLS = 150
const MAX_FAILURES = 3

interface Column {
  prop: string
  label: string
  width?: string
}

const columns = computed<Column[]>(() => {
  switch (query.reportType) {
    case 'flow':
      return [
        { prop: 'bizTime', label: '业务时间', width: '170' },
        { prop: 'flowType', label: '类型', width: '120' },
        { prop: 'direction', label: '方向', width: '80' },
        { prop: 'warehouseName', label: '仓库', width: '120' },
        { prop: 'goodsCode', label: '商品编码', width: '120' },
        { prop: 'goodsName', label: '商品名称', width: '150' },
        { prop: 'qty', label: '数量', width: '100' },
        { prop: 'beforeQty', label: '变动前', width: '100' },
        { prop: 'afterQty', label: '变动后', width: '100' },
        { prop: 'unitCost', label: '单位成本', width: '110' },
        { prop: 'amount', label: '金额', width: '120' },
        { prop: 'sourceNo', label: '来源单号', width: '160' },
      ]
    case 'alert':
      return [
        { prop: 'warehouseName', label: '仓库', width: '120' },
        { prop: 'goodsCode', label: '商品编码', width: '120' },
        { prop: 'goodsName', label: '商品名称', width: '150' },
        { prop: 'alertType', label: '预警类型', width: '120' },
        { prop: 'currentQty', label: '当前数量', width: '110' },
        { prop: 'threshold', label: '阈值', width: '100' },
        { prop: 'handled', label: '已处理', width: '90' },
        { prop: 'triggerTime', label: '触发时间', width: '170' },
        { prop: 'amount', label: '库存金额', width: '120' },
      ]
    case 'aged':
      return [
        { prop: 'warehouseName', label: '仓库', width: '120' },
        { prop: 'goodsCode', label: '商品编码', width: '120' },
        { prop: 'goodsName', label: '商品名称', width: '150' },
        { prop: 'lastOutDate', label: '最后出库日期', width: '130' },
        { prop: 'agedDays', label: '呆滞天数', width: '100' },
        { prop: 'qty', label: '数量', width: '100' },
        { prop: 'avgCost', label: '平均成本', width: '110' },
        { prop: 'amount', label: '库存金额', width: '120' },
      ]
    default:
      return [
        { prop: 'warehouseName', label: '仓库', width: '120' },
        { prop: 'goodsCode', label: '商品编码', width: '120' },
        { prop: 'goodsName', label: '商品名称', width: '150' },
        { prop: 'goodsSpec', label: '规格', width: '110' },
        { prop: 'unitName', label: '单位', width: '80' },
        { prop: 'qty', label: '账面数量', width: '110' },
        { prop: 'lockedQty', label: '锁定数量', width: '110' },
        { prop: 'availableQty', label: '可用数量', width: '110' },
        { prop: 'avgCost', label: '平均成本', width: '110' },
        { prop: 'amount', label: '库存金额', width: '120' },
      ]
  }
})

const money = (value: unknown): string => {
  if (value === undefined || value === null || value === '') return '0.00'
  return Number(value).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
}
const qty = (value: unknown): string => {
  if (value === undefined || value === null || value === '') return '0'
  return Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 4 })
}
const cellValue = (row: InventoryReportRow, prop: string): string => {
  const value = (row as unknown as Record<string, unknown>)[prop]
  if (prop === 'direction') return value === 1 ? '入库' : '出库'
  if (prop === 'handled') return value ? '是' : '否'
  if (
    prop === 'amount' ||
    prop === 'avgCost' ||
    prop === 'unitCost' ||
    prop === 'threshold'
  ) {
    return money(value)
  }
  if (
    prop === 'qty' ||
    prop === 'lockedQty' ||
    prop === 'availableQty' ||
    prop === 'beforeQty' ||
    prop === 'afterQty' ||
    prop === 'currentQty'
  ) {
    return qty(value)
  }
  return value === undefined || value === null ? '' : String(value)
}

const load = async (): Promise<void> => {
  loading.value = true
  try {
    query.startDate = dateRange.value?.[0] ?? null
    query.endDate = dateRange.value?.[1] ?? null
    const result = await getInventoryReport(query)
    rows.value = result.items
    total.value = result.total
    totals.value = result.totals
  } catch {
    // 统一拦截
  } finally {
    loading.value = false
  }
}
const search = (): void => {
  query.page = 1
  void load()
}
const reset = (): void => {
  query.page = 1
  query.reportType = 'balance'
  query.warehouseId = null
  query.categoryId = null
  query.goodsId = null
  query.keyword = null
  dateRange.value = null
  void load()
}
const handleTypeChange = (): void => {
  query.page = 1
  void load()
}

const stopPolling = (): void => {
  if (exportTimer) clearTimeout(exportTimer)
  exportTimer = null
  exporting.value = false
}
onBeforeUnmount(() => {
  disposed = true
  stopPolling()
  exportController?.abort()
})
const pollExport = async (taskId: string): Promise<void> => {
  if (disposed || !exporting.value) return
  polls += 1
  exportController = new AbortController()
  try {
    const task = await getTaskDetail(taskId, exportController.signal)
    if (disposed) return
    failures = 0
    exportProgress.value = task.progress
    if (task.status === 3) {
      stopPolling()
      exportProgress.value = 100
      if (!task.canDownload) {
        ElMessage.error('任务没有可下载文件或无下载权限')
        return
      }
      await downloadTaskFile(task)
      if (!disposed) ElMessage.success('导出完成，文件已下载')
      return
    }
    if (task.status === 4) {
      stopPolling()
      ElMessage.error(`导出失败：${task.errorMsg ?? '未知错误'}`)
      return
    }
  } catch (error) {
    if (disposed) return
    failures += 1
    if (!exporting.value) return
    if (isTerminalTaskError(error) || failures >= MAX_FAILURES) {
      stopPolling()
      ElMessage.error('无法继续查询任务，请稍后在任务列表查看')
      return
    }
  }
  if (disposed || !exporting.value) return
  if (polls >= MAX_POLLS) {
    stopPolling()
    ElMessage.warning('已停止等待，请稍后在任务列表查看结果')
    return
  }
  exportTimer = setTimeout(() => void pollExport(taskId), 2000 * Math.max(1, failures))
}
const doExport = async (): Promise<void> => {
  if (exporting.value) return
  try {
    exporting.value = true
    exportProgress.value = 0
    const task = await exportInventoryReport(query)
    if (disposed) return
    if (!task.taskId) throw new Error('未获取到任务 ID')
    polls = 0
    failures = 0
    void pollExport(task.taskId)
  } catch {
    stopPolling()
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="inventory-report-page">
    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>库存报表</span>
          <el-button type="primary" :loading="exporting" @click="doExport">
            {{ exporting ? `导出中 ${exportProgress}%` : '导出报表' }}
          </el-button>
        </div>
      </template>

      <el-form :inline="true" class="filter-form" @submit.prevent="search">
        <el-form-item label="视图">
          <el-select v-model="query.reportType" style="width: 140px" @change="handleTypeChange">
            <el-option v-for="item in VIEW_OPTIONS" :key="item.value" :label="item.label" :value="item.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="关键字">
          <el-input v-model="query.keyword" clearable placeholder="商品编码/名称/条码" style="width: 190px" />
        </el-form-item>
        <el-form-item label="仓库ID">
          <el-input-number v-model="query.warehouseId" :min="1" controls-position="right" style="width: 130px" />
        </el-form-item>
        <el-form-item label="分类ID">
          <el-input-number v-model="query.categoryId" :min="1" controls-position="right" style="width: 130px" />
        </el-form-item>
        <el-form-item label="商品ID">
          <el-input-number v-model="query.goodsId" :min="1" controls-position="right" style="width: 130px" />
        </el-form-item>
        <el-form-item v-if="query.reportType === 'flow'" label="业务时间">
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
          <el-button type="primary" @click="search">查询</el-button>
          <el-button @click="reset">重置</el-button>
        </el-form-item>
      </el-form>

      <div class="totals">
        <div><span>记录数</span><b>{{ totals.rowCount }}</b></div>
        <div><span>数量合计</span><b>{{ qty(totals.totalQty) }}</b></div>
        <div><span>金额合计</span><b>¥{{ money(totals.totalAmount) }}</b></div>
      </div>

      <el-table v-loading="loading" :data="rows" border stripe style="width: 100%">
        <el-table-column
          v-for="column in columns"
          :key="column.prop"
          :prop="column.prop"
          :label="column.label"
          :width="column.width"
        >
          <template #default="{ row }: { row: InventoryReportRow }">
            {{ cellValue(row, column.prop) }}
          </template>
        </el-table-column>
      </el-table>

      <div class="pagination">
        <el-pagination
          background
          layout="total, sizes, prev, pager, next, jumper"
          :current-page="query.page"
          :page-size="query.pageSize"
          :page-sizes="[10, 20, 50, 100]"
          :total="total"
          @current-change="(page: number) => { query.page = page; void load() }"
          @size-change="(size: number) => { query.pageSize = size; query.page = 1; void load() }"
        />
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.inventory-report-page { padding: 16px; }
.card-header { display: flex; align-items: center; justify-content: space-between; }
.filter-form { flex-wrap: wrap; gap: 4px; }
.totals { display: flex; gap: 12px; margin-bottom: 12px; }
.totals div { flex: 1 1 160px; padding: 10px 14px; border: 1px solid #ebeef5; border-radius: 4px; display: flex; flex-direction: column; gap: 4px; }
.totals span { font-size: 12px; color: #909399; }
.totals b { font-size: 18px; }
.pagination { display: flex; justify-content: flex-end; margin-top: 16px; }
</style>
