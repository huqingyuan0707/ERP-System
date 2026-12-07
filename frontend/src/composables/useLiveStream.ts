/** 实时数据流组合式函数：连接 /ws/live，收事件、断线退避重连、心跳超时与鉴权失败处理。

页面只看不控（后端启动即常驻自动跑），本函数不提供启停接口，只负责连接生命周期。
*/

import { onBeforeUnmount, ref } from 'vue'
import { ElMessage } from 'element-plus'

import type { LiveConnectedData, LiveEvent, LiveStatus } from '@/types/live'
import { getToken } from '@/utils/request'

/** 心跳超时阈值（毫秒）：后端每 30s 一发，超过两倍多未收到即判定连接已死并重连。 */
const HEARTBEAT_TIMEOUT_MS = 70000
/** 重连退避基数（毫秒）：第 n 次重连等待 base * 2^n，封顶 MAX。 */
const RECONNECT_BASE_MS = 1000
const RECONNECT_MAX_MS = 30000
/** 页面事件列表保留条数：超出丢最旧，防止长期挂页内存无限涨。 */
const MAX_EVENTS = 200

/** 连接选项：不同页面对自动连接与错误提示的要求不同。 */
export interface LiveStreamOptions {
  /** 挂载即自动连接，默认 true；调用方需先自检权限时传 false 手动连。 */
  autoConnect?: boolean
  /** 鉴权失败是否弹 ElMessage，默认 true；看板等静默增强场景传 false 避免打扰。 */
  silent?: boolean
}

export const useLiveStream = (options: LiveStreamOptions = {}) => {
  // 解构选项并给默认值：调用方不传时按「自动连接 + 弹错误提示」工作
  const { autoConnect = true, silent = false } = options
  /** 连接状态，驱动页面状态灯。 */
  const status = ref<LiveStatus>('closed')
  /** 业务事件列表（新 → 旧），页面滚动展示。 */
  const events = ref<LiveEvent[]>([])
  /** 模拟器运行状态（connected 首帧带回）。 */
  const simRunning = ref(false)
  /** 模拟器每轮间隔（秒）。 */
  const intervalSeconds = ref(0)
  /** 累计轮次，页面跳动指标用。 */
  const ticks = ref(0)
  /** 最近一轮完成时间（ISO），页面相对时间用。 */
  const lastTickAt = ref<string | null>(null)
  /** 鉴权失败提示语（4401/4403 时给出可读原因）。 */
  const authError = ref('')

  let socket: WebSocket | null = null // 当前连接实例
  let reconnectTimer: number | null = null // 退避重连定时器句柄
  let heartbeatTimer: number | null = null // 心跳超时定时器句柄
  let reconnectAttempts = 0 // 连续失败次数，用于指数退避
  let closedByUser = false // 页面卸载主动关闭标记，防止关闭后再重连

  /** 清掉重连与心跳两个定时器，避免重复触发。 */
  const clearTimers = (): void => {
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer) // 取消待执行的重连
      reconnectTimer = null // 置空，下次可安全再设
    }
    if (heartbeatTimer !== null) {
      window.clearTimeout(heartbeatTimer) // 取消上一轮心跳看门狗
      heartbeatTimer = null // 置空，收到帧后会重设
    }
  }

  /** 每收到一帧就重置心跳看门狗：超时未收到任何帧才判定连接死了。 */
  const armHeartbeatWatch = (): void => {
    if (heartbeatTimer !== null) {
      window.clearTimeout(heartbeatTimer) // 先清旧的，保证计时从本帧重新开始
    }
    heartbeatTimer = window.setTimeout(() => {
      // 超时：服务端应每 30s 发心跳，70s 无帧说明连接已断，主动关闭触发重连
      socket?.close()
    }, HEARTBEAT_TIMEOUT_MS)
  }

  /** 指数退避安排下一次重连（封顶 30s），并切换状态灯。 */
  const scheduleReconnect = (): void => {
    if (closedByUser) {
      return // 页面已卸载，不再重连
    }
    status.value = 'closed' // 展示「重连中」状态
    const delay = Math.min(RECONNECT_BASE_MS * 2 ** reconnectAttempts, RECONNECT_MAX_MS)
    reconnectAttempts += 1 // 失败次数累加，下次等待翻倍
    reconnectTimer = window.setTimeout(() => {
      connect() // 到点重连
    }, delay)
  }

  /** 解析服务端帧：控制帧更新状态，业务帧插入事件列表头部。 */
  const handleMessage = (raw: string): void => {
    const frame = JSON.parse(raw) as { type: string; data: unknown }
    armHeartbeatWatch() // 任何帧都证明连接活着，重置看门狗
    if (frame.type === 'connected') {
      // 首帧：模拟器状态 + 近期事件回放，打开页面立即有内容可看
      const data = frame.data as LiveConnectedData
      simRunning.value = data.simRunning
      intervalSeconds.value = data.intervalSeconds
      ticks.value = data.ticks
      lastTickAt.value = data.lastTickAt
      // 回放按旧 → 新插入，保证最终列表仍是新 → 旧
      events.value = [...data.recentEvents].reverse().concat(events.value).slice(0, MAX_EVENTS)
      status.value = 'open' // 鉴权通过、首帧到达，视为真正可用
      reconnectAttempts = 0 // 连接成功，退避计数清零
      return
    }
    if (frame.type === 'heartbeat') {
      return // 心跳只用于维持连接与看门狗，不进事件列表
    }
    if (frame.type === 'sim.tick') {
      // 每轮结束的控制帧：刷新「累计轮次/最近执行」指标卡，同样不进事件列表
      const data = frame.data as { ticks: number; lastTickAt: string }
      ticks.value = data.ticks
      lastTickAt.value = data.lastTickAt
      return
    }
    // 业务事件：插入头部并截断，保持新 → 旧展示顺序
    events.value = [frame as unknown as LiveEvent, ...events.value].slice(0, MAX_EVENTS)
    // 部分帧会带模拟器轮次增量信息，缺省不动
  }

  /** 建立连接：带 token 查询参数（浏览器 WS 无法带 Authorization 头）。 */
  const connect = (): void => {
    if (closedByUser) {
      return // 页面已卸载
    }
    if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
      return // 已连或正在连，避免重复建连
    }
    const token = getToken()
    if (!token) {
      status.value = 'unauthorized' // 没有 token 无从谈起，等登录后页面重新挂载即可
      authError.value = '登录已过期，请重新登录'
      return
    }
    clearTimers() // 新连接前清掉旧定时器，防止上一轮看门狗误杀新连接
    status.value = 'connecting' // 握手中，状态灯转黄
    // 后端 WS 挂在 API 前缀下：http(s)://host/api/v1 → ws(s)://host/api/v1/ws/live
    const base = import.meta.env.VITE_API_BASE_URL
    const wsUrl = `${base.replace(/^http/, 'ws')}/ws/live?token=${encodeURIComponent(token)}`
    socket = new WebSocket(wsUrl)
    socket.onopen = () => {
      // 握手成功但尚未收到首帧，保持 connecting；首帧到达才转 open
      armHeartbeatWatch() // 立即启动看门狗，等首帧
    }
    socket.onmessage = (event: MessageEvent<string>) => {
      handleMessage(event.data) // 分发处理
    }
    socket.onclose = (event: CloseEvent) => {
      clearTimers() // 连接已亡，看门狗不再需要
      socket = null // 置空，允许下次 connect
      if (closedByUser) {
        status.value = 'closed' // 主动关闭：只更新状态不重连
        return
      }
      if (event.code === 4401) {
        // 后端自定义码：token 无效/过期，重连也没用，停在这里等用户重新登录
        status.value = 'unauthorized'
        authError.value = '登录已过期，请重新登录'
        if (!silent) {
          ElMessage.error(authError.value) // 静默模式只更新状态不弹窗
        }
        return
      }
      if (event.code === 4403) {
        // 后端自定义码：缺少 sys:live:list 权限，同样不重连
        status.value = 'forbidden'
        authError.value = '没有权限查看实时数据流'
        if (!silent) {
          ElMessage.error(authError.value) // 静默模式只更新状态不弹窗
        }
        return
      }
      // 网络抖动/服务端重启等常规断开：退避后自动重连
      scheduleReconnect()
    }
    socket.onerror = () => {
      // onerror 后必然紧跟 onclose，错误本身不处理，避免重复调度重连
    }
  }

  /** 主动断开（页面卸载时调用），之后不再重连。 */
  const disconnect = (): void => {
    closedByUser = true // 打上「用户主动关闭」标记
    clearTimers() // 清掉待执行的重连与看门狗
    socket?.close() // 关闭当前连接（未连接时安全跳过）
    socket = null // 引用置空
    status.value = 'closed' // 状态灯转灰
  }

  // 默认挂载即连；调用方传 autoConnect: false 时留到权限自检通过后再连
  if (autoConnect) {
    connect()
  }
  onBeforeUnmount(() => {
    disconnect()
  })

  return { status, events, simRunning, intervalSeconds, ticks, lastTickAt, authError, reconnect: connect }
}
