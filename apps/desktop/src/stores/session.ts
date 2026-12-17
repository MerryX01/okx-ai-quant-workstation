import { reactive } from 'vue'
import { get, getToken } from '@/api/client'

export type Listener = (evt: any) => void

interface SessionState {
  status: any | null
  statusError: string
  version: any | null
  wsState: 'connecting' | 'open' | 'closed'
  wsLastEventAt: number | null
  lastEvent: any | null
  eventCount: number
  refreshedAt: number | null
}

export const session = reactive<SessionState>({
  status: null,
  statusError: '',
  version: null,
  wsState: 'closed',
  wsLastEventAt: null,
  lastEvent: null,
  eventCount: 0,
  refreshedAt: null,
})

const listeners = new Set<Listener>()
export function onStreamEvent(fn: Listener): () => void {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

let ws: WebSocket | null = null
let wsPingTimer: number | null = null
let wsReconnectTimer: number | null = null
let statusTimer: number | null = null
let started = false

export async function refreshStatus(): Promise<void> {
  try {
    const [status, version] = await Promise.all([get('/api/v1/system/status'), get('/api/v1/system/version')])
    session.status = status
    session.version = version
    session.statusError = ''
    session.refreshedAt = Date.now()
  } catch (e: any) {
    session.statusError = e?.message || String(e)
  }
}

function connectWs() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return
  const token = encodeURIComponent(getToken())
  const proto = location.protocol === 'https:' ? 'wss' : 'ws'
  session.wsState = 'connecting'
  try {
    ws = new WebSocket(`${proto}://${location.host}/api/v1/stream?token=${token}`)
  } catch {
    scheduleReconnect()
    return
  }
  ws.onopen = () => {
    session.wsState = 'open'
    if (wsPingTimer) window.clearInterval(wsPingTimer)
    wsPingTimer = window.setInterval(() => {
      if (ws && ws.readyState === WebSocket.OPEN) ws.send('ping')
    }, 25000)
  }
  ws.onmessage = (ev) => {
    if (ev.data === 'pong') return
    try {
      const msg = JSON.parse(ev.data)
      session.lastEvent = msg
      session.wsLastEventAt = Date.now()
      session.eventCount += 1
      if (msg?.event_type === 'system.status' || msg?.event_type?.startsWith('backtest') || msg?.event_type?.startsWith('risk')) {
        refreshStatus()
      }
      listeners.forEach((fn) => {
        try {
          fn(msg)
        } catch {
          /* listener errors must not break the stream */
        }
      })
    } catch {
      /* ignore malformed frames */
    }
  }
  ws.onclose = () => {
    session.wsState = 'closed'
    if (wsPingTimer) window.clearInterval(wsPingTimer)
    wsPingTimer = null
    scheduleReconnect()
  }
  ws.onerror = () => {
    try {
      ws?.close()
    } catch {
      /* noop */
    }
  }
}

function scheduleReconnect() {
  if (wsReconnectTimer) return
  wsReconnectTimer = window.setTimeout(() => {
    wsReconnectTimer = null
    connectWs()
  }, 3000)
}

export function startSession() {
  if (started) return
  started = true
  refreshStatus()
  connectWs()
  statusTimer = window.setInterval(refreshStatus, 10000)
}

export function stopSession() {
  started = false
  if (statusTimer) window.clearInterval(statusTimer)
  if (wsReconnectTimer) window.clearTimeout(wsReconnectTimer)
  if (wsPingTimer) window.clearInterval(wsPingTimer)
  try {
    ws?.close()
  } catch {
    /* noop */
  }
}