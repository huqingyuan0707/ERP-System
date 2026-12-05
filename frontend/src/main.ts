import { createApp } from 'vue'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import * as ElementPlusIconsVue from '@element-plus/icons-vue'
import { createPinia } from 'pinia'

import App from './App.vue'
import router from './router'
import permDirective from '@/directives/permission'
import { startIdleGuard } from '@/composables/useIdleTimeout'
import { useUserStore } from '@/stores/user'
import http from '@/utils/request'
import { initSentry, installAxiosErrorReporter } from '@/utils/sentry'

import 'element-plus/dist/index.css'
import '@/styles/index.css'

const app = createApp(App)

Object.entries(ElementPlusIconsVue).forEach(([name, component]) => {
  app.component(name, component)
})

app.directive('perm', permDirective)

app.use(createPinia())
app.use(router)
app.use(ElementPlus, { locale: zhCn })

const userStore = useUserStore()

// 初始化 Sentry 监控：必须在 mount 之前，Vue 集成才能接管组件异常（渲染白屏也能被捕获）
initSentry(app, router, () => userStore.user?.id ?? null)
// 接口错误上报：只报 5xx 与网络错误，401/403/404 等 4xx 属正常业务分支不上报
installAxiosErrorReporter(http)

startIdleGuard(() => {
  if (!userStore.token) return
  void userStore.logout().then(() => {
    void router.push('/login')
  })
})

app.mount('#app')
