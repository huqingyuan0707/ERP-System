import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useUserStore } from './user'

vi.mock('@/api/auth', () => ({
  login: vi.fn(),
  logout: vi.fn(),
  getCurrentUser: vi.fn(),
}))

import { login as loginApi, logout as logoutApi, getCurrentUser } from '@/api/auth'

describe('user store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    sessionStorage.clear()
    vi.clearAllMocks()
  })

  describe('hasPerm', () => {
    it('returns true when permissions include wildcard *', () => {
      const store = useUserStore()
      store.permissions = ['*']
      expect(store.hasPerm('any:permission')).toBe(true)
    })

    it('returns true when permissions include the exact code', () => {
      const store = useUserStore()
      store.permissions = ['goods:create', 'goods:delete']
      expect(store.hasPerm('goods:create')).toBe(true)
      expect(store.hasPerm('goods:delete')).toBe(true)
    })

    it('returns false when permissions do not include the code', () => {
      const store = useUserStore()
      store.permissions = ['goods:create']
      expect(store.hasPerm('goods:delete')).toBe(false)
    })

    it('returns false when permissions are empty', () => {
      const store = useUserStore()
      store.permissions = []
      expect(store.hasPerm('any:permission')).toBe(false)
    })
  })

  describe('login', () => {
    it('sets token, csrf, and tenant id from login response', async () => {
      vi.mocked(loginApi).mockResolvedValue({
        accessToken: 'test-token',
        csrfToken: 'test-csrf',
        tenantId: 1,
        tokenType: 'bearer',
        expiresIn: 7200,
      })

      const store = useUserStore()
      await store.login({ username: 'admin', password: 'admin123' })

      expect(store.token).toBe('test-token')
      expect(store.tenantId).toBe(1)
      expect(loginApi).toHaveBeenCalledWith({ username: 'admin', password: 'admin123' })
    })
  })

  describe('logout', () => {
    it('clears all state even when API call fails', async () => {
      vi.mocked(logoutApi).mockRejectedValue(new Error('401'))
      const store = useUserStore()
      store.token = 'old-token'
      store.user = { id: 1, username: 'admin' } as any
      store.permissions = ['goods:create']
      store.roles = ['admin']
      store.menus = [] as any

      await store.logout()

      expect(store.token).toBe('')
      expect(store.user).toBeNull()
      expect(store.permissions).toEqual([])
      expect(store.roles).toEqual([])
      expect(store.menus).toEqual([])
    })
  })

  describe('fetchUser', () => {
    it('sets user, permissions, roles, and menus from API response', async () => {
      vi.mocked(getCurrentUser).mockResolvedValue({
        id: 1,
        username: 'admin',
        tenantId: 1,
        permissions: ['goods:create', 'goods:delete'],
        roles: ['admin'],
        menus: [{ path: '/dashboard', title: '看板' }],
      } as any)

      const store = useUserStore()
      const me = await store.fetchUser()

      expect(me.id).toBe(1)
      expect(store.user?.username).toBe('admin')
      expect(store.permissions).toEqual(['goods:create', 'goods:delete'])
      expect(store.roles).toEqual(['admin'])
      expect(store.menus).toHaveLength(1)
    })
  })
})
