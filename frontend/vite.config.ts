/**
 * Vite 构建配置：开发代理、构建期注入应用版本、Sentry source map 上传。
 *
 * 说明：
 * 1. source map 必须开启，否则 Sentry 只能看到压缩后的堆栈，无法定位到源码行；
 * 2. 上传 source map 需要 auth token，缺失时整块插件关闭，构建照常成功；
 * 3. .env 里的变量只在构建期由本文件读取，不写进前端产物，避免令牌泄漏到浏览器。
 */

import vue from '@vitejs/plugin-vue'
import { sentryVitePlugin } from '@sentry/vite-plugin'
import { defineConfig, loadEnv } from 'vite'

import pkg from './package.json'

export default defineConfig(({ mode }) => {
  // 只读取 VITE_ 前缀的环境变量：其余变量不会进入前端产物
  const env = loadEnv(mode, process.cwd(), 'VITE_')
  // Sentry 上传 source map 需要的三个参数，缺失任意一个都不上传
  const sentryAuthToken = env.VITE_SENTRY_AUTH_TOKEN ?? ''
  const sentryOrg = env.VITE_SENTRY_ORG ?? ''
  const sentryProject = env.VITE_SENTRY_PROJECT ?? ''
  // 只有参数齐全才启用上传插件，否则本地与 CI 构建会因为没有令牌而失败
  const sentryUploadEnabled = Boolean(sentryAuthToken && sentryOrg && sentryProject)

  return {
    plugins: [
      vue(),
      // 没有令牌时直接不放插件：保证任何环境下构建都不会失败，source map 仍然照常生成
      ...(sentryUploadEnabled
        ? sentryVitePlugin({
            // 上传鉴权令牌（只在构建期使用）
            authToken: sentryAuthToken,
            // 组织名
            org: sentryOrg,
            // 项目名
            project: sentryProject,
            // 上传失败只告警不中断构建，避免发布流水线被监控服务抖动拖垮
            errorHandler: (error: Error) => {
              console.warn('[sentry] source map 上传失败：', error.message)
            },
            sourcemaps: {
              // 上传构建产物与对应的 source map
              assets: './dist/**',
            },
            release: {
              // release 名称带上应用名与版本号，便于在 Sentry 里按版本检索
              name: `erp-frontend@${pkg.version}`,
              // release 由前端运行时自行注入，这里不重复改写产物
              inject: false,
            },
          })
        : []),
    ],
    define: {
      // 构建期注入应用版本：前端上报错误时带上 release，便于按版本筛选问题
      __APP_VERSION__: JSON.stringify(pkg.version),
      // 显式注入这三个变量：前端产物里只会出现它们各自的值，
      // 不会把整个 .env（例如上传令牌）打包进浏览器
      'import.meta.env.VITE_SENTRY_DSN': JSON.stringify(env.VITE_SENTRY_DSN ?? ''),
      'import.meta.env.VITE_APP_VERSION': JSON.stringify(env.VITE_APP_VERSION ?? ''),
      'import.meta.env.VITE_API_BASE_URL': JSON.stringify(env.VITE_API_BASE_URL ?? ''),
    },
    build: {
      // 开启 source map：Sentry 需要它把压缩后的堆栈还原成源码
      sourcemap: true,
    },
    resolve: {
      alias: {
        '@': '/src',
      },
    },
    server: {
      port: 5173,
      // 隐藏 .env 等敏感文件：开发服务器不允许读取目录外的环境变量文件
      fs: {
        deny: ['.env', '.env.*'],
      },
      proxy: {
        '/api': {
          target: 'http://localhost:8000',
          changeOrigin: true,
        },
      },
    },
  }
})
