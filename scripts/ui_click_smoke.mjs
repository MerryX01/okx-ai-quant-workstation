// Real click smoke test for the two new features (optimizer + Monte Carlo) using Edge headless via CDP.
// Usage: node scripts/ui_click_smoke.mjs
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

const root = path.resolve(path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')), '..')
const runtime = JSON.parse(fs.readFileSync(path.join(root, 'data', 'runtime.json'), 'utf8'))
const base = runtime.base_url
const edge = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe'
const port = 9223
const userDir = path.join(os.tmpdir(), 'okx-ui-smoke-' + Date.now())
const outDir = path.join(root, 'docs', 'screenshots')
fs.mkdirSync(outDir, { recursive: true })

const proc = spawn(edge, [
  '--headless=new', '--disable-gpu', `--remote-debugging-port=${port}`,
  `--user-data-dir=${userDir}`, '--window-size=1600,1000', 'about:blank',
], { stdio: 'ignore' })

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const fail = (msg) => { throw new Error(msg) }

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

let ws
let seq = 0
const pending = new Map()
const consoleErrors = []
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

const bodyText = () => evaluate('document.body.innerText')
async function clickButton(text) {
  const ok = await evaluate(`(() => { const b = [...document.querySelectorAll('button')].find(x => x.innerText.trim() === ${JSON.stringify(text)}); if (!b) return false; b.click(); return true })()`)
  if (!ok) fail(`button not found: ${text}`)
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

function context(text, needle, radius = 180) {
  const i = text.indexOf(needle)
  if (i < 0) return ''
  return text.slice(Math.max(0, i - radius), i + radius).replace(/\n+/g, ' | ')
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

  // 1) StrategyLab -> 参数优化 tab -> real click "开始参数优化"
  await goto(base + '/strategies')
  await waitUntil("document.body.innerText.includes('参数优化')", 15000, 'strategies page')
  await clickButton('参数优化')
  await waitUntil("document.body.innerText.includes('开始参数优化')", 10000, 'optimize tab')
  const spaceText = await bodyText()
  if (!spaceText.includes('候选空间')) fail('optimize space hint missing')
  console.log('STRATEGIES_TAB_OK context:', context(spaceText, '候选空间', 160))
  await clickButton('开始参数优化')
  await waitUntil("document.body.innerText.includes('优化中')", 5000, 'optimizing state').catch(() => {})
  await waitUntil("document.body.innerText.includes('评估 / 达标') || document.body.innerText.includes('没有候选达到')", 90000, 'optimize result')
  await waitUntil("[...document.querySelectorAll('button')].some(b => b.innerText.trim() === '开始参数优化' && !b.disabled)", 30000, 'optimize finished')
  const optText = await bodyText()
  if (optText.includes('VALIDATION_ERROR') || optText.includes('optimize失败')) fail('optimizer error shown: ' + context(optText, 'error', 300))
  console.log('OPTIMIZER_OK:', context(optText, '评估 / 达标', 420))
  console.log('OPTIMIZER_BEST:', context(optText, '最优达标候选', 420))
  const applyBtns = await evaluate("[...document.querySelectorAll('button')].filter(b => b.innerText.trim() === '载入到编辑器').length")
  console.log('OPTIMIZER_APPLY_BUTTONS:', applyBtns)
  if (!applyBtns) fail('no apply-to-editor button in optimizer result')
  await evaluate("(() => { const el = [...document.querySelectorAll('.label')].find(x => x.innerText.trim() === '评估 / 达标'); el?.closest('.panel-body')?.scrollIntoView({ block: 'start' }); })()")
  await sleep(300)
  await shot('strategies_optimize.png')

  // Also click the first "载入到编辑器" and confirm it switches back to config tab + toast (user still has to save).
  await evaluate("(() => { const b = [...document.querySelectorAll('button')].find(x => x.innerText.trim() === '载入到编辑器'); b.click(); })()")
  await sleep(400)
  const configText = await bodyText()
  if (!configText.includes('保存为新版本') && !configText.includes('参数配置')) fail('apply optimizer config did not return to config tab')
  console.log('OPTIMIZER_APPLY_OK: returned to config tab')
  await shot('strategies_optimize_applied.png')

  // 2) BacktestCenter -> open the 16-trade trend report -> run Monte Carlo (bootstrap then shuffle)
  await goto(base + '/backtests')
  await waitUntil("document.body.innerText.includes('Monte Carlo 交易序列压力测试')", 15000, 'backtests page')
  await waitUntil("document.body.innerText.includes('66f961b884944c3e')", 15000, 'backtest list')
  const opened = await evaluate(`(() => { const tr = [...document.querySelectorAll('tr')].find(x => x.innerText.includes('66f961b884944c3e')); if (!tr) return false; const b = [...tr.querySelectorAll('button')].find(x => x.innerText.trim() === '查看'); if (!b) return false; b.click(); return true })()`)
  if (!opened) fail('could not click 查看 for trend report')
  await waitUntil("document.body.innerText.includes('执行审计违规 16 笔')", 20000, 'trend report loaded')
  await waitUntil("[...document.querySelectorAll('button')].some(b => b.innerText.trim() === '运行 Monte Carlo' && !b.disabled)", 20000, 'mc button enabled')
  await clickButton('运行 Monte Carlo')
  await waitUntil("document.body.innerText.includes('正收益概率') && document.body.innerText.includes('有放回重采样')", 30000, 'mc bootstrap result')
  const mcText = await bodyText()
  if (mcText.includes('VALIDATION_ERROR')) fail('monte carlo error shown')
  if (!mcText.includes('77.9%') || !mcText.includes('原始 +11.00%')) fail('monte carlo result mismatch for trend report: ' + context(mcText, '正收益概率', 380))
  console.log('MC_BOOTSTRAP_OK:', context(mcText, '正收益概率', 380))
  console.log('MC_HIST:', context(mcText, '收益分布直方图', 240))
  await evaluate("(() => { const el = [...document.querySelectorAll('.panel-title')].find(x => x.innerText.includes('Monte Carlo 交易序列压力测试')); el?.closest('.panel')?.scrollIntoView({ block: 'center' }); })()")
  await sleep(300)
  await shot('backtests_montecarlo.png')

  const changed = await evaluate(`(() => { const s = [...document.querySelectorAll('select')].find(x => [...x.options].some(o => o.textContent.trim() === '交易顺序重排')); if (!s) return false; s.value = 'shuffle'; s.dispatchEvent(new Event('change', { bubbles: true })); return true })()`)
  if (!changed) fail('mc method select not found')
  await sleep(300)
  await clickButton('运行 Monte Carlo')
  await waitUntil("document.body.innerText.includes('顺序重排 · 种子 42')", 30000, 'mc shuffle result')
  const mcShuffle = await bodyText()
  if (!mcShuffle.includes('100.0%') || !mcShuffle.includes('原始 +11.00%')) fail('monte carlo shuffle result mismatch')
  console.log('MC_SHUFFLE_OK:', context(mcShuffle, '顺序重排 · 种子 42', 340))
  await evaluate("(() => { const el = [...document.querySelectorAll('.panel-title')].find(x => x.innerText.includes('Monte Carlo 交易序列压力测试')); el?.closest('.panel')?.scrollIntoView({ block: 'center' }); })()")
  await sleep(300)
  await shot('backtests_montecarlo_shuffle.png')

  console.log('CONSOLE_ERRORS:', consoleErrors.length ? JSON.stringify(consoleErrors) : 'none')
  if (consoleErrors.length) fail('browser console/runtime errors present')
  console.log('UI_CLICK_SMOKE_PASS')
} finally {
  try { ws?.close() } catch {}
  try { proc.kill() } catch {}
  await sleep(300)
  try { fs.rmSync(userDir, { recursive: true, force: true }) } catch {}
}