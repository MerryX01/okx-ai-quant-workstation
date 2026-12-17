import { reactive } from 'vue'

export const toastState = reactive<{ items: { id: number; text: string; kind: string }[] }>({ items: [] })
let seq = 1

export function toast(text: string, kind: 'ok' | 'err' | 'info' = 'info', ms = 3600) {
  const id = seq++
  toastState.items.push({ id, text, kind })
  window.setTimeout(() => {
    const idx = toastState.items.findIndex((t) => t.id === id)
    if (idx >= 0) toastState.items.splice(idx, 1)
  }, ms)
}