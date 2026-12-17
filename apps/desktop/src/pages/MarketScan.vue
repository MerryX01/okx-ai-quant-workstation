<template>
  <div>
    <div class="page-head">
      <div>
        <h1>全市场扫描</h1>
        <div class="sub">L1 全量行情扫描 + 异动打标。覆盖 OKX USDT 现货与 USDT 永续；异动会晋级为 L3 候选并自动订阅盘口。当前页可见行通过 WS 实时推送，全市场扫描每 10 秒刷新。最近扫描：{{ fmtTime(scan?.last_scan_at) }}
          <span class="tag" :class="session.wsState === 'open' ? 'green' : 'gold'" style="margin-left: 6px">{{ session.wsState === 'open' ? 'WS 实时' : 'WS 重连中' }}</span>
        </div>
      </div>
      <div class="page-actions">
        <button class="btn" :disabled="scanning" @click="runScan('watchlist')">扫描我的自选</button>
        <button class="btn primary" :disabled="scanning" @click="runScan('all')">{{ scanning ? '扫描中…' : '全市场扫描' }}</button>
      </div>
    </div>

    <div class="grid grid-5" style="margin-bottom: 14px">
      <div class="stat-card"><div class="label">扫描品种</div><div class="value">{{ scan?.scanned ?? '—' }}</div><div class="sub">目录 {{ scan?.universe ?? '—' }} · {{ scan?.rules_version || '规则' }}</div></div>
      <div class="stat-card"><div class="label">上涨</div><div class="value up">{{ scan?.up ?? '—' }}</div><div class="sub">24H 涨跌幅 &gt; 0</div></div>
      <div class="stat-card"><div class="label">下跌</div><div class="value down">{{ scan?.down ?? '—' }}</div><div class="sub">24H 涨跌幅 &lt; 0</div></div>
      <div class="stat-card"><div class="label">平盘</div><div class="value flat">{{ scan?.flat ?? '—' }}</div><div class="sub">涨跌幅 = 0</div></div>
      <div class="stat-card accent"><div class="label">新增异动</div><div class="value" :class="(scan?.anomalies ?? 0) > 0 ? 'warn-txt' : ''">{{ scan?.anomalies ?? '—' }}</div><div class="sub">耗时 {{ scan?.elapsed_ms ?? '—' }} ms · 活跃候选 {{ candidates.length }}</div></div>
    </div>

    <div class="panel">
      <div class="panel-head">
        <div class="pills">
          <button v-for="t in tabs" :key="t.k" class="pill" :class="{ active: tab === t.k }" @click="tab = t.k">{{ t.label }}</button>
        </div>
        <div v-if="tab === 'tickers'" class="flex gap-2 items-center">
          <input v-model.trim="search" class="input" placeholder="搜索品种…" style="width: 150px" @keyup.enter="reloadTickers" />
          <select v-model="instType" class="select" @change="reloadTickers"><option value="">全部</option><option value="SPOT">SPOT</option><option value="SWAP">SWAP</option></select>
          <select v-model="sortBy" class="select" @change="reloadTickers"><option value="change">按涨跌幅</option><option value="turnover">按成交额</option><option value="amplitude">按振幅</option></select>
          <button class="btn sm" @click="reloadTickers">查询</button>
        </div>
        <div v-if="tab === 'anomalies'" class="flex gap-2 items-center">
          <select v-model="severity" class="select" @change="loadAnomalies"><option value="">全部级别</option><option value="HIGH">HIGH</option><option value="MEDIUM">MEDIUM</option><option value="LOW">LOW</option></select>
          <button class="btn sm" @click="loadAnomalies">刷新</button>
        </div>
      </div>

      <!-- 行情扫描 -->
      <div v-if="tab === 'tickers'" class="panel-body flush">
        <StateBox v-if="tkLoading && !tickers.length" loading />
        <div v-else-if="tkError" class="state-box error">{{ tkError }}</div>
        <div v-else class="table-wrap">
          <table class="tbl">
            <thead><tr><th>品种</th><th>类型</th><th class="num">最新价</th><th class="num">24H 涨跌</th><th class="num">振幅</th><th class="num">24H 成交额</th><th class="num">价差 bps</th><th>波动</th><th>异动标签</th><th>行情</th></tr></thead>
            <tbody>
              <tr v-for="t in tickers" :key="t.inst_id">
                <td><router-link :to="'/instrument/' + t.inst_id" class="strong">{{ t.inst_id }}</router-link></td>
                <td><span class="tag" :class="t.inst_type === 'SPOT' ? 'blue' : 'purple'">{{ t.inst_type }}</span></td>
                <td class="num mono">{{ fmtPrice(t.last) }}</td>
                <td class="num mono" :class="pnlClass(t.change_24h_pct)">{{ fmtPct(t.change_24h_pct) }}</td>
                <td class="num mono">{{ fmtPct(t.amplitude_pct, 2, false) }}</td>
                <td class="num mono">{{ fmtCompact(t.turnover_24h) }}</td>
                <td class="num mono">{{ fmtNum(t.spread_bps, 1) }}</td>
                <td>{{ t.volatility_level || '—' }}</td>
                <td><span v-for="tag in t.anomaly_tags || []" :key="tag" class="tag red" style="margin-right: 4px">{{ tag }}</span><span v-if="!(t.anomaly_tags || []).length" class="muted">—</span></td>
                <td><span v-if="t.stale" class="tag gold">延迟</span><span v-else class="tag green">实时</span></td>
              </tr>
              <tr v-if="!tickers.length"><td colspan="10"><div class="empty">没有匹配的行情</div></td></tr>
            </tbody>
          </table>
        </div>
        <div class="flex items-center justify-between" style="padding: 10px 14px; border-top: 1px solid var(--line)">
          <span class="xs muted">共 {{ tkTotal }} 条 · 第 {{ page }} / {{ totalPages }} 页</span>
          <div class="flex gap-2">
            <button class="btn sm" :disabled="page <= 1" @click="goPage(page - 1)">上一页</button>
            <button class="btn sm" :disabled="page >= totalPages" @click="goPage(page + 1)">下一页</button>
          </div>
        </div>
      </div>

      <!-- 异动事件 -->
      <div v-else-if="tab === 'anomalies'" class="panel-body flush">
        <div v-if="anomError" class="state-box error">{{ anomError }}</div>
        <div v-else class="table-wrap">
          <table class="tbl">
            <thead><tr><th>时间</th><th>品种</th><th>事件类型</th><th>级别</th><th>说明</th></tr></thead>
            <tbody>
              <tr v-for="a in anomalies" :key="a.id">
                <td class="mono xs">{{ fmtTime(a.created_at) }}</td>
                <td><router-link :to="'/instrument/' + a.inst_id">{{ a.inst_id }}</router-link></td>
                <td><span class="tag red">{{ a.event_type }}</span></td>
                <td><span class="tag" :class="a.severity === 'HIGH' ? 'red' : a.severity === 'MEDIUM' ? 'gold' : 'gray'">{{ a.severity }}</span></td>
                <td class="wrap small muted">{{ a.payload?.message || a.payload?.note || JSON.stringify(a.payload) }}</td>
              </tr>
              <tr v-if="!anomalies.length"><td colspan="5"><div class="empty">暂无符合条件的异动事件</div></td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 活跃候选 -->
      <div v-else class="panel-body flush">
        <table class="tbl">
          <thead><tr><th>品种</th><th>级别</th><th class="num">分数</th><th>触发原因</th><th>晋级时间</th><th>过期时间</th></tr></thead>
          <tbody>
            <tr v-for="c in candidates" :key="c.inst_id">
              <td><router-link :to="'/instrument/' + c.inst_id" class="strong">{{ c.inst_id }}</router-link></td>
              <td><span class="tag" :class="c.severity === 'HIGH' ? 'red' : 'gold'">{{ c.severity }}</span></td>
              <td class="num mono">{{ c.score }}</td>
              <td><span v-for="r in c.reasons || []" :key="r" class="tag gold" style="margin-right: 4px">{{ r }}</span></td>
              <td class="mono xs">{{ fmtTimeShort(c.promoted_at) }}</td>
              <td class="mono xs">{{ fmtTimeShort(c.expires_at_iso) }}</td>
            </tr>
            <tr v-if="!candidates.length"><td colspan="6"><div class="empty">当前无活跃候选（扫描触发异动后自动晋级）</div></td></tr>
          </tbody>
        </table>
      </div>
    </div>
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

const tabs = [{ k: 'tickers', label: '行情扫描' }, { k: 'anomalies', label: '异动事件' }, { k: 'candidates', label: '活跃候选' }]
const tab = ref('tickers')
const scan = ref<any>({})
const tickers = ref<any[]>([])
const tkTotal = ref(0)
const page = ref(1)
const pageSize = 40
const tkLoading = ref(false)
const tkError = ref('')
const search = ref('')
const instType = ref('')
const sortBy = ref('change')
const anomalies = ref<any[]>([])
const anomError = ref('')
const severity = ref('')
const candidates = ref<any[]>([])
const scanning = ref(false)

const totalPages = computed(() => Math.max(1, Math.ceil(tkTotal.value / pageSize)))

const { pushFocus } = useMarketFocus(() => ({ ticker_inst_ids: tickers.value.map((t: any) => t.inst_id) }))

function applyTickerUpdate(p: any) {
  const row = tickers.value.find((t: any) => t.inst_id === p.inst_id)
  if (!row) return
  for (const k of ['last', 'change_24h_pct', 'amplitude_pct', 'turnover_24h', 'spread_bps']) {
    if (p[k] !== undefined && p[k] !== null) row[k] = p[k]
  }
  row.stale = false
  row.source = 'ws'
  row.received_at = p.received_at || row.received_at
  row.exchange_ts = Number(p.ts || row.exchange_ts || 0)
  row.age_sec = 0
}

async function reloadTickers() {
  page.value = 1
  await loadTickers()
}
async function goPage(p: number) {
  page.value = p
  await loadTickers()
}
async function loadTickers(silent = false) {
  if (!silent) tkLoading.value = true
  try {
    const d = await get('/api/v1/market/tickers', { page: page.value, page_size: pageSize, search: search.value, inst_type: instType.value, sort_by: sortBy.value, sort_dir: 'desc' })
    tickers.value = d.items || []
    tkTotal.value = d.total ?? (d.items || []).length
    if (d.scan) scan.value = d.scan
    tkError.value = ''
    pushFocus()
  } catch (e: any) {
    if (!silent) tkError.value = errorText(e)
  } finally {
    if (!silent) tkLoading.value = false
  }
}
async function loadAnomalies() {
  try {
    const d = await get('/api/v1/analysis/anomalies', { severity: severity.value, limit: 200 })
    anomalies.value = d.items || []
    candidates.value = d.active_candidates || []
    anomError.value = ''
  } catch (e: any) {
    anomError.value = errorText(e)
  }
}
async function runScan(scope: string) {
  scanning.value = true
  try {
    const d = await post('/api/v1/analysis/scan', { scope }, 180000)
    if (scope === 'all') {
      scan.value = d.scan || {}
      toast(`全市场扫描完成：${d.scan?.scanned} 个品种，新增 ${d.scan?.anomalies} 条异动`, 'ok')
    } else {
      toast(`自选扫描完成：评估 ${d.evaluated} 项`, 'ok')
    }
    await Promise.all([loadTickers(), loadAnomalies()])
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    scanning.value = false
  }
}

let off: (() => void) | null = null
let scanTimer: number | undefined
let fallbackTimer: number | undefined

function scheduleScanRefresh() {
  if (scanTimer) window.clearTimeout(scanTimer)
  scanTimer = window.setTimeout(async () => {
    const tasks: Promise<any>[] = [loadAnomalies()]
    if (tab.value === 'tickers') tasks.push(loadTickers(true))
    await Promise.all(tasks)
  }, 700)
}

onMounted(async () => {
  off = onStreamEvent((evt: any) => {
    if (evt.event_type === 'market.ticker.updated') applyTickerUpdate(evt.payload || {})
    else if (evt.event_type === 'market.scan.completed') {
      if (evt.payload) scan.value = evt.payload
      scheduleScanRefresh()
    }
  })
  await Promise.all([loadTickers(), loadAnomalies()])
  await pushFocus()
  fallbackTimer = window.setInterval(() => {
    if (tab.value === 'tickers') loadTickers(true)
    else loadAnomalies()
  }, 20000)
})
onUnmounted(() => {
  off?.()
  if (scanTimer) window.clearTimeout(scanTimer)
  if (fallbackTimer) window.clearInterval(fallbackTimer)
})
</script>