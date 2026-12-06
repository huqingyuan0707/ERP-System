<script setup lang="ts">
/**
 * I-05 库存预警页。
 * 结构：查询条件 + 预警列表 + 处理对话框 + 呆滞扫描。
 * 与后端保持一致：
 *   - 预警由系统按上下限/呆滞扫描自动派生，页面只做查询、处理与触发扫描，不直接改库存；
 *   - 处理仅写入处理人、处理时间与处理说明，重复处理由后端返回 409；
 *   - 呆滞扫描返回四项统计（扫描/新建/更新/自动关闭），弹窗展示；
 *   - 预警是租户级运营信号，不按登录人过滤数据范围，访问控制由 inv:alert:list 权限负责。
 */
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { getCategories, getGoodsList } from '@/api/goods'
import { getAlertList, handleAlert, scanStaleAlerts } from '@/api/inventoryAlert'
import { getWarehouseList } from '@/api/warehouse'
import BaseCard from '@/components/BaseCard.vue'
import type { Goods, GoodsCategory } from '@/types/goods'
import {
  ALERT_TYPE,
  ALERT_TYPE_LABEL,
  ALERT_TYPE_TAG,
  type AlertHandlePayload,
  type AlertItem,
  type AlertQuery,
  type StaleScanResult,
} from '@/types/inventoryAlert'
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
/** 时间展示：后端返回 ISO 字符串，截到秒即可，避免毫秒位过长影响列宽。 */
const formatTime = (value: string | null | undefined): string => (value ? value.slice(0, 19) : '-')

// ---------- 列表与筛选 ----------

const loading = ref(false)
const rows = ref<AlertItem[]>([])
const total = ref(0)
const query = reactive<AlertQuery>({
  page: 1,
  pageSize: 20,
  keyword: '',
  warehouseId: null,
  categoryId: null,
  goodsId: null,
  alertType: null,
  handled: null,
  startDate: null,
  endDate: null,
})
const dateRange = ref<[string, string] | null>(null)

const warehouseOptions = ref<Warehouse[]>([])
const categoryOptions = ref<GoodsCategory[]>([])
const goodsOptions = ref<Goods[]>([])

const fetchFilterOptions = async (): Promise<void> => {
  // 三个下拉数据源并行加载，任一失败由统一拦截处理，不影响其余下拉
  const [warehouseList, categoryList, goodsList] = await Promise.all([
    getWarehouseList({ page: 1, pageSize: 100, status: 1 }),
    getCategories(),
    // pageSize 上限为后端 MAX_PAGE_SIZE=100，传 200 会 422 导致下拉空载
    getGoodsList({ page: 1, pageSize: 100, status: 1 }),
  ])
  warehouseOptions.value = warehouseList.items
  categoryOptions.value = categoryList
  goodsOptions.value = goodsList.items
}

const fetchList = async (): Promise<void> => {
  loading.value = true
  try {
    query.startDate = dateRange.value?.[0] ?? null
    query.endDate = dateRange.value?.[1] ?? null
    const result = await getAlertList(query)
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
  query.categoryId = null
  query.goodsId = null
  query.alertType = null
  query.handled = null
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

const alertTypeLabel = (type: number): string => ALERT_TYPE_LABEL[type] ?? '未知'
const alertTypeTag = (type: number): 'warning' | 'danger' | 'info' =>
  ALERT_TYPE_TAG[type] ?? 'info'

// ---------- 处理预警 ----------

const handleVisible = ref(false)
const handleSubmitting = ref(false)
/** 当前待处理的预警：处理成功后用它刷新列表并定位行 */
const currentAlert = ref<AlertItem | null>(null)
const handleForm = reactive<AlertHandlePayload>({ remark: '' })

const openHandle = (row: AlertItem): void => {
  currentAlert.value = row
  handleForm.remark = ''
  handleVisible.value = true
}

const submitHandle = async (): Promise<void> => {
  if (!currentAlert.value) return
  handleSubmitting.value = true
  try {
    await handleAlert(currentAlert.value.id, { remark: handleForm.remark || null })
    ElMessage.success('预警已处理')
    handleVisible.value = false
    await fetchList()
  } catch {
    // 统一拦截（重复处理由后端返回 409 并提示）
  } finally {
    handleSubmitting.value = false
  }
}

// ---------- 呆滞扫描 ----------

const scanning = ref(false)
const scanResult = ref<StaleScanResult | null>(null)
const scanResultVisible = ref(false)

const handleScan = async (): Promise<void> => {
  try {
    await ElMessageBox.confirm(
      '将按呆滞天数阈值扫描全部库存：新建呆滞预警、更新已有预警并自动关闭条件消失的预警，是否继续？',
      '扫描呆滞库存',
      { type: 'warning' },
    )
  } catch {
    return
  }
  scanning.value = true
  try {
    scanResult.value = await scanStaleAlerts()
    scanResultVisible.value = true
    await fetchList()
  } catch {
    // 统一拦截
  } finally {
    scanning.value = false
  }
}

onMounted(async () => {
  try {
    await fetchFilterOptions()
  } catch {
    // 统一拦截
  }
  await fetchList()
})
</script>

<template>
  <div class="alert-page">
    <!-- 查询条件 -->
    <BaseCard title="查询条件" subtitle="按关键字、仓库、分类、类型与处理状态筛选库存预警">
      <el-form :inline="true" class="filter-form" @submit.prevent="handleSearch">
        <el-form-item label="关键字">
          <el-input v-model="query.keyword" clearable placeholder="商品编码/名称" style="width: 170px" />
        </el-form-item>
        <el-form-item label="仓库">
          <el-select v-model="query.warehouseId" clearable filterable placeholder="全部" style="width: 150px">
            <el-option v-for="w in warehouseOptions" :key="w.id" :label="w.name" :value="w.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="分类">
          <el-select v-model="query.categoryId" clearable filterable placeholder="全部" style="width: 150px">
            <el-option v-for="c in categoryOptions" :key="c.id" :label="c.name" :value="c.id" />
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
        <el-form-item label="预警类型">
          <el-select v-model="query.alertType" clearable placeholder="全部" style="width: 130px">
            <el-option
              v-for="type in [ALERT_TYPE.LOW, ALERT_TYPE.HIGH, ALERT_TYPE.STALE]"
              :key="type"
              :label="ALERT_TYPE_LABEL[type]"
              :value="type"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="处理状态">
          <el-select v-model="query.handled" clearable placeholder="全部" style="width: 120px">
            <el-option label="未处理" :value="false" />
            <el-option label="已处理" :value="true" />
          </el-select>
        </el-form-item>
        <el-form-item label="触发日期">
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
          v-perm="'inv:alert:handle'"
          type="warning"
          :loading="scanning"
          @click="handleScan"
        >
          扫描呆滞库存
        </el-button>
      </template>

      <el-table :data="rows" border stripe style="width: 100%">
        <el-table-column label="预警类型" width="110">
          <template #default="{ row }: { row: AlertItem }">
            <el-tag :type="alertTypeTag(row.alertType)" size="small">
              {{ row.alertTypeName || alertTypeLabel(row.alertType) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="warehouseName" label="仓库" width="120" />
        <el-table-column prop="goodsCode" label="商品编码" width="120" />
        <el-table-column prop="goodsName" label="商品名称" min-width="140" />
        <el-table-column prop="goodsSpec" label="规格" width="110" />
        <el-table-column prop="categoryName" label="分类" width="110" />
        <el-table-column label="当前数量" width="110" align="right">
          <template #default="{ row }: { row: AlertItem }">{{ formatQty(row.currentQty) }}</template>
        </el-table-column>
        <el-table-column label="阈值" width="100" align="right">
          <template #default="{ row }: { row: AlertItem }">{{ formatQty(row.threshold) }}</template>
        </el-table-column>
        <el-table-column label="触发时间" width="160">
          <template #default="{ row }: { row: AlertItem }">{{ formatTime(row.triggerTime) }}</template>
        </el-table-column>
        <el-table-column label="处理状态" width="90">
          <template #default="{ row }: { row: AlertItem }">
            <el-tag :type="row.handled ? 'success' : 'info'" size="small">
              {{ row.handled ? '已处理' : '未处理' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="处理说明" min-width="130">
          <template #default="{ row }: { row: AlertItem }">{{ row.remark ?? '-' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }: { row: AlertItem }">
            <!-- 仅未处理的预警可操作；已处理的保留历史展示 -->
            <el-button
              v-if="!row.handled"
              v-perm="'inv:alert:handle'"
              link
              type="primary"
              @click="openHandle(row)"
            >
              处理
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

    <!-- 处理预警对话框：只写处理说明，不改库存 -->
    <el-dialog v-model="handleVisible" title="处理库存预警" width="520px">
      <el-descriptions v-if="currentAlert" :column="1" border class="handle-desc">
        <el-descriptions-item label="预警类型">{{ currentAlert.alertTypeName }}</el-descriptions-item>
        <el-descriptions-item label="仓库">{{ currentAlert.warehouseName ?? '-' }}</el-descriptions-item>
        <el-descriptions-item label="商品">
          {{ currentAlert.goodsCode }} {{ currentAlert.goodsName }}
        </el-descriptions-item>
        <el-descriptions-item label="当前数量">{{ formatQty(currentAlert.currentQty) }}</el-descriptions-item>
        <el-descriptions-item label="阈值">{{ formatQty(currentAlert.threshold) }}</el-descriptions-item>
      </el-descriptions>
      <el-form label-width="90px" class="handle-form">
        <el-form-item label="处理说明">
          <el-input
            v-model="handleForm.remark"
            type="textarea"
            :rows="3"
            maxlength="255"
            show-word-limit
            placeholder="可选，记录处理动作，如补货单号、调拨单号"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="handleVisible = false">取消</el-button>
        <el-button type="primary" :loading="handleSubmitting" @click="submitHandle">确认处理</el-button>
      </template>
    </el-dialog>

    <!-- 呆滞扫描结果：四项统计一次展示 -->
    <el-dialog v-model="scanResultVisible" title="呆滞扫描完成" width="460px">
      <el-descriptions v-if="scanResult" :column="1" border>
        <el-descriptions-item label="呆滞天数阈值">{{ scanResult.days }} 天</el-descriptions-item>
        <el-descriptions-item label="扫描库存行数">{{ scanResult.scanned }}</el-descriptions-item>
        <el-descriptions-item label="新建预警">{{ scanResult.created }}</el-descriptions-item>
        <el-descriptions-item label="更新预警">{{ scanResult.updated }}</el-descriptions-item>
        <el-descriptions-item label="自动关闭">{{ scanResult.closed }}</el-descriptions-item>
      </el-descriptions>
      <template #footer>
        <el-button type="primary" @click="scanResultVisible = false">知道了</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.alert-page {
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
.handle-desc {
  margin-bottom: 12px;
}
.handle-form {
  margin-top: 4px;
}
</style>
