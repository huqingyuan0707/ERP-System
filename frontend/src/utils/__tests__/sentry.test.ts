/**
 * Sentry 接入的纯逻辑单测：脱敏、是否上报、上下文拼装与「未配置 DSN 时不初始化」。
 *
 * 说明：这里只测不依赖浏览器环境的纯函数与初始化判断，
 * 保证规则改动时能第一时间发现脱敏漏洞或上报噪音。
 */

import { describe, expect, it, vi } from 'vitest'

import {
  buildUserContext,
  initSentry,
  isSensitiveKey,
  resolveRelease,
  scrubEvent,
  scrubRequestHeaders,
  scrubSensitiveData,
  shouldReportHttpError,
  stripUrlQuery,
  toSafeApiError,
  type HttpFailure,
} from '../sentry'

describe('sentry utils - 敏感字段脱敏', () => {
  describe('isSensitiveKey', () => {
    it('识别常见敏感请求头与字段名', () => {
      expect(isSensitiveKey('Authorization')).toBe(true)
      expect(isSensitiveKey('Cookie')).toBe(true)
      expect(isSensitiveKey('Set-Cookie')).toBe(true)
      expect(isSensitiveKey('X-Access-Token')).toBe(true)
      expect(isSensitiveKey('password')).toBe(true)
      expect(isSensitiveKey('idCard')).toBe(true)
      expect(isSensitiveKey('phone')).toBe(true)
      expect(isSensitiveKey('secret')).toBe(true)
    })

    it('规范化后仍能命中驼峰与下划线写法', () => {
      expect(isSensitiveKey('accessToken')).toBe(true)
      expect(isSensitiveKey('access_token')).toBe(true)
      expect(isSensitiveKey('ACCESS-TOKEN')).toBe(true)
    })

    it('正常字段名不被误判', () => {
      expect(isSensitiveKey('name')).toBe(false)
      expect(isSensitiveKey('template')).toBe(false)
      expect(isSensitiveKey('hotelName')).toBe(false)
      expect(isSensitiveKey('')).toBe(false)
    })
  })

  describe('scrubSensitiveData', () => {
    it('删除对象里的敏感字段并保留其它字段', () => {
      const result = scrubSensitiveData({
        username: 'zhangsan',
        password: 'p@ssw0rd',
        phone: '13800000000',
        idCard: '110101199001011234',
      })
      expect(result).toEqual({ username: 'zhangsan' })
    })

    it('递归清理嵌套对象与数组', () => {
      const result = scrubSensitiveData({
        list: [{ name: 'a', token: 'x' }, { name: 'b', secret: 'y' }],
        nested: { keep: 1, authToken: 'z' },
      })
      expect(result).toEqual({ list: [{ name: 'a' }, { name: 'b' }], nested: { keep: 1 } })
    })

    it('不修改传入的原对象', () => {
      const source = { password: 'p@ssw0rd', name: 'a' }
      scrubSensitiveData(source)
      expect(source.password).toBe('p@ssw0rd')
    })
  })

  describe('scrubRequestHeaders', () => {
    it('移除令牌类请求头并保留安全请求头', () => {
      const result = scrubRequestHeaders({
        Authorization: 'Bearer abc',
        Cookie: 'erp_csrf_token=abc',
        'Set-Cookie': 'a=b',
        'X-Access-Token': 'abc',
        'Content-Type': 'application/json',
      })
      expect(result).toEqual({ 'Content-Type': 'application/json' })
    })

    it('请求头为空时返回空对象', () => {
      expect(scrubRequestHeaders(undefined)).toEqual({})
    })
  })

  describe('stripUrlQuery', () => {
    it('去掉查询串只保留接口路径', () => {
      expect(stripUrlQuery('/api/v1/base/goods?phone=13800000000&page=1')).toBe(
        '/api/v1/base/goods',
      )
    })

    it('没有查询串时原样返回', () => {
      expect(stripUrlQuery('/api/v1/base/goods')).toBe('/api/v1/base/goods')
    })

    it('移除 span 地址中的认证信息和片段', () => {
      expect(stripUrlQuery('GET https://user:secret@test.example/orders#private')).toBe(
        'GET https://test.example/orders',
      )
    })
  })
})

describe('sentry utils - 接口错误上报判定', () => {
  it('5xx 需要上报', () => {
    expect(shouldReportHttpError({ status: 500, isRequestError: true })).toBe(true)
    expect(shouldReportHttpError({ status: 503, isRequestError: true })).toBe(true)
  })

  it('4xx 属正常业务分支不上报', () => {
    expect(shouldReportHttpError({ status: 400, isRequestError: true })).toBe(false)
    expect(shouldReportHttpError({ status: 401, isRequestError: true })).toBe(false)
    expect(shouldReportHttpError({ status: 403, isRequestError: true })).toBe(false)
    expect(shouldReportHttpError({ status: 404, isRequestError: true })).toBe(false)
  })

  it('没有响应（断网、超时）需要上报', () => {
    expect(shouldReportHttpError({ status: undefined, isRequestError: true })).toBe(true)
  })

  it('业务异常不是请求错误，不上报', () => {
    const failure: HttpFailure = { status: undefined, isRequestError: false }
    expect(shouldReportHttpError(failure)).toBe(false)
  })
})

describe('sentry utils - 上下文拼装', () => {
  it('用户 ID 转成字符串', () => {
    expect(buildUserContext(12)).toEqual({ id: '12' })
    expect(buildUserContext(' 42 ')).toEqual({ id: '42' })
  })

  it('取不到用户 ID 时不编造数据', () => {
    expect(buildUserContext(null)).toBeUndefined()
    expect(buildUserContext(undefined)).toBeUndefined()
    expect(buildUserContext('  ')).toBeUndefined()
  })

  it('release 优先取环境变量，其次取构建期版本', () => {
    expect(resolveRelease('2.0.0', '1.0.0')).toBe('2.0.0')
    expect(resolveRelease(undefined, '1.0.0')).toBe('1.0.0')
    expect(resolveRelease('  ', undefined)).toBe('')
  })
})

describe('sentry utils - 事件清洗', () => {
  it('去掉敏感请求头、查询串与请求体里的敏感字段', () => {
    const event = {
      request: {
        url: '/api/v1/base/goods?phone=13800000000',
        headers: { Authorization: 'Bearer abc', 'Content-Type': 'application/json' },
        data: { name: '手机', phone: '13800000000' },
        cookies: { erp_csrf_token: 'abc' },
      },
      user: { id: '12', email: 'a@b.com' },
      extra: { password: 'p@ssw0rd', keep: 'ok' },
    }
    const result = scrubEvent(event)
    expect(result.request?.headers).toEqual({ 'Content-Type': 'application/json' })
    expect(result.request?.url).toBe('/api/v1/base/goods')
    expect(result.request?.data).toBeUndefined()
    expect(result.request?.cookies).toBeUndefined()
    expect(result.user).toEqual({ id: '12' })
    expect(result.extra).toEqual({ keep: 'ok' })
  })

  it('移除原始查询串、路由、面包屑和 span 中的测试令牌', () => {
    const url = '/orders?access_token=synthetic-n06#secret=synthetic-n06'
    const result = scrubEvent({
      request: {
        url,
        query_string: 'access_token=synthetic-n06',
        data: 'password=synthetic-n06',
        headers: { Referer: url },
      },
      contexts: { route: { path: url, name: 'orders' } },
      breadcrumbs: [
        { category: 'navigation', data: { from: '/', to: url } },
        { category: 'console', message: 'synthetic-n06' },
      ],
      transaction: url,
      spans: [
        { trace_id: 'trace', span_id: 'span', start_timestamp: 0, status: 'ok',
          description: `GET ${url}`, data: { 'url.full': url, 'url.query': 'synthetic-n06' } },
      ],
    })
    expect(JSON.stringify(result)).not.toContain('synthetic-n06')
    expect(result.contexts?.route).toEqual({ path: '/orders', name: 'orders' })
    expect(result.breadcrumbs?.[0].data?.to).toBe('/orders')
    expect(result.spans?.[0].description).toBe('GET /orders')
  })

  it('递归超限时不保留未经检查的子树', () => {
    const nested = { a: { b: { c: { d: { e: { f: { g: { h: 'synthetic-n06' } } } } } } } }
    expect(JSON.stringify(scrubSensitiveData(nested))).not.toContain('synthetic-n06')
  })

  it('Axios 错误只保留路径与状态码，不含请求体', () => {
    const error = {
      message: 'Upstream echoed password=p@ssw0rd',
      config: {
        method: 'post',
        baseURL: 'http://localhost:8000/api/v1',
        url: '/base/goods?phone=13800000000',
        data: JSON.stringify({ password: 'p@ssw0rd' }),
      },
      response: { status: 500 },
    } as unknown as Parameters<typeof toSafeApiError>[0]
    const safe = toSafeApiError(error)
    expect(safe.message).toContain('/base/goods')
    expect(safe.message).not.toContain('13800000000')
    expect(safe.message).not.toContain('p@ssw0rd')
    expect(safe.message).toContain('500')
  })
})

describe('sentry utils - 初始化', () => {
  it('没有配置 DSN 时不初始化，也不输出任何错误日志', () => {
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    const app = { config: {} } as unknown as Parameters<typeof initSentry>[0]
    const router = {
      currentRoute: { value: { fullPath: '/', name: 'Home' } },
      afterEach: () => undefined,
    } as unknown as Parameters<typeof initSentry>[1]

    expect(initSentry(app, router)).toBe(false)
    expect(errorSpy).not.toHaveBeenCalled()
    expect(warnSpy).not.toHaveBeenCalled()

    errorSpy.mockRestore()
    warnSpy.mockRestore()
  })
})
