<script setup lang="ts">
/** R-05 财务报表：应收/应付/收款/付款/利润五视图，含税简化口径。 */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { exportFinanceReport, getFinanceReport } from '@/api/financeReport'
import {
  downloadTaskFile,
  getTaskDetail,
  isTerminalTaskError,
} from '@/api/task'
import type {
  FinanceReportQuery,
  FinanceReportRow,
  FinanceReportTotals,
  FinanceReportType,
} from '@/types/financeReport'

const VIEW_OPTIONS: Array<{ label: string; value: FinanceReportType }> = [
  { label: '应收汇总', value: 'receivable' },
  { label: '应付汇总', value: 'payable' },
  { label: '收款明细', value: 'receipt' },
  { label: '付款明细', value: 'payment' },
  { label: '利润表', value: 'profit' },
]

const query = reactive<FinanceReportQuery>({
  page: 1,
  pageSize: 20,
  reportType: 'receivable',
  startDate: null,
  endDate: null,
  customerId: null,
  supplierId: null,
  deptId: null,
  keyword: null,
})
const dateRange = ref<[string, string] | null>(null)
const rows = ref<FinanceReportRow[]>([])
const total = ref(0)
const totals = ref<FinanceReportTotals>({ totalAmount: 0, rowCount: 0 })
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
    case 'receivable':
      return [
        { prop: 'billDate', label: '单据日期', width: '130' },
        { prop: 'sourceNo', label: '来源单号', width: '170' },
        { prop: 'customerName', label: '客户', width: '160' },
        { prop: 'amount', label: '应收金额', width: '130' },
        { prop: 'receivedAmount', label: '已收金额', width: '130' },
        { prop: 'unreceivedAmount', label: '未收金额', width: '130' },
        { prop: 'status', label: '状态', width: '100' },
      ]
    case 'payable':
      return [
        { prop: 'billDate', label: '单据日期', width: '130' },
        { prop: 'sourceNo', label: '来源单号', width: '170' },
        { prop: 'supplierName', label: '供应商', width: '160' },
        { prop: 'amount', label: '应付金额', width: '130' },
        { prop: 'paidAmount', label: '已付金额', width: '130' },
        { prop: 'unpaidAmount', label: '未付金额', width: '130' },
        { prop: 'status', label: '状态', width: '100' },
      ]
    case 'receipt':
      return [
        { prop: 'receiptNo', label: '收款单号', width: '170' },
        { prop: 'receiptDate', label: '收款日期', width: '130' },
        { prop: 'customerName', label: '客户', width: '160' },
        { prop: 'amount', label: '收款金额', width: '130' },
        { prop: 'allocatedAmount', label: '已核销', width: '130' },
        { prop: 'unallocatedAmount', label: '未分配', width: '130' },
        { prop: 'method', label: '方式', width: '110' },
        { prop: 'account', label: '账户', width: '150' },
      ]
    case 'payment':
      return [
        { prop: 'paymentNo', label: '付款单号', width: '170' },
        { prop: 'paymentDate', label: '付款日期', width: '130' },
        { prop: 'supplierName', label: '供应商', width: '160' },
        { prop: 'amount', label: '付款金额', width: '130' },
        { prop: 'allocatedAmount', label: '已核销', width: '130' },
        { prop: 'unallocatedAmount', label: '未分配', width: '130' },
        { prop: 'method', label: '方式', width: '110' },
        { prop: 'account', label: '账户', width: '150' },
      ]
    default:
      return [
        { prop: 'period', label: '期间', width: '200' },
        { prop: 'revenue', label: '销售收入', width: '150' },
        { prop: 'cost', label: '销售成本', width: '150' },
        { prop: 'expense', label: '费用', width: '140' },
        { prop: 'profit', label: '利润', width: '150' },
        { prop: 'note', label: '口径说明' },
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
const cellValue = (row: FinanceReportRow, prop: string): string => {
  const value = (row as unknown as Record<string, unknown>)[prop]
  if (prop === 'status') {
    return value === 0 ? '未结算' : value === 1 ? '部分结算' : '已结算'
  }
  if (
    prop === 'amount' ||
    prop === 'receivedAmount' ||
    prop === 'unreceivedAmount' ||
    prop === 'paidAmount' ||
    prop === 'unpaidAmount' ||
    prop === 'allocatedAmount' ||
    prop === 'unallocatedAmount' ||
    prop === 'revenue' ||
    prop === 'cost' ||
    prop === 'expense' ||
    prop === 'profit'
  ) {
    return money(value)
  }
  return value === undefined || value === null ? '' : String(value)
}

const load = async (): Promise<void> => {
  loading.value = true
  try {
    query.startDate = dateRange.value?.[0] ?? null
    query.endDate = dateRange.value?.[1] ?? null
    const result = await getFinanceReport(query)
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
  query.reportType = 'receivable'
  query.customerId = null
  query.supplierId = null
  query.deptId = null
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
    const task = await exportFinanceReport(query)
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
  <div class="finance-report-page">
    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>财务报表</span>
          <el-button type="primary" :loading="exporting" @click="doExport">
            {{ exporting ? `导出中 ${exportProgress}%` : '导出报表' }}
          </el-button>
        </div>
      </template>

      <el-alert
        v-if="query.reportType === 'profit'"
        class="scope-note"
        type="info"
        :closable="false"
        show-icon
        title="含税简化口径：收入=确认出库-确认退货，成本=出库流水成本-退货流水成本，费用=fin_expense 合计"
      />

      <el-form :inline="true" class="filter-form" @submit.prevent="search">
        <el-form-item label="视图">
          <el-select v-model="query.reportType" style="width: 140px" @change="handleTypeChange">
            <el-option v-for="item in VIEW_OPTIONS" :key="item.value" :label="item.label" :value="item.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="日期">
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
        <el-form-item v-if="query.reportType === 'receivable' || query.reportType === 'receipt' || query.reportType === 'profit'" label="客户ID">
          <el-input-number v-model="query.customerId" :min="1" controls-position="right" style="width: 130px" />
        </el-form-item>
        <el-form-item v-if="query.reportType === 'payable' || query.reportType === 'payment'" label="供应商ID">
          <el-input-number v-model="query.supplierId" :min="1" controls-position="right" style="width: 130px" />
        </el-form-item>
        <el-form-item label="部门ID">
          <el-input-number v-model="query.deptId" :min="1" controls-position="right" style="width: 130px" />
        </el-form-item>
        <el-form-item label="关键字">
          <el-input v-model="query.keyword" clearable placeholder="单号/费用类型" style="width: 170px" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="search">查询</el-button>
          <el-button @click="reset">重置</el-button>
        </el-form-item>
      </el-form>

      <div class="totals">
        <div v-if="query.reportType !== 'profit'">
          <span>合计金额</span><b>¥{{ money(totals.totalAmount) }}</b>
        </div>
        <div v-if="query.reportType === 'profit'">
          <span>销售收入</span><b>¥{{ money(totals.revenue) }}</b>
        </div>
        <div v-if="query.reportType === 'profit'">
          <span>销售成本</span><b>¥{{ money(totals.cost) }}</b>
        </div>
        <div v-if="query.reportType === 'profit'">
          <span>费用</span><b>¥{{ money(totals.expense) }}</b>
        </div>
        <div v-if="query.reportType === 'profit'">
          <span>利润</span><b>¥{{ money(totals.profit) }}</b>
        </div>
        <div><span>记录数</span><b>{{ totals.rowCount }}</b></div>
      </div>

      <el-table v-loading="loading" :data="rows" border stripe style="width: 100%">
        <el-table-column
          v-for="column in columns"
          :key="column.prop"
          :prop="column.prop"
          :label="column.label"
          :width="column.width"
        >
          <template #default="{ row }: { row: FinanceReportRow }">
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
.finance-report-page { padding: 16px; }
.card-header { display: flex; align-items: center; justify-content: space-between; }
.scope-note { margin-bottom: 12px; }
.filter-form { flex-wrap: wrap; gap: 4px; }
.totals { display: flex; gap: 12px; margin-bottom: 12px; flex-wrap: wrap; }
.totals div { flex: 1 1 140px; padding: 10px 14px; border: 1px solid #ebeef5; border-radius: 4px; display: flex; flex-direction: column; gap: 4px; }
.totals span { font-size: 12px; color: #909399; }
.totals b { font-size: 18px; }
.pagination { display: flex; justify-content: flex-end; margin-top: 16px; }
</style>
