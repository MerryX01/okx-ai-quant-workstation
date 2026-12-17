// Realtime sync smoke test (Edge headless via CDP):
// verifies detail page ticker/K-line/orderbook, watchlist, market overview and scan rows update via OKX WS.
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

const root = path.resolve(path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')), '..')
const runtime = JSON.parse(fs.readFileSync(path.join(root, 'data', 'runtime.json'), 'utf8'))
const base = runtime.base_url
const token = runtime.token
const edge = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe'
const port = 9224
const userDir = path.join(os.tmpdir(), 'okx-realtime-smoke-' + Date.now())
const outDir = path.join(root, 'docs', 'screenshots')
fs.mkdirSync(outDir, { recursive: true })

const proc = spawn(edge, [
  '--headless=new', '--disable-gpu', `--remote-debugging-port=${port}`,
  `--user-data-dir=${userDir}`, '--window-size=1600,1000', 'about:blank',
], { stdio: 'ignore' })
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const fail = (msg) => { throw new Error(msg) }
let ws
let seq = 0
const pending = new Map()
const consoleErrors = []

async function getTarget() {
  for (let i = 0; i < 40; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()
      const t = list.find((x) => x.type === 'page')
      if (t) return t
    } catch {}
    await sleep(250)
  }
  fail('Edge CDP not ready')
}
function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++seq
    pending.set(id, { resolve, reject })
    ws.send(JSON.stringify({ id, method, params }))
  })
}
async function evaluate(expression) {
  const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
  if (r.exceptionDetails) fail('JS error: ' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text))
  return r.result?.value
}
async function waitUntil(expr, timeoutMs, label) {
  const start = Date.now()
  while (Date.now() - start < timeoutMs) {
    if (await evaluate(expr)) return true
    await sleep(250)
  }
  fail(`timeout waiting for ${label}`)
}
async function goto(url) {
  await send('Page.navigate', { url })
  await sleep(500)
  await waitUntil("document.readyState === 'complete'", 15000, 'page load')
  await sleep(500)
}
async function shot(name) {
  const r = await send('Page.captureScreenshot', { format: 'png' })
  fs.writeFileSync(path.join(outDir, name), Buffer.from(r.data, 'base64'))
}
async function api(pathname) {
  const r = await fetch(base + pathname, { headers: { 'X-API-Token': token } })
  return (await r.json()).data
}
async function waitTextChange(label, readExpr, timeoutMs = 15000) {
  const initial = await evaluate(readExpr)
  if (!initial) fail(`${label}: initial text empty`)
  const start = Date.now()
  let current = initial
  while (Date.now() - start < timeoutMs) {
    await sleep(300)
    current = await evaluate(readExpr)
    if (current && current !== initial) {
      console.log(`${label}_LIVE_OK:`, JSON.stringify(initial), '->', JSON.stringify(current), `in ${((Date.now() - start) / 1000).toFixed(1)}s`)
      return current
    }
  }
  fail(`${label}: value did not change within ${timeoutMs}ms (still ${JSON.stringify(initial)})`)
}

try {
  const target = await getTarget()
  ws = new WebSocket(target.webSocketDebuggerUrl)
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject })
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data)
    if (msg.id && pending.has(msg.id)) {
      const p = pending.get(msg.id); pending.delete(msg.id)
      if (msg.error) p.reject(new Error(msg.error.message)); else p.resolve(msg.result)
    } else if (msg.method === 'Runtime.exceptionThrown') {
      consoleErrors.push('exception: ' + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text))
    } else if (msg.method === 'Runtime.consoleAPICalled' && msg.params.type === 'error') {
      consoleErrors.push('console.error: ' + msg.params.args.map((a) => a.value || a.description || '').join(' '))
    }
  }
  await send('Runtime.enable')
  await send('Page.enable')
  await send('Emulation.setDeviceMetricsOverride', { width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false })

  // 1) Instrument detail: top ticker, K-line latest close and order book must tick live
  await goto(base + '/instrument/BTC-USDT')
  await waitUntil("document.body.innerText.includes('K 线图') && document.body.innerText.includes('WS 实时')", 20000, 'detail loaded')
  await waitUntil("document.body.innerText.includes('买 1') && document.body.innerText.includes('盘口不平衡度')", 20000, 'detail orderbook subscribed')
  const orderbookBad = await evaluate("document.body.innerText.includes('盘口订阅尚未建立')")
  if (orderbookBad) fail('detail orderbook not subscribed after focus registration')
  const status = await api('/api/v1/system/status')
  console.log('FOCUS_ACTIVE:', JSON.stringify(status.market.focus))
  if (!status.market.focus || status.market.focus.active_count < 1) fail('backend focus registry empty while detail page open')
  const detail = await api('/api/v1/analysis/instruments/BTC-USDT')
  if (!detail.orderbook?.subscribed) fail('backend detail orderbook not subscribed')
  if (detail.ticker?.source !== 'ws') fail('backend detail ticker source is not ws: ' + detail.ticker?.source)
  const priceExpr = "document.querySelector('.stat-card.accent .value.mono')?.innerText || ''"
  const candleExpr = "(() => { const h=[...document.querySelectorAll('.panel-head')].find(x=>x.innerText.includes('K 线图')); return h ? (h.querySelector('.xs.muted')?.innerText || '') : '' })()"
  const detailPrice = await waitTextChange('DETAIL_PRICE', priceExpr, 15000)
  const candleInfo0 = await evaluate(candleExpr)
  if (!candleInfo0.includes('收 ')) fail('K-line live close readout missing: ' + candleInfo0)
  await waitTextChange('KLINE_CLOSE', candleExpr, 15000)
  const canvasInfo = await evaluate("(() => { const c=document.querySelector('.chart-box canvas'); return c ? {w:c.width,h:c.height,url:c.toDataURL().slice(-200)} : null })()")
  if (!canvasInfo || !canvasInfo.w) fail('K-line canvas not rendered')
  const obText = await evaluate("document.body.innerText.match(/盘口不平衡度：[^\\n]+/)?.[0] || ''")
  console.log('DETAIL_OK:', JSON.stringify({ price: detailPrice, candle0: candleInfo0, orderbook: obText }))
  await shot('instrument_realtime.png')

  // 2) Watchlist: first row last price must change without clicking refresh
  await goto(base + '/watchlist')
  await waitUntil("document.body.innerText.includes('我的自选') && document.querySelectorAll('tbody tr').length > 0", 15000, 'watchlist loaded')
  await waitUntil("document.body.innerText.includes('WS 实时')", 10000, 'watchlist ws tag')
  await waitTextChange('WATCHLIST_PRICE', "document.querySelector('tbody tr')?.children[2]?.innerText || ''", 15000)
  await shot('watchlist_realtime.png')

  // 3) Market overview: turnover ranking top row must change via WS
  await goto(base + '/market')
  await waitUntil("document.body.innerText.includes('市场总览') && document.body.innerText.includes('WS 实时同步')", 20000, 'overview loaded')
  const ovExpr = "(() => { const p=[...document.querySelectorAll('.panel')].find(x=>x.innerText.includes('成交额排行')); return p ? (p.querySelector('tbody tr')?.children[2]?.innerText || '') : '' })()"
  await waitTextChange('OVERVIEW_PRICE', ovExpr, 15000)
  await shot('market_overview_realtime.png')

  // 4) Market scan: visible first row must be subscribed by focus and update via WS
  await goto(base + '/scan')
  await waitUntil("document.body.innerText.includes('全市场扫描') && document.querySelectorAll('tbody tr').length > 0 && document.body.innerText.includes('WS 实时')", 20000, 'scan loaded')
  await waitTextChange('SCAN_PRICE', "document.querySelector('tbody tr')?.children[2]?.innerText || ''", 15000)
  await shot('market_scan_realtime.png')

  console.log('CONSOLE_ERRORS:', consoleErrors.length ? JSON.stringify(consoleErrors) : 'none')
  if (consoleErrors.length) fail('browser console/runtime errors present')
  console.log('REALTIME_UI_SMOKE_PASS')
} finally {
  try { ws?.close() } catch {}
  try { proc.kill() } catch {}
  await sleep(300)
  try { fs.rmSync(userDir, { recursive: true, force: true }) } catch {}
}