/** 认证相关类型。 */

export interface LoginPayload {
  username: string
  password: string
}

export interface TokenResult {
  accessToken: string
  tokenType: string
  expiresIn: number
  tenantId?: number
  /** 双提交 CSRF Token，同时写入非 HttpOnly Cookie */
  csrfToken?: string | null
}

/** 动态菜单节点（/auth/me 返回，用于生成动态路由与侧边栏）。 */
export interface MenuNode {
  id: number
  name: string
  routePath: string | null
  /** 视图组件路径（相对 src/views，如 base/goods/index）。 */
  component: string | null
  icon: string | null
  children: MenuNode[]
}

export interface PasswordChangePayload {
  oldPassword: string
  newPassword: string
}

export interface CurrentUser {
  id: number
  username: string
  realName: string | null
  tenantId?: number
  /** 所属部门：新建单据时用于「部门默认当前用户」预填（后端 /auth/me 下发）。 */
  deptId?: number | null
  roles: string[]
  permissions: string[]
  menus: MenuNode[]
}
