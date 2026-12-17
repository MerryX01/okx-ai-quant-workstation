<template>
  <div>
    <div class="page-head">
      <div>
        <h1>{{ instId }} <span class="tag" :class="inst?.inst_type === 'SPOT' ? 'blue' : 'purple'" style="vertical-align: middle">{{ inst?.inst_type || '—' }}</span></h1>
        <div class="sub">{{ inst?.base_ccy }} / {{ inst?.quote_ccy }} · 最小变动 {{ inst?.tick_sz || '—' }} · 合约面值 {{ inst?.ct_val || '—' }} · 杠杆上限 {{ inst?.max_leverage || '—' }}</div>
      </div>
      <div class="page-actions">
        <button class="btn" @click="$router.push('/scan')">← 返回扫描</button>
        <button class="btn" :disabled="wlBusy" @click="toggleWatchlist">{{ watchlisted ? '★ 移出自选' : '☆ 加入自选' }}</button>
        <button class="btn" :disabled="loading" @click="loadAll()">刷新</button>
      </div>
    </div>

    <StateBox v-if="loading && !detail" loading loading-text="加载行情与指标…" />
    <div v-else-if="error && !detail" class="alert error">{{ error }}</div>
    <template v-else-if="detail">
      <div class="grid grid-5" style="margin-bottom: 14px">
        <div class="stat-card accent"><div class="label">最新价</div><div class="value mono">{{ fmtPrice(tk?.last) }}</div><div class="sub" :class="pnlClass(chg)">24H {{ fmtPct(chg) }} · 振幅 {{ fmtPct(amp, 2, false) }}</div></div>
        <div class="stat-card"><div class="label">24H 高 / 低</div><div class="value mono" style="font-size: 17px">{{ fmtPrice(tk?.high_24h) }} / {{ fmtPrice(tk?.low_24h) }}</div><div class="sub">今开 {{ fmtPrice(tk?.open_24h) }}</div></div>
        <div class="stat-card"><div class="label">24H 成交额</div><div class="value mono">{{ fmtCompact(derived?.turnover_24h ?? tk?.turnover_24h) }}</div><div class="sub">USDT · 价差 {{ fmtNum(derived?.spread_bps ?? tk?.spread_bps, 1) }} bps</div></div>
        <div class="stat-card"><div class="label">市场状态（1H）</div><div class="value" style="font-size: 17px">{{ regimeOf('1H') }}</div><div class="sub">多周期：{{ detail.multi_timeframe_summary?.alignment || '—' }}</div></div>
        <div class="stat-card"><div class="label">行情时效</div><div class="value" style="font-size: 17px" :class="detail.stale ? 'warn-txt' : 'up'">{{ detail.stale ? '数据陈旧' : '实时' }}</div><div class="sub">{{ tk?.source || '—' }} · {{ fmtTimeShort(tk?.received_at_iso) }}</div></div>
      </div>

      <div class="cols-main-side">
        <div>
          <div class="panel">
            <div class="panel-head">
              <div class="panel-title">K 线图 <span class="hint">Lightweight Charts · OKX 公开行情实时推送并本地归档</span></div>
              <div class="flex gap-2 items-center">
                <span class="tag" :class="session.wsState === 'open' ? 'green' : 'gold'">{{ session.wsState === 'open' ? 'WS 实时' : '重连中' }}</span>
                <select v-model="bar" class="select" @change="loadCandles()"><option v-for="b in bars" :key="b" :value="b">{{ b }}</option></select>
                <span v-if="candlesInfo" class="xs muted">{{ candlesInfo }}</span>
              </div>
            </div>
            <div class="panel-body">
              <StateBox v-if="cLoading && !candles.length" loading loading-text="加载 K 线…" />
              <div v-else-if="cError" class="alert error">{{ cError }}</div>
              <PriceChart v-else :candles="candles" kind="candle" tall :live-key="instId + ':' + bar" />
            </div>
          </div>

          <div class="panel">
            <div class="panel-head">
              <div class="panel-title">技术特征与市场状态 <span class="hint">来自特征引擎，仅描述当前状态，不构成交易建议</span></div>
              <div class="pills">
                <button v-for="tf in tfs" :key="tf" class="pill" :class="{ active: featTf === tf }" @click="featTf = tf">{{ tf }}</button>
              </div>
            </div>
            <div class="panel-body">
              <div v-if="featErr" class="alert warn">{{ featErr }}</div>
              <template v-else-if="feat">
                <div class="flex gap-2 items-center mb-2" style="flex-wrap: wrap">
                  <span class="tag" :class="regimeClass(feat.regime?.state)">{{ feat.regime?.state || 'UNKNOWN' }}</span>
                  <span class="xs muted">趋势强度 {{ feat.regime?.trend_strength ?? '—' }} · 波动 {{ feat.regime?.volatility ?? '—' }} · 样本 {{ feat.bars }} 根 · 截至 {{ fmtTimeShort(feat.as_of) }}</span>
                </div>
                <div class="grid grid-4">
                  <div v-for="k in featureKeys" :key="k.k" class="stat-card" style="padding: 10px 12px">
                    <div class="label" style="margin-bottom: 4px">{{ k.label }}</div>
                    <div class="mono" style="font-size: 15px" :class="k.k === 'close' || k.k === 'ema20' || k.k === 'ema50' || k.k === 'ema200' ? 'flat' : ''">{{ fmtNum(feat[k.k], 2) }}</div>
                  </div>
                </div>
              </template>
              <StateBox v-else text="该周期特征数据暂未计算" />
            </div>
          </div>

          <div class="panel">
            <div class="panel-head"><div class="panel-title">策略信号评估 <span class="hint">对 {{ instId }} 手动评估 4 个内置策略（不发送任何订单）</span></div></div>
            <div class="panel-body flush">
              <table class="tbl">
                <thead><tr><th>策略</th><th>周期</th><th>方向</th><th>信号类型</th><th class="num">参考入场</th><th class="num">止损</th><th class="num">止盈</th><th>说明</th></tr></thead>
                <tbody>
                  <tr v-for="s in strategyRows" :key="s.strategy_id">
                    <td class="strong">{{ s.name }}</td>
                    <td>{{ s.timeframe }}</td>
                    <td><span class="tag" :class="s.direction === 'LONG' ? 'green' : s.direction === 'SHORT' ? 'red' : 'gray'">{{ s.direction }}</span></td>
                    <td>{{ s.signal_type }}</td>
                    <td class="num mono">{{ fmtPrice(s.entry_reference) }}</td>
                    <td class="num mono">{{ fmtPrice(s.stop_reference) }}</td>
                    <td class="num mono">{{ fmtPrice(s.take_profit_reference) }}</td>
                    <td class="wrap xs muted">{{ s.explanation || s.error || '—' }}</td>
                  </tr>
                  <tr v-if="!strategyRows.length"><td colspan="8"><div class="empty">点击下方按钮生成评估</div></td></tr>
                </tbody>
              </table>
              <div class="panel-body flex gap-2 items-center">
                <select v-model="evalTf" class="select"><option v-for="tf in ['15m','1H','4H','1D']" :key="tf" :value="tf">{{ tf }}</option></select>
                <button class="btn primary" :disabled="evaluating" @click="evaluateAll">{{ evaluating ? '评估中…' : '一键评估全部策略' }}</button>
              </div>
            </div>
          </div>
        </div>

        <div>
          <div class="panel">
            <div class="panel-head"><div class="panel-title">盘口 <span class="hint">books5</span></div></div>
            <div class="panel-body">
              <div v-if="!detail.orderbook?.subscribed" class="alert info" style="font-size: 12px">盘口订阅尚未建立（正在订阅 OKX books5，或当前网络不可用）。系统不会展示任何虚构盘口数据。</div>
              <template v-else>
                <div class="xs muted mb-2">买盘（Bid）</div>
                <table class="tbl" style="font-size: 12px">
                  <tbody>
                    <tr v-for="(b, i) in (detail.orderbook.books?.bids || []).slice(0, 5)" :key="'b' + i"><td class="up">买 {{ i + 1 }}</td><td class="num mono up">{{ b[0] }}</td><td class="num mono">{{ b[1] }}</td></tr>
                  </tbody>
                </table>
                <div class="xs muted" style="margin: 8px 0">卖盘（Ask）</div>
                <table class="tbl" style="font-size: 12px">
                  <tbody>
                    <tr v-for="(a, i) in (detail.orderbook.books?.asks || []).slice(0, 5)" :key="'a' + i"><td class="down">卖 {{ i + 1 }}</td><td class="num mono down">{{ a[0] }}</td><td class="num mono">{{ a[1] }}</td></tr>
                  </tbody>
                </table>
                <div class="xs muted mt-2">盘口不平衡度：{{ fmtNum(detail.orderbook.imbalance?.imbalance ?? detail.orderbook.imbalance, 3) }} <span v-if="detail.orderbook.books?.received_at">· {{ fmtTimeShort(detail.orderbook.books.received_at) }}</span></div>
              </template>
            </div>
          </div>

          <div class="panel">
            <div class="panel-head"><div class="panel-title">异动记录</div></div>
            <div class="panel-body flush">
              <table class="tbl">
                <tbody>
                  <tr v-for="a in detail.anomalies || []" :key="a.id">
                    <td class="xs mono">{{ fmtTimeShort(a.created_at) }}</td>
                    <td><span class="tag red">{{ a.event_type }}</span></td>
                    <td class="xs muted wrap">{{ a.payload?.message || a.payload?.note || '' }}</td>
                  </tr>
                  <tr v-if="!(detail.anomalies || []).length"><td><div class="empty">暂无该品种异动记录</div></td></tr>
                </tbody>
              </table>
            </div>
          </div>

          <div class="panel">
            <div class="panel-head"><div class="panel-title">该品种模拟持仓</div></div>
            <div class="panel-body flush">
              <table class="tbl">
                <thead><tr><th>方向</th><th class="num">数量</th><th class="num">开仓价</th><th class="num">浮盈</th></tr></thead>
                <tbody>
                  <tr v-for="p in detail.paper_positions || []" :key="p.id">
                    <td><span class="tag" :class="p.side === 'LONG' ? 'green' : 'red'">{{ p.side }}</span></td>
                    <td class="num mono">{{ p.qty }}</td>
                    <td class="num mono">{{ fmtPrice(p.entry_price) }}</td>
                    <td class="num mono" :class="pnlClass(p.unrealized_pnl)">{{ fmtNum(p.unrealized_pnl) }}</td>
                  </tr>
                  <tr v-if="!(detail.paper_positions || []).length"><td colspan="4"><div class="empty">暂无模拟持仓</div></td></tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { del, get, post, errorText } from '@/api/client'
import { fmtCompact, fmtNum, fmtPct, fmtPrice, fmtTimeShort, pnlClass, num } from '@/utils/format'
import { toast } from '@/utils/toast'
import { onStreamEvent, session } from '@/stores/session'
import { useMarketFocus } from '@/composables/useMarketFocus'
import StateBox from '@/components/StateBox.vue'
import PriceChart from '@/components/PriceChart.vue'

const route = useRoute()
const instId = computed(() => String(route.params.instId || 'BTC-USDT'))
const bars = ['15m', '1H', '4H', '1D']
const tfs = ['15m', '1H', '4H', '1D']
const bar = ref('1H')
const featTf = ref('1H')
const evalTf = ref('1H')
const detail = ref<any>(null)
const loading = ref(true)
const error = ref('')
const candles = ref<any[]>([])
const cLoading = ref(false)
const cError = ref('')
const candlesInfo = ref('')
const wlBusy = ref(false)
const watchlisted = ref(false)
const evaluating = ref(false)
const strategyRows = ref<any[]>([])

const inst = computed(() => detail.value?.instrument)
const tk = computed(() => detail.value?.ticker)
const derived = computed(() => tk.value?.derived || {})
const chg = computed(() => derived.value.change_24h_pct)
const amp = computed(() => derived.value.amplitude_pct)
const feat = computed(() => detail.value?.features?.[featTf.value])
const featErr = computed(() => feat.value?.error || '')

const featureKeys = [
  { k: 'close', label: '收盘价' },
  { k: 'ema20', label: 'EMA20' },
  { k: 'ema50', label: 'EMA50' },
  { k: 'ema200', label: 'EMA200' },
  { k: 'rsi14', label: 'RSI(14)' },
  { k: 'macd_hist', label: 'MACD 柱' },
  { k: 'atr_pct', label: 'ATR%' },
  { k: 'adx14', label: 'ADX(14)' },
  { k: 'bb_width_pct', label: '布林带宽%' },
  { k: 'bb_percent_b', label: '布林 %B' },
  { k: 'rel_volume', label: '相对量能' },
  { k: 'roc12', label: 'ROC(12)' },
]

function regimeOf(tf: string) {
  return detail.value?.features?.[tf]?.regime?.state || '—'
}
function regimeClass(s: any) {
  const v = String(s || '')
  if (v.includes('UP')) return 'green'
  if (v.includes('DOWN')) return 'red'
  if (v.includes('RANGE')) return 'blue'
  return 'gray'
}
function regimeCode(s: any) {
  return regimeClass(s)
}

const { pushFocus } = useMarketFocus(() => ({
  ticker_inst_ids: [instId.value],
  candle_inst_id: instId.value,
  candle_bars: bars,
  books_inst_ids: [instId.value],
}))

function updateCandlesInfo() {
  const last = candles.value[candles.value.length - 1]
  const confirm = last?.confirm === 0 ? '未收盘' : '已收盘'
  candlesInfo.value = `${candles.value.length} 根 · 最新 ${fmtTimeShort(last?.time)} · 收 ${fmtPrice(last?.close)} · ${confirm}`
}

function applyTickerUpdate(p: any) {
  if (!detail.value || p.inst_id !== instId.value) return
  const t: any = { ...(detail.value.ticker || {}) }
  for (const k of ['last', 'bid_px', 'ask_px', 'open_24h', 'high_24h', 'low_24h', 'ts']) {
    if (p[k] !== undefined && p[k] !== null && p[k] !== '') t[k] = p[k]
  }
  t.source = 'ws'
  t.received_at_iso = p.received_at || t.received_at_iso
  t.exchange_ts = Number(p.ts || t.exchange_ts || 0)
  const d = { ...(t.derived || {}) }
  if (p.change_24h_pct !== undefined && p.change_24h_pct !== null) d.change_24h_pct = p.change_24h_pct
  if (p.amplitude_pct !== undefined && p.amplitude_pct !== null) d.amplitude_pct = p.amplitude_pct
  if (p.turnover_24h !== undefined && p.turnover_24h !== null) d.turnover_24h = p.turnover_24h
  if (p.spread_bps !== undefined && p.spread_bps !== null) d.spread_bps = p.spread_bps
  t.derived = d
  detail.value = { ...detail.value, stale: false, ticker: t }
}

function applyCandleUpdate(p: any) {
  if (p.inst_id !== instId.value || p.bar !== bar.value) return
  const ts = Number(p.ts)
  if (!Number.isFinite(ts)) return
  const row = {
    ts, time: p.time || new Date(ts).toISOString(), open: p.open, high: p.high, low: p.low, close: p.close,
    volume: p.volume || '', volume_ccy: p.volume_ccy || '', volume_quote: p.volume_quote || '', confirm: Number(p.confirm || 0),
  }
  const arr = candles.value.slice()
  const last = arr[arr.length - 1]
  if (last && Number(last.ts) === ts) {
    arr[arr.length - 1] = { ...last, ...row }
    candles.value = arr
  } else if (!last || ts > Number(last.ts)) {
    arr.push(row)
    if (arr.length > 500) arr.shift()
    candles.value = arr
  } else {
    // 迟到的同周期旧数据：只覆盖对应时间点，不改变顺序
    const idx = arr.findIndex((c: any) => Number(c.ts) === ts)
    if (idx >= 0) {
      arr[idx] = { ...arr[idx], ...row }
      candles.value = arr
    } else {
      return
    }
  }
  updateCandlesInfo()
}

function applyBooksUpdate(p: any) {
  if (!detail.value || p.inst_id !== instId.value) return
  const ob = { ...(detail.value.orderbook || {}) }
  ob.subscribed = true
  ob.books = { ts: p.ts, bids: p.bids || [], asks: p.asks || [], received_at: p.received_at || '' }
  ob.imbalance = p.imbalance
  detail.value = { ...detail.value, orderbook: ob }
}

async function loadAll(silent = false) {
  if (!silent) loading.value = true
  try {
    const [d, wl] = await Promise.all([
      get(`/api/v1/analysis/instruments/${encodeURIComponent(instId.value)}`),
      get('/api/v1/market/watchlist').catch(() => ({ items: [] })),
    ])
    if (d.inst_id && d.inst_id !== instId.value) return
    // 合并而不是直接覆盖：周期轮询返回的瞬间可能比 WS 推送慢几十毫秒
    const merged = detail.value && detail.value.inst_id === d.inst_id ? {
      ...d,
      ticker: detail.value.ticker?.source === 'ws' && detail.value.ticker?.received_at_iso && d.ticker?.received_at_iso && new Date(detail.value.ticker.received_at_iso).getTime() > new Date(d.ticker.received_at_iso).getTime()
        ? { ...d.ticker, ...detail.value.ticker } : d.ticker,
      orderbook: detail.value.orderbook?.books?.received_at && d.orderbook?.books?.received_at && new Date(detail.value.orderbook.books.received_at).getTime() > new Date(d.orderbook.books.received_at).getTime()
        ? detail.value.orderbook : d.orderbook,
    } : d
    detail.value = merged
    watchlisted.value = (wl.items || []).some((i: any) => i.inst_id === instId.value)
    if (featTf.value && !d.features?.[featTf.value]) featTf.value = '1H'
    error.value = ''
  } catch (e: any) {
    if (!silent) error.value = errorText(e)
  } finally {
    if (!silent) loading.value = false
  }
}

async function loadCandles(silent = false) {
  if (!silent) cLoading.value = true
  const reqInst = instId.value
  const reqBar = bar.value
  try {
    const d = await get('/api/v1/market/candles', { inst_id: reqInst, bar: reqBar, limit: 300 }, 90000)
    if (reqInst !== instId.value || reqBar !== bar.value) return
    candles.value = d.candles || []
    updateCandlesInfo()
    cError.value = ''
  } catch (e: any) {
    if (!silent) cError.value = errorText(e)
  } finally {
    if (!silent) cLoading.value = false
  }
}

async function toggleWatchlist() {
  wlBusy.value = true
  try {
    if (watchlisted.value) {
      await del(`/api/v1/market/watchlist/${encodeURIComponent(instId.value)}`)
      watchlisted.value = false
      toast('已移出自选', 'ok')
    } else {
      await post('/api/v1/market/watchlist', { inst_id: instId.value })
      watchlisted.value = true
      toast('已加入自选', 'ok')
    }
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    wlBusy.value = false
  }
}

async function evaluateAll() {
  evaluating.value = true
  try {
    const strats = await get('/api/v1/strategies')
    const rows: any[] = []
    for (const s of strats.items || []) {
      try {
        const r = await post(`/api/v1/strategies/${s.strategy_id}/evaluate`, { inst_id: instId.value, timeframe: evalTf.value })
        rows.push({ ...r, name: s.name })
      } catch (e: any) {
        rows.push({ strategy_id: s.strategy_id, name: s.name, timeframe: evalTf.value, direction: 'NONE', signal_type: 'ERROR', error: errorText(e) })
      }
    }
    strategyRows.value = rows
    toast('策略评估完成', 'ok')
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    evaluating.value = false
  }
}

let offStream: (() => void) | null = null
let detailTimer: number | undefined
let candleTimer: number | undefined

onMounted(async () => {
  offStream = onStreamEvent((evt: any) => {
    const p = evt?.payload || {}
    if (evt?.event_type === 'market.ticker.updated') applyTickerUpdate(p)
    else if (evt?.event_type === 'market.candle.updated' || evt?.event_type === 'market.candle.closed') applyCandleUpdate(p)
    else if (evt?.event_type === 'market.books.updated') applyBooksUpdate(p)
  })
  await Promise.all([loadAll(), loadCandles()])
  await pushFocus()
  // WS 是主通道；低频轮询只做断线兜底与特征/持仓等非逐笔字段刷新
  detailTimer = window.setInterval(() => loadAll(true), 8000)
  candleTimer = window.setInterval(() => loadCandles(true), 30000)
})
watch(instId, async () => {
  detail.value = null
  candles.value = []
  candlesInfo.value = ''
  strategyRows.value = []
  await Promise.all([loadAll(), loadCandles()])
  await pushFocus()
})
onUnmounted(() => {
  offStream?.()
  if (detailTimer) window.clearInterval(detailTimer)
  if (candleTimer) window.clearInterval(candleTimer)
})
</script>