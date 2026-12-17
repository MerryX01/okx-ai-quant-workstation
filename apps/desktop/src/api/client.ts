export interface ApiEnvelope<T = any> {
  success: boolean
  data: T
  error: { code: string; message: string; details?: any } | null
  request_id?: string
  server_time?: string
}

export class ApiError extends Error {
  code: string
  status: number
  details: any
  constructor(message: string, code = 'ERROR', status = 0, details: any = null) {
    super(message)
    this.code = code
    this.status = status
    this.details = details
  }
}

export function getToken(): string {
  const w = window as any
  if (w.__QUANT_TOKEN__) return String(w.__QUANT_TOKEN__)
  const env = (import.meta as any).env?.VITE_API_TOKEN
  if (env) return String(env)
  try {
    return localStorage.getItem('quant_api_token') || ''
  } catch {
    return ''
  }
}

type Opts = { method?: string; body?: any; query?: Record<string, any>; timeoutMs?: number; raw?: boolean }

function buildUrl(path: string, query?: Record<string, any>): string {
  let url = path
  if (query) {
    const qs = new URLSearchParams()
    for (const [k, v] of Object.entries(query)) {
      if (v === undefined || v === null || v === '') continue
      qs.append(k, String(v))
    }
    const s = qs.toString()
    if (s) url += (url.includes('?') ? '&' : '?') + s
  }
  return url
}

export async function api<T = any>(path: string, opts: Opts = {}): Promise<T> {
  const ctrl = new AbortController()
  const timeout = setTimeout(() => ctrl.abort(), opts.timeoutMs ?? 90000)
  const headers: Record<string, string> = { 'X-API-Token': getToken() }
  let body: BodyInit | undefined
  if (opts.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(opts.body)
  }
  let resp: Response
  try {
    resp = await fetch(buildUrl(path, opts.query), { method: opts.method || 'GET', headers, body, signal: ctrl.signal })
  } catch (e: any) {
    clearTimeout(timeout)
    if (e?.name === 'AbortError') throw new ApiError('请求超时：后端服务响应过慢或未启动', 'TIMEOUT', 0)
    throw new ApiError('无法连接本地量化服务（请确认 Python 服务已启动）', 'NETWORK_ERROR', 0)
  } finally {
    clearTimeout(timeout)
  }
  let payload: any = null
  try {
    payload = await resp.json()
  } catch {
    throw new ApiError(`服务返回了非 JSON 响应（HTTP ${resp.status}）`, 'BAD_RESPONSE', resp.status)
  }
  const env = payload as ApiEnvelope<T>
  if (!resp.ok || !env.success) {
    const err = env?.error || { code: `HTTP_${resp.status}`, message: resp.statusText || '请求失败' }
    throw new ApiError(err.message || '请求失败', err.code || `HTTP_${resp.status}`, resp.status, err.details)
  }
  return env.data
}

export const get = <T = any>(path: string, query?: Record<string, any>, timeoutMs?: number) => api<T>(path, { query, timeoutMs })
export const post = <T = any>(path: string, body: any = {}, timeoutMs?: number) => api<T>(path, { method: 'POST', body, timeoutMs })
export const put = <T = any>(path: string, body: any = {}) => api<T>(path, { method: 'PUT', body })
export const del = <T = any>(path: string) => api<T>(path, { method: 'DELETE' })

export function errorText(e: any): string {
  if (e instanceof ApiError) return `${e.message}（${e.code}）`
  return e?.message || String(e)
}