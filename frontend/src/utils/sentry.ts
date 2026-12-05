/**
 * Sentry 前端监控接入：捕获 Vue 运行时异常、接口错误与白屏，并在上报前统一做敏感数据脱敏。
 *
 * 设计约定：
 * 1. 未配置 DSN 时静默跳过：生产环境没有接入 Sentry 属于正常情况，不打任何错误日志。
 * 2. 只上报定位问题必需的信息（用户 ID、路由、版本），绝不携带手机号、身份证、密码、令牌等敏感数据。
 * 3. 接口错误只上报 5xx 与网络错误；401/403/404 等 4xx 属于正常业务分支，上报只会制造噪音。
 * 4. 脱敏、判定等纯逻辑单独导出，Vitest 不依赖浏览器也能直接单测。
 */

import type { App, ComponentPublicInstance } from 'vue'
import type { Router } from 'vue-router'

import * as Sentry from '@sentry/vue'
import type { Event } from '@sentry/vue'
import { isAxiosError, type AxiosError, type AxiosInstance } from 'axios'

/** 构建期注入的应用版本（由 vite.config.ts 从 package.json 注入），未注入时为 undefined。 */
declare const __APP_VERSION__: string | undefined

/** 敏感字段关键词（子串匹配）：键名规范化后包含任一关键词，就认为该字段不能上报。 */
const SENSITIVE_KEY_WORDS: readonly string[] = [
  'password',
  'passwd',
  'token',
  'secret',
  'credential',
  'authorization',
  'cookie',
  'csrf',
  'sessionid',
  'idcard',
  'idno',
  'phone',
  'mobile',
  'email',
  'bankcard',
]

/** 敏感字段精确词（完全匹配才命中）：'tel' 这类短词做子串匹配会误伤 'template' 等正常字段。 */
const SENSITIVE_EXACT_KEYS: ReadonlySet<string> = new Set(['tel', 'pwd'])

/** 脱敏递归的最大深度：异常数据结构可能很深，限制层数避免把调用栈打爆。 */
const MAX_SCRUB_DEPTH = 6
const URL_FIELDS = new Set([
  'url', 'urlfull', 'urlpath', 'httpurl', 'httptarget', 'requesturl',
  'path', 'href', 'from', 'to', 'referer', 'referrer',
])
const PRIVATE_URL_FIELDS = new Set([
  'query', 'querystring', 'urlquery', 'search', 'fragment', 'urlfragment',
])

/** 规范化键名：转小写并去掉下划线、连字符，让 accessToken / access_token / ACCESS-TOKEN 命中同一规则。 */
const normalizeKey = (key: string): string => key.toLowerCase().replace(/[^a-z0-9]/g, '')

/** 判断键名是否敏感：命中精确词或包含关键词即返回 true。 */
export const isSensitiveKey = (key: string): boolean => {
  // 先规范化键名，避免大小写与分隔符差异导致漏判
  const normalized = normalizeKey(key)
  // 空键名没有意义，直接当作不敏感
  if (!normalized) return false
  // 精确词命中：短词必须完全相同才算敏感
  if (SENSITIVE_EXACT_KEYS.has(normalized)) return true
  // 关键词命中：规范化后的键名只要包含关键词就判定为敏感
  return SENSITIVE_KEY_WORDS.some((word) => normalized.includes(word))
}

/**
 * 递归剔除对象/数组中的敏感字段：返回新结构，不修改入参。
 * 命中敏感键名的字段直接丢弃，其余值继续递归清洗。
 */
export const scrubSensitiveData = <T>(value: T, depth = 0): T => {
  // 超出深度的内容直接丢弃，不能把未经检查的子树发给 Sentry。
  if (depth > MAX_SCRUB_DEPTH) return undefined as T
  // 数组逐项清洗，元素本身不含键名，由上一层对象负责按键名判断
  if (Array.isArray(value)) {
    return value.map((item) => scrubSensitiveData(item, depth + 1)) as T
  }
  // 普通对象按键名清洗：敏感键丢弃，其余值继续递归
  if (value !== null && typeof value === 'object') {
    // 这里把对象收窄成字典类型，才能安全地逐键遍历（值都是 unknown，不涉及 any）
    const source = value as Record<string, unknown>
    // 清洗结果：只保留非敏感键
    const result: Record<string, unknown> = {}
    for (const [key, item] of Object.entries(source)) {
      // 敏感键名直接跳过，不写进上报内容
      const normalized = normalizeKey(key)
      if (isSensitiveKey(key) || PRIVATE_URL_FIELDS.has(normalized)) continue
      const clean = URL_FIELDS.has(normalized) && typeof item === 'string'
        ? stripUrlQuery(item)
        : scrubSensitiveData(item, depth + 1)
      if (clean !== undefined) result[key] = clean
    }
    return result as T
  }
  // 字符串、数字、布尔、null 等基础类型没有键名，无需清洗
  return value
}

/** 清洗请求头：移除 Authorization / Cookie / X-Access-Token 等敏感头，只保留可安全上报的键值。 */
export const scrubRequestHeaders = (headers: Record<string, unknown> | undefined): Record<string, string> => {
  // 清洗结果：键名安全、值可直接上报
  const result: Record<string, string> = {}
  // 没有请求头时返回空对象
  if (!headers) return result
  for (const [key, value] of Object.entries(headers)) {
    // 敏感请求头（令牌、Cookie 等）一律不上报
    if (isSensitiveKey(key)) continue
    // 字符串直接保留
    if (typeof value === 'string') {
      result[key] = URL_FIELDS.has(normalizeKey(key)) ? stripUrlQuery(value) : value
      continue
    }
    // 其他类型转成字符串再上报，null 与 undefined 直接忽略
    if (value !== undefined && value !== null) result[key] = String(value)
  }
  return result
}

/** 去掉查询、片段及 URL 认证信息。 */
export const stripUrlQuery = (url: string): string => {
  return (url.split(/[?#]/, 1)[0] ?? '').replace(/(^|\s)((?:[a-z][a-z\d+.-]*:)?\/\/)[^/\s]*@/i, '$1$2')
}

/** 一次请求失败的判定信息：状态码 + 是否属于请求错误。 */
export interface HttpFailure {
  /** HTTP 状态码；断网、超时等拿不到响应时为 undefined。 */
  status?: number
  /** 是否是请求错误；false 表示后端 code != 0 这类业务异常。 */
  isRequestError: boolean
}

/**
 * 判断一次请求失败是否需要上报：
 * - 有响应且状态码 >= 500：服务端故障，必须上报；
 * - 有响应且是 4xx：权限不足、参数错误等正常业务分支，不上报；
 * - 没有响应（断网、超时）：属于可用性问题，需要上报；
 * - 不是请求错误（例如后端 code != 0 抛出的业务异常）：属于正常业务提示，不上报。
 */
export const shouldReportHttpError = (failure: HttpFailure): boolean => {
  // 业务异常（不是请求错误）不上报
  if (!failure.isRequestError) return false
  // 拿不到状态码说明是网络错误或超时，属于可用性问题
  if (failure.status === undefined) return true
  // 只有 5xx 才算服务端故障
  return failure.status >= 500
}

/** 拼装 Sentry 的 user 上下文：只保留用户 ID，取不到就返回 undefined（不编造数据）。 */
export const buildUserContext = (userId: number | string | null | undefined): { id: string } | undefined => {
  // 没有用户 ID 时不设置用户上下文
  if (userId === null || userId === undefined) return undefined
  // 统一转成字符串，去掉首尾空格
  const id = String(userId).trim()
  // 空字符串同样视为没有用户
  return id ? { id } : undefined
}

/** 计算 release（版本号）：优先取环境变量 VITE_APP_VERSION，没有就退回构建期注入的 package.json 版本。 */
export const resolveRelease = (envVersion: string | undefined, buildVersion: string | undefined): string => {
  // 环境变量里配了版本号就用它
  const fromEnv = envVersion?.trim()
  if (fromEnv) return fromEnv
  // 否则用构建期注入的 package.json 版本号
  return buildVersion?.trim() ?? ''
}

/**
 * 清洗上报事件：去掉敏感请求头、请求体与查询串里的敏感字段，user 只保留 ID。
 * 用泛型保留传入事件的具体类型（错误事件与性能事件结构不同），调用处无需再做类型断言。
 */
export const scrubEvent = <T extends Event>(event: T): T => {
  // 请求信息：清敏感头、去查询串、清请求体
  if (event.request) {
    event.request.headers = scrubRequestHeaders(event.request.headers)
    event.request.url = event.request.url ? stripUrlQuery(event.request.url) : event.request.url
    // SDK 可以把请求体和查询串作为原始字符串提供，字段名过滤对此无效。
    delete event.request.query_string
    delete event.request.data
    delete event.request.cookies
  }
  // 用户信息：只保留 ID，邮箱、IP 等一律不带
  if (event.user) {
    event.user = event.user.id ? { id: event.user.id } : {}
  }
  // 附加信息、上下文、面包屑都可能带业务字段，统一按敏感键名清洗
  event.extra = scrubSensitiveData(event.extra)
  event.contexts = scrubSensitiveData(event.contexts)
  event.breadcrumbs = event.breadcrumbs?.filter((crumb) => crumb.category !== 'console').map(
    ({ message: _message, ...crumb }) => scrubSensitiveData(crumb),
  )
  if (event.transaction) event.transaction = stripUrlQuery(event.transaction)
  if (event.spans) event.spans = event.spans.map(scrubSpan)
  return event
}

const scrubSpan = <T extends { data?: Record<string, unknown>; description?: string }>(span: T): T => {
  if (span.data) span.data = scrubSensitiveData(span.data)
  if (span.description) span.description = stripUrlQuery(span.description)
  return span
}

/**
 * 把 Axios 错误转换成可安全上报的普通 Error。
 * 原始错误对象挂着 config（含请求体与 Authorization 头）和 response（含响应体），
 * 直接上报会把这些业务数据带出去，所以这里只保留请求方法、接口路径和状态码。
 */
export const toSafeApiError = (error: AxiosError): Error => {
  // 请求配置里取方法、基础路径与接口路径
  const config = error.config
  // 响应状态码，网络错误时没有响应
  const status = error.response?.status
  // 请求方法统一转成大写
  const method = (config?.method ?? 'unknown').toUpperCase()
  // 接口路径去掉 query，避免参数里的敏感值泄漏
  const url = stripUrlQuery(`${config?.baseURL ?? ''}${config?.url ?? ''}`)
  return new Error(`接口异常 ${method} ${url} 状态码=${status ?? '无响应'}`)
}

/** Sentry 是否已经初始化：防止 HMR 或重复调用造成多次初始化、重复上报。 */
let sentryInitialized = false

/** 当前路由路径：路由变化时更新，保证每条错误都能看出是哪个页面。 */
let currentRoutePath = ''

/** 当前用户 ID：只用于定位是哪个账号遇到问题，不上报用户名、手机号等。 */
let currentUserId: number | string | null = null

/** 读取环境变量字符串：Vite 的 ImportMetaEnv 只有字符串索引签名，这里统一收敛成 string | undefined。 */
const readEnvString = (value: unknown): string | undefined =>
  // 只有非空字符串才算有效环境变量
  typeof value === 'string' && value.trim() ? value.trim() : undefined

/** 读取构建期注入的版本号：测试环境或未注入时返回空串。 */
const readBuildVersion = (): string => {
  // 用 typeof 判断，变量不存在时也不会抛 ReferenceError
  if (typeof __APP_VERSION__ === 'undefined') return ''
  return __APP_VERSION__ ?? ''
}

/** 上报一个异常：统一补充路由、版本、用户 ID 上下文。 */
const captureError = (error: unknown, source: string): void => {
  // withScope 让上下文只作用于这一条上报，不会污染后续事件
  Sentry.withScope((scope) => {
    // 标记错误来源，方便区分是 Vue、接口还是浏览器全局异常
    scope.setTag('error.source', source)
    // 带上当前页面路径
    if (currentRoutePath) scope.setContext('route', { path: currentRoutePath })
    // 带上用户 ID（取不到就不带）
    const user = buildUserContext(currentUserId)
    if (user) scope.setUser(user)
    Sentry.captureException(error)
  })
}

/** 更新路由上下文：每条错误都要带上出错的页面路径，方便定位。 */
const updateRouteContext = (router: Router): void => {
  const route = router.currentRoute.value
  // 使用 Vue Router 路由模板，不携带动态 ID、查询参数或片段。
  currentRoutePath = route.matched[route.matched.length - 1]?.path ?? route.path
  // 写入 Sentry 上下文，页面刷新后依然能看到出错位置
  Sentry.setContext('route', {
    path: currentRoutePath,
    name: String(route.name ?? ''),
  })
}

/**
 * 设置当前用户 ID：Sentry 只用来定位是哪个账号遇到的问题，不上报用户名、手机号等信息。
 */
export const setSentryUser = (userId: number | string | null | undefined): void => {
  // 记录用户 ID，后续上报时带上
  currentUserId = userId ?? null
  // 生成用户上下文，取不到就清空
  const user = buildUserContext(currentUserId)
  Sentry.setUser(user ?? null)
}

/**
 * 安装全局兜底监听：Vue 组件异常、浏览器未捕获异常、未处理的 Promise 拒绝。
 * Vue 渲染期崩溃正是「白屏」的主要来源，这里统一交给 Sentry 上报。
 */
const installGlobalHandlers = (app: App): void => {
  // 组件里自己写过的 errorHandler 要保留，避免破坏现有业务逻辑
  const previousHandler = app.config.errorHandler
  app.config.errorHandler = (
    error: unknown,
    instance: ComponentPublicInstance | null,
    info: string,
  ): void => {
    // 上报组件异常，标注是哪个生命周期钩子抛的
    captureError(error, `vue:${info}`)
    // 原有处理逻辑继续执行
    if (typeof previousHandler === 'function') previousHandler(error, instance, info)
  }
  // 浏览器未捕获异常：脚本级崩溃、渲染白屏
  window.addEventListener('error', (event: ErrorEvent) => {
    // event.error 是原始异常，没有时退化成错误描述
    captureError(event.error ?? event.message, 'window.onerror')
  })
  // 未处理的 Promise 拒绝：接口调用漏写 catch 时兜底
  window.addEventListener('unhandledrejection', (event: PromiseRejectionEvent) => {
    captureError(event.reason, 'window.unhandledrejection')
  })
}

/**
 * 给 Axios 实例挂一个只上报 5xx 与网络错误的响应拦截器。
 * 401/403/404 等 4xx 属于正常业务分支（权限不足、参数错误、路由未命中），不上报以免噪音淹没真实问题。
 */
export const installAxiosErrorReporter = (instance: AxiosInstance): void => {
  instance.interceptors.response.use(
    // 成功响应不需要处理
    undefined,
    // 失败响应在这里判断是否需要上报
    (error: unknown) => {
      // 只有真正的 Axios 请求错误才判断状态码；业务异常（后端 code != 0）不上报
      if (isAxiosError(error)) {
        // 记录状态码：断网、超时没有响应，状态码为 undefined
        const failure: HttpFailure = { status: error.response?.status, isRequestError: true }
        if (shouldReportHttpError(failure)) {
          captureError(toSafeApiError(error), 'api')
        }
      }
      // 原样继续 reject，不能吞掉异常
      return Promise.reject(error)
    },
  )
}

/**
 * 初始化 Sentry：捕获 Vue 异常、接口错误与白屏，并附带用户 ID / 路由 / 版本上下文。
 * 未配置 DSN 时直接返回 false（不初始化、不打日志），因为生产环境未接入监控属于正常情况。
 *
 * @param app Vue 应用实例，必须在 mount 之前调用，Vue 集成才能接管组件异常
 * @param router 路由实例，用于生成路由上下文与性能追踪
 * @param getUserId 取当前用户 ID 的回调，取不到就不上报用户信息
 */
export const initSentry = (
  app: App,
  router: Router,
  getUserId?: () => number | string | null | undefined,
): boolean => {
  // DSN 没配就直接退出：生产未接入监控是正常情况，不打任何错误日志
  const dsn = readEnvString(import.meta.env.VITE_SENTRY_DSN)
  if (!dsn) return false
  // 已经初始化过就不重复初始化，避免 HMR 时重复上报
  if (sentryInitialized) return true

  // release：环境变量优先，否则用构建期注入的 package.json 版本
  const release = resolveRelease(
    readEnvString(import.meta.env.VITE_APP_VERSION),
    readBuildVersion(),
  )
  // environment：取 Vite 的模式（development / production）
  const environment = readEnvString(import.meta.env.MODE) ?? import.meta.env.MODE

  Sentry.init({
    // 上报目标地址
    dsn,
    // 版本号：便于按版本筛选问题
    release: release || undefined,
    // 运行环境
    environment,
    // 不上报 IP、用户邮箱等个人信息：SDK v9 起已移除 sendDefaultPii 开关，默认就不采集，
    // 这里额外把 user 收敛成只剩 ID（见 scrubEvent），保证只有我们自己设置的字段会被上报

    // 仅开发环境开 debug，生产环境保持安静，也不会打印 DSN
    debug: import.meta.env.DEV,
    // 生产按 10% 采样上报性能数据，开发环境全量，方便本地排查
    tracesSampleRate: import.meta.env.PROD ? 0.1 : 1,
    integrations: (defaults) => {
      // 去掉 Sentry 自带的全局异常监听：改用我们自己的监听器补上下文，避免同一错误被上报两次
      const withoutGlobalHandlers = defaults.filter(
        (integration) => integration.name !== 'GlobalHandlers',
      )
      // 用带 app 的 Vue 集成替换默认集成：不采集组件 props（隐私），并关闭其内置 errorHandler（统一由我们兜底上报）
      const withVue = withoutGlobalHandlers.map((integration) =>
        integration.name === 'Vue'
          ? Sentry.vueIntegration({ app, attachProps: false, attachErrorHandler: false })
          : integration,
      )
      // 打开浏览器性能追踪，路由切换耗时也能量化
      return [...withVue, Sentry.browserTracingIntegration({ router })]
    },
    // 上报前统一脱敏：敏感请求头、请求体、查询串里的敏感字段全部剔除
    beforeSend: (event) => scrubEvent(event),
    // 性能事件同样要脱敏，避免 span 里带出敏感参数
    beforeSendTransaction: (event) => scrubEvent(event),
    beforeSendSpan: (span) => {
      span.name = stripUrlQuery(span.name)
      span.attributes = scrubSensitiveData(span.attributes)
      span.links = scrubSensitiveData(span.links)
      return span
    },
  })

  // 标记已初始化
  sentryInitialized = true
  // 安装全局兜底监听（Vue 异常、window.onerror、未处理 Promise 拒绝）
  installGlobalHandlers(app)
  // 先记录一次当前路由
  updateRouteContext(router)
  // 路由切换后刷新上下文与用户 ID
  router.afterEach(() => {
    updateRouteContext(router)
    setSentryUser(getUserId?.() ?? null)
  })
  return true
}
