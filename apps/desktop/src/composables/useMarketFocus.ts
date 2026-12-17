import { onMounted, onUnmounted } from 'vue'
import { del, post } from '@/api/client'

export interface FocusPayload {
  ticker_inst_ids?: string[]
  candle_inst_id?: string
  candle_bars?: string[]
  books_inst_ids?: string[]
}

/**
 * 页面级实时关注注册：告诉后端“当前页面正在看哪些品种/K线周期/盘口”。
 * 后端只对自选、候选和这里注册的品种建立 OKX WS 订阅，TTL 45 秒，每 10 秒续期；
 * 离开页面立即取消，避免把全市场 1000+ 品种的推送都塞进浏览器。
 */
export function useMarketFocus(buildPayload: () => FocusPayload) {
  const focusId = `web-${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36)}`
  let timer: number | undefined
  let disposed = false

  async function pushFocus() {
    if (disposed) return
    const payload = buildPayload()
    const hasContent = !!(payload.ticker_inst_ids?.length || payload.candle_inst_id || payload.books_inst_ids?.length)
    if (!hasContent) return
    try {
      await post('/api/v1/market/focus', { client_id: focusId, ttl_sec: 45, ...payload }, 15000)
    } catch {
      /* 服务重启/短暂断网时静默重试，由下一次心跳恢复 */
    }
  }

  onMounted(() => {
    pushFocus()
    timer = window.setInterval(pushFocus, 10000)
  })

  onUnmounted(() => {
    disposed = true
    if (timer) window.clearInterval(timer)
    del(`/api/v1/market/focus/${encodeURIComponent(focusId)}`).catch(() => {})
  })

  return { focusId, pushFocus }
}