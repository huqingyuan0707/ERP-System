<script setup lang="ts">
/** F-05 费用管理：登记即生效，费用汇入 R-05 利润表。 */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { FormInstance, FormRules } from 'element-plus'

import {
  createExpense,
  deleteExpense,
  exportExpenses,
  getExpenseList,
  getExpenseSummary,
  updateExpense,
} from '@/api/expense'
import { getDeptTree } from '@/api/dept'
import { getUserOptions } from '@/api/employee'
import { downloadTaskFile, getTaskDetail, isTerminalTaskError } from '@/api/task'
import { useDict } from '@/composables/useDict'
import type { Dept } from '@/types/dept'
import type { UserOption } from '@/types/employee'
import type {
  Expense,
  ExpenseCreatePayload,
  ExpenseQuery,
  ExpenseSummary,
  ExpenseUpdatePayload,
} from '@/types/expense'

const { options: typeOptions, labelOf: typeLabelOf } = useDict('expense_type')
const deptOptions = ref<Dept[]>([])
const userOptions = ref<UserOption[]>([])

const query = reactive<ExpenseQuery>({
  page: 1,
  pageSize: 20,
  type: null,
  deptId: null,
  applicantId: null,
  expenseDateStart: null,
  expenseDateEnd: null,
  keyword: null,
})
const dateRange = ref<[string, string] | null>(null)
const rows = ref<Expense[]>([])
const total = ref(0)
const summary = reactive<ExpenseSummary>({ totalAmount: 0, count: 0 })
const loading = ref(false)

const drawerVisible = ref(false)
const editing = ref(false)
const formRef = ref<FormInstance>()
const submitting = ref(false)
const form = reactive<ExpenseCreatePayload & { id?: number; version?: number }>({
  type: '',
  amount: '',
  expenseDate: '',
  deptId: 0,
  applicantId: 0,
  remark: null,
})

const rules: FormRules = {
  type: [{ required: true, message: '请选择费用类型', trigger: 'change' }],
  amount: [
    { required: true, message: '请输入金额', trigger: 'blur' },
    {
      validator: (_rule, value: string, callback: (error?: Error) => void) => {
        if (!value || Number(value) <= 0) callback(new Error('金额必须大于 0'))
        else callback()
      },
      trigger: 'blur',
    },
  ],
  expenseDate: [{ required: true, message: '请选择费用日期', trigger: 'change' }],
  deptId: [{ required: true, message: '请选择部门', trigger: 'change' }],
  applicantId: [{ required: true, message: '请选择申请人', trigger: 'change' }],
}

const money = (value: unknown): string => {
  if (value === undefined || value === null || value === '') return '0.00'
  return Number(value).toFixed(2)
}
const applicantLabel = (id: number | null): string => {
  if (!id) return ''
  return userOptions.value.find((item) => item.id === id)?.realName
    ?? userOptions.value.find((item) => item.id === id)?.username
    ?? String(id)
}

const loadOptions = async (): Promise<void> => {
  try {
    const [depts, users] = await Promise.all([getDeptTree(), getUserOptions()])
    deptOptions.value = depts.filter((item) => item.status === 1)
    userOptions.value = users.filter((item) => item.status === 1)
  } catch {
    // 统一拦截
  }
}

const load = async (): Promise<void> => {
  loading.value = true
  try {
    query.expenseDateStart = dateRange.value?.[0] ?? null
    query.expenseDateEnd = dateRange.value?.[1] ?? null
    const [list, sum] = await Promise.all([
      getExpenseList(query),
      getExpenseSummary(query),
    ])
    rows.value = list.items
    total.value = list.total
    Object.assign(summary, sum)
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
  query.type = null
  query.deptId = null
  query.applicantId = null
  query.keyword = null
  dateRange.value = null
  void load()
}

const openCreate = (): void => {
  editing.value = false
  form.id = undefined
  form.version = undefined
  Object.assign(form, {
    type: '',
    amount: '',
    expenseDate: new Date().toISOString().slice(0, 10),
    deptId: deptOptions.value[0]?.id ?? 0,
    applicantId: userOptions.value[0]?.id ?? 0,
    remark: null,
  })
  drawerVisible.value = true
}
const openEdit = (row: Expense): void => {
  editing.value = true
  form.id = row.id
  form.version = row.version
  Object.assign(form, {
    type: row.type,
    amount: String(row.amount),
    expenseDate: row.expenseDate,
    deptId: row.deptId,
    applicantId: row.applicantId,
    remark: row.remark,
  })
  drawerVisible.value = true
}
const submit = async (): Promise<void> => {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return
  submitting.value = true
  try {
    const key = crypto.randomUUID()
    if (editing.value && form.id) {
      const payload: ExpenseUpdatePayload = {
        type: form.type,
        amount: form.amount,
        expenseDate: form.expenseDate,
        deptId: form.deptId,
        applicantId: form.applicantId,
        remark: form.remark,
        version: form.version ?? 1,
      }
      await updateExpense(form.id, payload, key)
    } else {
      const payload: ExpenseCreatePayload = {
        type: form.type,
        amount: form.amount,
        expenseDate: form.expenseDate,
        deptId: form.deptId,
        applicantId: form.applicantId,
        remark: form.remark,
      }
      await createExpense(payload, key)
    }
    drawerVisible.value = false
    ElMessage.success(editing.value ? '费用已更新' : '费用已登记')
    await load()
  } catch {
    // 统一拦截
  } finally {
    submitting.value = false
  }
}
const remove = async (row: Expense): Promise<void> => {
  try {
    await ElMessageBox.confirm(`确认删除费用 ${row.expenseNo}？`, '提示', { type: 'warning' })
    await deleteExpense(row.id, crypto.randomUUID())
    ElMessage.success('费用已删除')
    await load()
  } catch {
    // 用户取消或请求失败
  }
}

let exportTimer: ReturnType<typeof setTimeout> | null = null
let exportController: AbortController | null = null
let disposed = false
let polls = 0
let failures = 0
const exporting = ref(false)
const exportProgress = ref(0)
const MAX_POLLS = 150
const MAX_FAILURES = 3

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
    const task = await exportExpenses(query)
    if (disposed) return
    if (!task.taskId) throw new Error('未获取到任务 ID')
    polls = 0
    failures = 0
    void pollExport(task.taskId)
  } catch {
    stopPolling()
  }
}

const deptLabel = computed(() => (id: number) =>
  deptOptions.value.find((item) => item.id === id)?.name ?? String(id),
)

onMounted(() => {
  void loadOptions()
  void load()
})
</script>

<template>
  <div class="expense-page">
    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>费用管理</span>
          <div>
            <el-button v-perm="'report:export'" :loading="exporting" @click="doExport">
              {{ exporting ? `导出中 ${exportProgress}%` : '导出' }}
            </el-button>
            <el-button v-perm="'fin:expense:add'" type="primary" @click="openCreate">新增费用</el-button>
          </div>
        </div>
      </template>

      <div class="summary">
        <div><span>费用合计</span><b>¥{{ money(summary.totalAmount) }}</b></div>
        <div><span>笔数</span><b>{{ summary.count }}</b></div>
      </div>

      <el-form :inline="true" class="filter-form" @submit.prevent="search">
        <el-form-item label="类型">
          <el-select v-model="query.type" clearable placeholder="全部" style="width: 130px">
            <el-option v-for="item in typeOptions" :key="item.value" :label="item.label" :value="item.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="部门">
          <el-select v-model="query.deptId" clearable placeholder="全部" style="width: 150px">
            <el-option v-for="item in deptOptions" :key="item.id" :label="item.name" :value="item.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="申请人">
          <el-select v-model="query.applicantId" clearable filterable placeholder="全部" style="width: 160px">
            <el-option
              v-for="item in userOptions"
              :key="item.id"
              :label="item.realName || item.username"
              :value="item.id"
            />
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
        <el-form-item label="关键字">
          <el-input v-model="query.keyword" clearable placeholder="单号/备注" style="width: 160px" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="search">查询</el-button>
          <el-button @click="reset">重置</el-button>
        </el-form-item>
      </el-form>

      <el-table v-loading="loading" :data="rows" border stripe style="width: 100%">
        <el-table-column prop="expenseNo" label="费用单号" width="180" />
        <el-table-column prop="type" label="类型" width="120">
          <template #default="{ row }: { row: Expense }">{{ typeLabelOf(row.type) }}</template>
        </el-table-column>
        <el-table-column prop="amount" label="金额" width="130">
          <template #default="{ row }: { row: Expense }">¥{{ money(row.amount) }}</template>
        </el-table-column>
        <el-table-column prop="expenseDate" label="日期" width="130" />
        <el-table-column prop="deptId" label="部门" width="140">
          <template #default="{ row }: { row: Expense }">{{ deptLabel(row.deptId) }}</template>
        </el-table-column>
        <el-table-column prop="applicantId" label="申请人" width="130">
          <template #default="{ row }: { row: Expense }">{{ applicantLabel(row.applicantId) }}</template>
        </el-table-column>
        <el-table-column prop="status" label="状态" width="100">
          <template #default="{ row }: { row: Expense }">
            <el-tag type="success">{{ row.status === 1 ? '已登记' : '停用' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="remark" label="备注" min-width="160" />
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }: { row: Expense }">
            <el-button v-perm="'fin:expense:edit'" link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button v-perm="'fin:expense:delete'" link type="danger" @click="remove(row)">删除</el-button>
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

    <el-drawer v-model="drawerVisible" :title="editing ? '修改费用' : '新增费用'" size="480px">
      <el-form ref="formRef" :model="form" :rules="rules" label-width="90px">
        <el-form-item label="类型" prop="type">
          <el-select v-model="form.type" placeholder="请选择费用类型" style="width: 100%">
            <el-option v-for="item in typeOptions" :key="item.value" :label="item.label" :value="item.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="金额" prop="amount">
          <el-input v-model="form.amount" placeholder="0.00" />
        </el-form-item>
        <el-form-item label="日期" prop="expenseDate">
          <el-date-picker v-model="form.expenseDate" type="date" value-format="YYYY-MM-DD" style="width: 100%" />
        </el-form-item>
        <el-form-item label="部门" prop="deptId">
          <el-select v-model="form.deptId" style="width: 100%">
            <el-option v-for="item in deptOptions" :key="item.id" :label="item.name" :value="item.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="申请人" prop="applicantId">
          <el-select v-model="form.applicantId" filterable style="width: 100%">
            <el-option
              v-for="item in userOptions"
              :key="item.id"
              :label="item.realName || item.username"
              :value="item.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="form.remark" type="textarea" :rows="3" maxlength="255" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="drawerVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submit">保存</el-button>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.expense-page { padding: 16px; }
.card-header { display: flex; align-items: center; justify-content: space-between; }
.summary { display: flex; gap: 12px; margin-bottom: 12px; }
.summary div { flex: 1 1 180px; padding: 10px 14px; border: 1px solid #ebeef5; border-radius: 4px; display: flex; flex-direction: column; gap: 4px; }
.summary span { font-size: 12px; color: #909399; }
.summary b { font-size: 18px; }
.filter-form { flex-wrap: wrap; gap: 4px; }
.pagination { display: flex; justify-content: flex-end; margin-top: 16px; }
</style>
