import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { clearToken, getCsrfToken, getTenantId, getToken, setCsrfToken, setToken } from './request'

describe('request utils - token management', () => {
  beforeEach(() => {
    sessionStorage.clear()
    document.cookie = ''
  })

  afterEach(() => {
    sessionStorage.clear()
    document.cookie = ''
  })

  describe('getToken / setToken / clearToken', () => {
    it('returns empty string when no token is stored', () => {
      expect(getToken()).toBe('')
    })

    it('stores and retrieves a token', () => {
      setToken('abc123')
      expect(getToken()).toBe('abc123')
    })

    it('clears token and csrf token', () => {
      setToken('abc123')
      setCsrfToken('csrf456')
      clearToken()
      expect(getToken()).toBe('')
      expect(getCsrfToken()).toBe('')
    })
  })

  describe('getCsrfToken / setCsrfToken', () => {
    it('returns empty string when no csrf token is stored', () => {
      expect(getCsrfToken()).toBe('')
    })

    it('stores and retrieves a csrf token in sessionStorage', () => {
      setCsrfToken('csrf-token-123')
      expect(getCsrfToken()).toBe('csrf-token-123')
    })

    it('removes csrf token when set to empty string', () => {
      setCsrfToken('csrf-token-123')
      setCsrfToken('')
      expect(getCsrfToken()).toBe('')
    })

    it('reads csrf token from cookie as fallback', () => {
      document.cookie = 'erp_csrf_token=fallback-csrf; path=/'
      // sessionStorage has no csrf, so it falls back to cookie
      expect(getCsrfToken()).toBe('fallback-csrf')
    })
  })

  describe('getTenantId', () => {
    it('returns null when no tenant id is stored', () => {
      expect(getTenantId()).toBeNull()
    })

    it('returns the stored tenant id', () => {
      sessionStorage.setItem('erp_tenant_id', '42')
      expect(getTenantId()).toBe('42')
    })
  })
})
