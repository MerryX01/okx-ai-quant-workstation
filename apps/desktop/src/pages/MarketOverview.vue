<template>
  <div>
    <div class="page-head">
      <div>
        <h1>市场总览</h1>
        <div class="sub">
          OKX 公开行情 · USDT 现货与 USDT 永续 · 最近扫描 {{ fmtTime(ms?.scan?.last_scan_at) }}
          <span v-if="ms?.scan?.elapsed_ms">（{{ ms.scan.elapsed_ms }}ms）</span>
          <span class="tag" :class="session.wsState === 'open' ? 'green' : 'gold'" style="margin-left: 6px">{{ session.wsState === 'open' ? 'WS 实时同步' : 'WS 重连中' }}</span>
        </div>
      </div>
      <div class="page-actions">
        <button class="btn" :disabled="!!busy" @click="refreshInstruments">{{ busy === 'inst' ? '同步中…' : '刷新品种目录' }}</button>
        <button class="btn primary" :disabled="!!busy" @click="runScan">{{ busy === 'scan' ? '扫描中…' : '立即全市场扫描' }}</button>
      </div>
    </div>

    <StateBox v-if="loading && !ms" loading loading-text="正在加载市场快照…" />
    <div v-else-if="error && !ms" class="alert error">{{ error }}</div>
    <template v-else-if="ms">
      <div class="grid grid-5" style="margin-bottom: 14px">
        <div class="stat-card accent">
          <div class="label">扫描覆盖品种</div>
          <div class="value">{{ ms.scan?.scanned ?? '—' }}</div>
          <div class="sub">目录共 {{ ms.universe_count }} · 自选 {{ ms.watchlist_count }}</div>
        </div>
        <div class="stat-card">
          <div class="label">24H 涨跌分布</div>
          <div class="value"><span class="up">{{ ms.distribution?.up ?? 0 }}</span> <span class="muted" style="font-size: 15px">/</span> <span class="down">{{ ms.distribution?.down ?? 0 }}</span> <span class="muted" style="font-size: 15px">/</span> <span class="flat">{{ ms.distribution?.flat ?? 0 }}</span></div>
          <div class="sub">上涨 / 下跌 / 平盘</div>
        </div>
        <div class="stat-card">
          <div class="label">活跃异动候选</div>
          <div class="value">{{ ms.candidates?.length ?? 0 }}</div>
          <div class="sub">近 15 条异动事件 {{ ms.anomalies_recent?.length ?? 0 }} 条</div>
        </div>
        <div class="stat-card">
          <div class="label">模拟盘总权益</div>
          <div class="value">{{ fmtNum(ms.paper_equity) }}</div>
          <div class="sub">USDT · 浮动盈亏 {{ fmtNum(ms.paper_unrealized) }}</div>
        </div>
        <div class="stat-card">
          <div class="label">全局风控</div>
          <div class="value" :class="ms.risk?.halted ? 'down' : 'up'">{{ ms.risk?.halted ? '已熔断' : ms.risk?.status || '—' }}</div>
          <div class="sub">{{ ms.risk?.halted ? (ms.risk?.halt_reason || '需人工确认恢复') : '策略运行 ' + (ms.strategies?.running ?? 0) + ' / ' + (ms.strategies?.total ?? 0) }}</div>
        </div>
      </div>

      <div class="grid grid-3" style="margin-bottom: 14px">
        <div class="panel">
          <div class="panel-head"><div class="panel-title">基准品种</div><span class="xs up">WS 实时</span></div>
          <div class="panel-body flush">
            <table class="tbl">
              <thead><tr><th>品种</th><th class="num">最新价</th><th class="num">24H</th><th class="num">24H 成交额</th></tr></thead>
              <tbody>
                <tr v-for="r in ms.references || []" :key="r.inst_id">
                  <td><router-link :to="'/instrument/' + r.inst_id" class="strong">{{ r.inst_id }}</router-link> <span v-if="r.stale" class="tag gold">陈旧</span></td>
                  <td class="num mono">{{ fmtPrice(r.last) }}</td>
                  <td class="num mono" :class="pnlClass(r.change_24h_pct)">{{ fmtPct(r.change_24h_pct) }}</td>
                  <td class="num mono">{{ fmtCompact(r.turnover_24h) }}</td>
                </tr>
                <tr v-if="!(ms.references || []).length"><td colspan="4"><div class="empty">暂无基准行情</div></td></tr>
              </tbody>
            </table>
          </div>
        </div>
        <div class="panel">
          <div class="panel-head"><div class="panel-title">24H 涨幅榜</div><span class="xs up">TOP {{ (ms.top_gainers || []).length }} · WS 实时</span></div>
          <div class="panel-body flush">
            <table class="tbl">
              <thead><tr><th>品种</th><th class="num">最新价</th><th class="num">24H 涨跌</th></tr></thead>
              <tbody>
                <tr v-for="g in ms.top_gainers || []" :key="g.inst_id">
                  <td><router-link :to="'/instrument/' + g.inst_id">{{ g.inst_id }}</router-link></td>
                  <td class="num mono">{{ fmtPrice(g.last) }}</td>
                  <td class="num mono up">{{ fmtPct(g.change_24h_pct) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
        <div class="panel">
          <div class="panel-head"><div class="panel-title">24H 跌幅榜</div><span class="xs down">TOP {{ (ms.top_losers || []).length }} · WS 实时</span></div>
          <div class="panel-body flush">
            <table class="tbl">
              <thead><tr><th>品种</th><th class="num">最新价</th><th class="num">24H 涨跌</th></tr></thead>
              <tbody>
                <tr v-for="g in ms.top_losers || []" :key="g.inst_id">
                  <td><router-link :to="'/instrument/' + g.inst_id">{{ g.inst_id }}</router-link></td>
                  <td class="num mono">{{ fmtPrice(g.last) }}</td>
                  <td class="num mono down">{{ fmtPct(g.change_24h_pct) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head">
          <div class="panel-title">成交额排行 <span class="hint">显示 1H 内 {{ pkLastIso }}</span></div>
          <div class="flex gap-2 items-center">
            <input v-model.trim="search" class="input" placeholder="搜索 BTC / eth…" style="width: 170px" @keyup.enter="loadTickers()" />
            <select v-model="instType" class="select" @change="loadTickers()">
              <option value="">全部类型</option>
              <option value="SPOT">SPOT 现货</option>
              <option value="SWAP">SWAP 永续</option>
            </select>
            <button class="btn sm" :disabled="tkLoading" @click="loadTickers()">{{ tkLoading ? '刷新中…' : '刷新' }}</button>
          </div>
        </div>
        <div class="panel-body flush">
          <StateBox v-if="tkLoading && !tickers.length" loading loading-text="加载行情列表…" />
          <div v-else-if="tkError" class="state-box error">{{ tkError }}</div>
          <div v-else class="table-wrap">
            <table class="tbl">
              <thead><tr><th>品种</th><th>类型</th><th class="num">最新价</th><th class="num">24H 涨跌</th><th class="num">振幅</th><th class="num">24H 成交额</th><th class="num">价差 bps</th><th>标签</th><th>状态</th></tr></thead>
              <tbody>
                <tr v-for="t in tickers" :key="t.inst_id">
                  <td><router-link :to="'/instrument/' + t.inst_id" class="strong">{{ t.inst_id }}</router-link></td>
                  <td><span class="tag" :class="t.inst_type === 'SPOT' ? 'blue' : 'purple'">{{ t.inst_type }}</span></td>
                  <td class="num mono">{{ fmtPrice(t.last) }}</td>
                  <td class="num mono" :class="pnlClass(t.change_24h_pct)">{{ fmtPct(t.change_24h_pct) }}</td>
                  <td class="num mono">{{ fmtPct(t.amplitude_pct, 2, false) }}</td>
                  <td class="num mono">{{ fmtCompact(t.turnover_24h) }}</td>
                  <td class="num mono">{{ fmtNum(t.spread_bps, 1) }}</td>
                  <td><span v-for="tag in t.anomaly_tags" :key="tag" class="tag red" style="margin-right: 4px">{{ tag }}</span></td>
                  <td>
                    <span v-if="t.stale" class="tag gold">延迟</span>
                    <span v-else class="tag green">实时</span>
                    <span v-if="!t.tradable" class="tag gray" style="margin-left: 4px">{{ t.state }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div class="panel" style="margin-top: 14px">
        <div class="panel-head"><div class="panel-title">最近异动事件</div><router-link to="/scan" class="xs">查看全部 →</router-link></div>
        <div class="panel-body flush">
          <table class="tbl">
            <thead><tr><th>时间</th><th>品种</th><th>类型</th><th>级别</th><th>说明</th></tr></thead>
            <tbody>
              <tr v-for="a in (ms.anomalies_recent || []).slice(0, 8)" :key="a.id">
                <td class="mono xs">{{ fmtTimeShort(a.created_at) }}</td>
                <td><router-link :to="'/instrument/' + a.inst_id">{{ a.inst_id }}</router-link></td>
                <td><span class="tag red">{{ a.event_type }}</span></td>
                <td>{{ a.severity }}</td>
                <td class="wrap small muted">{{ a.payload?.message || a.payload?.note || JSON.stringify(a.payload).slice(0, 120) }}</td>
              </tr>
              <tr v-if="!(ms.anomalies_recent || []).length"><td colspan="5"><div class="empty">暂无扫描异动记录</div></td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </template>
    <div v-if="error && ms" class="alert warn" style="margin-top: 12px">{{ error }}</div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { get, post, errorText } from '@/api/client'
import { onStreamEvent, session } from '@/stores/session'
import { useMarketFocus } from '@/composables/useMarketFocus'
import { fmtCompact, fmtNum, fmtPct, fmtPrice, fmtTime, fmtTimeShort, pnlClass } from '@/utils/format'
import { toast } from '@/utils/toast'
import StateBox from '@/components/StateBox.vue'

const ms = ref<any>(null)
const loading = ref(true)
const error = ref('')
const busy = ref('')
const tickers = ref<any[]>([])
const tkLoading = ref(false)
const tkError = ref('')
const search = ref('')
const instType = ref('')
let timer: number | undefined
let off: (() => void) | undefined
let scanTimer: number | undefined

const pkLastIso = computed(() => fmtTime(ms.value?.scan?.last_scan_at))

const { pushFocus } = useMarketFocus(() => ({
  ticker_inst_ids: [
    ...tickers.value.map((t: any) => t.inst_id),
    ...((ms.value?.references || []).map((r: any) => r.inst_id)),
    ...((ms.value?.top_gainers || []).map((g: any) => g.inst_id)),
    ...((ms.value?.top_losers || []).map((g: any) => g.inst_id)),
  ],
}))

function applyTickerUpdate(p: any) {
  const row = tickers.value.find((t: any) => t.inst_id === p.inst_id)
  if (row) {
    for (const k of ['last', 'change_24h_pct', 'amplitude_pct', 'turnover_24h', 'spread_bps']) {
      if (p[k] !== undefined && p[k] !== null) row[k] = p[k]
    }
    row.stale = false
    row.source = 'ws'
    row.received_at = p.received_at || row.received_at
    row.exchange_ts = Number(p.ts || row.exchange_ts || 0)
    row.age_sec = 0
  }
  if (!ms.value) return
  const ref = (ms.value.references || []).find((r: any) => r.inst_id === p.inst_id)
  if (ref) {
    if (p.last !== undefined) ref.last = p.last
    if (p.change_24h_pct !== undefined) ref.change_24h_pct = p.change_24h_pct
    if (p.turnover_24h !== undefined) ref.turnover_24h = p.turnover_24h
    ref.stale = false
  }
  for (const list of [ms.value.top_gainers || [], ms.value.top_losers || []]) {
    const item = list.find((g: any) => g.inst_id === p.inst_id)
    if (item) {
      if (p.last !== undefined) item.last = p.last
      if (p.change_24h_pct !== undefined) item.change_24h_pct = p.change_24h_pct
    }
  }
}

async function loadState(silent = false) {
  try {
    ms.value = await get('/api/v1/analysis/market-state')
    error.value = ''
    pushFocus()
  } catch (e: any) {
    if (!silent) error.value = errorText(e)
  } finally {
    loading.value = false
  }
}

async function loadTickers(silent = false) {
  if (!silent) tkLoading.value = true
  try {
    const d = await get('/api/v1/market/tickers', { page: 1, page_size: 30, sort_by: 'turnover', sort_dir: 'desc', search: search.value, inst_type: instType.value })
    tickers.value = d.items || []
    tkError.value = ''
    pushFocus()
  } catch (e: any) {
    if (!silent) tkError.value = errorText(e)
  } finally {
    if (!silent) tkLoading.value = false
  }
}

async function refreshInstruments() {
  busy.value = 'inst'
  try {
    const d = await post('/api/v1/market/instruments/refresh')
    toast(`品种目录已同步：SPOT ${d.spot_count} / SWAP ${d.swap_count}`, 'ok')
    await Promise.all([loadState(), loadTickers()])
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    busy.value = ''
  }
}

async function runScan() {
  busy.value = 'scan'
  try {
    const d = await post('/api/v1/analysis/scan', { scope: 'all' }, 180000)
    toast(`扫描完成：${d.scan?.scanned} 个品种，发现 ${d.scan?.anomalies} 条异动`, 'ok')
    await Promise.all([loadState(), loadTickers()])
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    busy.value = ''
  }
}

function scheduleScanRefresh() {
  if (scanTimer) window.clearTimeout(scanTimer)
  scanTimer = window.setTimeout(async () => {
    await Promise.all([loadState(true), loadTickers(true)])
  }, 800)
}

onMounted(async () => {
  await Promise.all([loadState(), loadTickers()])
  await pushFocus()
  timer = window.setInterval(() => loadState(true), 15000)
  off = onStreamEvent((evt: any) => {
    if (evt.event_type === 'market.ticker.updated') applyTickerUpdate(evt.payload || {})
    else if (evt.event_type === 'market.scan.completed') scheduleScanRefresh()
  })
})
onUnmounted(() => {
  if (timer) window.clearInterval(timer)
  if (scanTimer) window.clearTimeout(scanTimer)
  off?.()
})
</script>