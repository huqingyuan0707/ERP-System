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
startIdleGuard(() => {
  if (!userStore.token) return
  void userStore.logout().then(() => {
    void router.push('/login')
  })
})

app.mount('#app')
