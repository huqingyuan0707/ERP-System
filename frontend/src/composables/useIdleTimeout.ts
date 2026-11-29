/** 前端空闲超时：用户无操作达到阈值后触发回调（通常是登出）。 */

const ACTIVITY_EVENTS: Array<keyof WindowEventMap> = [
  'click',
  'keydown',
  'mousemove',
  'scroll',
  'touchstart',
]

export const startIdleGuard = (
  onIdle: () => void,
  timeoutMs = 30 * 60 * 1000,
): (() => void) => {
  let timer: number | undefined

  const reset = (): void => {
    if (timer !== undefined) window.clearTimeout(timer)
    timer = window.setTimeout(() => {
      timer = undefined
      onIdle()
    }, timeoutMs)
  }

  ACTIVITY_EVENTS.forEach((event) => {
    window.addEventListener(event, reset, { passive: true })
  })
  reset()

  return () => {
    if (timer !== undefined) window.clearTimeout(timer)
    ACTIVITY_EVENTS.forEach((event) => window.removeEventListener(event, reset))
  }
}
