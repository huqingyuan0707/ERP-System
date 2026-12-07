<script setup lang="ts">
/**
 * 实时数据流页（WebSocket 演示）。
 * 结构：状态灯 + 跳动指标卡 + 滚动事件流。
 * 页面只看不控：模拟器由后端启动即常驻自动跑，本页不提供启停按钮；
 *   - 连接生命周期交给 useLiveStream（自动重连、心跳超时、鉴权失败提示）；
 *   - 事件按新 → 旧展示，超出上限自动丢弃最旧一条，长期挂页不涨内存。
 */
import { computed, nextTick, ref, watch } from 'vue'

import BaseCard from '@/components/BaseCard.vue'
import { useLiveStream } from '@/composables/useLiveStream'
import type { LiveEvent, LiveStatus } from '@/types/live'

const { status, events, simRunning, intervalSeconds, ticks, lastTickAt, authError, reconnect } =
  useLiveStream()

// ---------- 状态灯文案与颜色 ----------

/** 状态 → 展示文案：五种连接状态一一对应。 */
const STATUS_TEXT: Record<LiveStatus, string> = {
  connecting: '连接中',
  open: '实时接收中',
  closed: '已断开，重连中',
  unauthorized: '登录已过期',
  forbidden: '无查看权限',
}

/** 状态 → 圆点颜色：绿=正常、黄=握手、灰=重连、红=鉴权失败。 */
const STATUS_COLOR: Record<LiveStatus, string> = {
  connecting: '#e6a23c',
  open: '#67c23a',
  closed: '#909399',
  unauthorized: '#f56c6c',
  forbidden: '#f56c6c',
}

const statusText = computed(() => STATUS_TEXT[status.value])
const statusColor = computed(() => STATUS_COLOR[status.value])

// ---------- 指标卡 ----------

/** 最近一轮完成时间的相对描述：如「3 秒前」，让「一直在动」肉眼可见。 */
const lastTickLabel = computed(() => {
  if (!lastTickAt.value) return '尚未执行'
  const diffSeconds = Math.max(0, Math.floor((Date.now() - new Date(lastTickAt.value).getTime()) / 1000))
  if (diffSeconds < 60) return `${diffSeconds} 秒前`
  return `${Math.floor(diffSeconds / 60)} 分钟前`
})

// ---------- 事件流展示 ----------

/** 事件 → 标签类型：用于给左侧色条与类型徽标着色。 */
const eventTag = (event: LiveEvent): 'success' | 'primary' | 'warning' | 'info' => {
  if (event.type === 'sim.skipped') return 'warning' // 跳过用黄色提示
  if (event.type === 'stock.changed' || event.type === 'finance.updated') return 'success' // 库存/财务变动用绿色
  if (event.type === 'document.created') return 'primary' // 新单据用主题色
  return 'info' // 审核/确认等后续动作用灰色
}

/** 事件时间展示：ISO 截取到时分秒，去掉冗长的毫秒与时区后缀。 */
const formatAt = (at: string): string => at.slice(11, 19)

/** 事件类型中文名：让事件流不出现英文枚举。 */
const typeLabel = (type: string): string => {
  const labels: Record<string, string> = {
    'document.created': '单据创建',
    'document.audited': '单据审核',
    'document.confirmed': '单据确认',
    'stock.changed': '库存变动',
    'finance.updated': '财务更新',
    'sim.skipped': '模拟跳过',
  }
  return labels[type] ?? type
}

// 新事件到达时把列表滚回顶部（列表新 → 旧，顶部即最新）
const streamRef = ref<HTMLElement | null>(null)
watch(
  () => events.value.length,
  async () => {
    await nextTick()
    streamRef.value?.scrollTo({ top: 0 })
  },
)

// ---------- 重连按钮（仅鉴权失败时给一个显式重试入口） ----------

const handleReconnect = (): void => {
  reconnect() // 重新走一次连接流程（token 已由页面刷新恢复时生效）
}
</script>

<template>
  <div class="live-page">
    <!-- 连接状态 + 模拟器指标 -->
    <BaseCard
      title="实时数据流"
      subtitle="后端模拟器自动执行真实业务操作并经 WebSocket 广播，本页只读展示，无需任何输入"
    >
      <template #extra>
        <el-button
          v-if="status === 'unauthorized' || status === 'forbidden'"
          type="primary"
          @click="handleReconnect"
        >
          重试连接
        </el-button>
      </template>

      <div class="live-metrics">
        <!-- 连接状态灯 -->
        <div class="metric-card">
          <span class="metric-label">连接状态</span>
          <span class="status-dot" :style="{ backgroundColor: statusColor }" />
          <span class="metric-value" :style="{ color: statusColor }">{{ statusText }}</span>
        </div>
        <!-- 模拟器运行状态 -->
        <div class="metric-card">
          <span class="metric-label">模拟器</span>
          <span class="metric-value" :class="{ 'metric-value--pulse': simRunning }">
            {{ simRunning ? '运行中' : '未运行' }}
          </span>
        </div>
        <!-- 累计轮次：数值跳动说明数据在持续产生 -->
        <div class="metric-card">
          <span class="metric-label">累计轮次</span>
          <span class="metric-value metric-value--num">{{ ticks }}</span>
        </div>
        <!-- 每轮间隔 -->
        <div class="metric-card">
          <span class="metric-label">执行间隔</span>
          <span class="metric-value metric-value--num">{{ intervalSeconds }}s</span>
        </div>
        <!-- 最近一轮时间：相对时间持续变化，直观看到「一直在动」 -->
        <div class="metric-card">
          <span class="metric-label">最近执行</span>
          <span class="metric-value">{{ lastTickLabel }}</span>
        </div>
      </div>

      <!-- 鉴权失败时给出可读原因 -->
      <el-alert
        v-if="authError"
        :title="authError"
        type="error"
        :closable="false"
        show-icon
        class="live-auth-error"
      />
    </BaseCard>

    <!-- 滚动事件流 -->
    <BaseCard
      title="事件流"
      subtitle="按时间倒序滚动展示单据、库存与财务变动；新事件自动插入顶部"
      body-padding="0"
      class="stream-card"
    >
      <template #extra>
        <span class="stream-count">共 {{ events.length }} 条</span>
      </template>

      <div ref="streamRef" class="event-stream">
        <!-- 空态：连接尚未收到任何事件 -->
        <el-empty
          v-if="events.length === 0"
          :description="status === 'open' ? '等待模拟器产出事件…' : '连接建立后将自动展示事件'"
          class="stream-empty"
        />
        <div v-for="(event, index) in events" :key="`${event.at}-${index}`" class="event-row">
          <!-- 左侧色条：按事件类型着色，扫一眼即可分辨事件种类 -->
          <span class="event-bar" :class="`event-bar--${eventTag(event)}`" />
          <span class="event-time">{{ formatAt(event.at) }}</span>
          <el-tag :type="eventTag(event)" size="small" disable-transitions>
            {{ typeLabel(event.type) }}
          </el-tag>
          <!-- 文案由后端拼好（含单号、数量、金额），前端只负责展示 -->
          <span class="event-text">{{ event.data.text ?? event.type }}</span>
        </div>
      </div>
    </BaseCard>
  </div>
</template>

<style scoped>
.live-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* 指标卡横排：窄屏自动换行 */
.live-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}

.metric-card {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 180px;
  padding: 12px 16px;
  background: #f7f8fa;
  border-radius: 8px;
}

.metric-label {
  font-size: 13px;
  color: #909399;
}

.metric-value {
  font-size: 15px;
  font-weight: 600;
  color: #303133;
}

.metric-value--num {
  font-variant-numeric: tabular-nums; /* 数字等宽，跳动时不抖动布局 */
}

/* 运行中时轻微呼吸，强调数据在持续产生 */
.metric-value--pulse {
  animation: live-pulse 1.6s ease-in-out infinite;
}

@keyframes live-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.45;
  }
}

/* 连接状态圆点 */
.status-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
}

.live-auth-error {
  margin-top: 12px;
}

.stream-card {
  /* 事件流卡片固定高度，内部滚动，页面整体不出双层滚动条 */
  min-height: 420px;
}

.stream-count {
  font-size: 13px;
  color: #909399;
}

.event-stream {
  max-height: 560px;
  overflow-y: auto;
  padding: 8px 0;
}

.stream-empty {
  padding: 48px 0;
}

.event-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 20px;
  border-bottom: 1px solid #f2f2f5;
}

.event-row:last-child {
  border-bottom: none;
}

/* 悬停轻微高亮，帮助视线跟踪行 */
.event-row:hover {
  background: #f7f8fa;
}

.event-bar {
  flex-shrink: 0;
  width: 3px;
  height: 18px;
  border-radius: 2px;
}

.event-bar--success {
  background: #67c23a;
}

.event-bar--primary {
  background: #409eff;
}

.event-bar--warning {
  background: #e6a23c;
}

.event-bar--info {
  background: #909399;
}

.event-time {
  flex-shrink: 0;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: #909399;
}

.event-text {
  font-size: 13px;
  color: #303133;
  /* 长文案截断，悬停看全量 */
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.event-text:hover {
  white-space: normal;
  word-break: break-all;
}
</style>
