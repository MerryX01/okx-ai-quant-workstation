<template>
  <div>
    <div class="page-head">
      <div>
        <h1>回测中心</h1>
        <div class="sub">基于真实 OKX 历史 K 线（本地归档）逐根回测 · 含手续费/滑点/资金费率 · 样本内外切分 · Walk-forward · 压力测试 · 前视偏差检查</div>
      </div>
      <div class="page-actions"><button class="btn" @click="loadRuns">刷新列表</button></div>
    </div>

    <div class="panel" style="margin-bottom: 14px">
      <div class="panel-head"><div class="panel-title">新建回测</div><span class="xs muted">历史回测不代表未来收益</span></div>
      <div class="panel-body">
        <div class="form-row">
          <div class="field"><label>策略</label><select v-model="form.strategy_id" class="select"><option v-for="s in strategies" :key="s.strategy_id" :value="s.strategy_id">{{ s.name }} ({{ s.strategy_id }})</option></select></div>
          <div class="field"><label>品种 inst_id</label><input v-model.trim="form.inst_id" class="input" list="bt-insts" placeholder="BTC-USDT-SWAP" /><datalist id="bt-insts"><option v-for="i in instOptions" :key="i.inst_id" :value="i.inst_id"></option></datalist></div>
          <div class="field" style="max-width: 100px"><label>周期</label><select v-model="form.bar" class="select"><option v-for="b in ['15m','1H','4H','1D']" :key="b" :value="b">{{ b }}</option></select></div>
          <div class="field" style="max-width: 110px"><label>K 线根数</label><input v-model.number="form.bars" type="number" min="200" max="3000" class="input" /></div>
          <div class="field" style="max-width: 120px"><label>初始资金 USDT</label><input v-model="form.initial_capital" class="input" /></div>
          <div class="field" style="max-width: 90px"><label>杠杆</label><input v-model="form.leverage" type="number" min="1" max="5" class="input" /></div>
          <div class="field" style="max-width: 100px"><label>滑点 bps</label><input v-model="form.slippage_bps" class="input" /></div>
          <label class="checkbox" style="padding-bottom: 8px"><input v-model="form.analyze" type="checkbox" /> 参数敏感性/Walk-forward</label>
          <button class="btn primary" :disabled="creating" @click="create">{{ creating ? '提交中…' : '开始回测' }}</button>
        </div>
        <div v-if="formError" class="alert error mt-2">{{ formError }}</div>
      </div>
    </div>

    <div class="panel">
      <div class="panel-head"><div class="panel-title">回测任务</div><span class="xs muted">{{ runs.length }} 条 · 点击查看报告</span></div>
      <div class="panel-body flush">
        <table class="tbl">
          <thead><tr><th>回测 ID</th><th>策略</th><th>品种</th><th>周期</th><th>状态</th><th class="num">进度</th><th class="num">净收益</th><th class="num">最大回撤</th><th class="num">交易数</th><th>门槛</th><th>创建时间</th><th></th></tr></thead>
          <tbody>
            <tr v-for="r in runs" :key="r.backtest_id" :style="current?.run?.backtest_id === r.backtest_id ? 'background: rgba(61,125,255,.08)' : ''">
              <td class="mono xs">{{ r.backtest_id }}</td>
              <td>{{ r.strategy_id }} <span class="xs muted">v{{ r.strategy_version }}</span></td>
              <td><router-link :to="'/instrument/' + r.inst_id">{{ r.inst_id }}</router-link></td>
              <td>{{ r.bar }}</td>
              <td><span class="tag" :class="statusClass(r.status)">{{ r.status }}</span></td>
              <td class="num mono">{{ Math.round((r.progress || 0) * 100) }}%</td>
              <td class="num mono" :class="pnlClass(r.summary?.net_return_pct)">{{ r.summary ? fmtPct(r.summary.net_return_pct) : '—' }}</td>
              <td class="num mono">{{ r.summary ? fmtPct(r.summary.max_drawdown_pct, 2, false) : '—' }}</td>
              <td class="num mono">{{ r.summary?.trades ?? '—' }}</td>
              <td><span v-if="r.summary?.passed === true" class="tag green">通过</span><span v-else-if="r.summary?.passed === false" class="tag red">未通过</span><span v-else class="muted">—</span></td>
              <td class="mono xs">{{ fmtTimeShort(r.created_at) }}</td>
              <td>
                <button class="btn xs" @click="openRun(r.backtest_id)">查看</button>
                <button v-if="['queued','running'].includes(r.status)" class="btn xs danger" style="margin-left: 4px" @click="cancelRun(r.backtest_id)">取消</button>
              </td>
            </tr>
            <tr v-if="!runs.length"><td colspan="12"><div class="empty">暂无回测记录，选择策略与品种开始第一次回测</div></td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <div v-if="current" style="margin-top: 14px">
      <div class="panel">
        <div class="panel-head">
          <div class="panel-title">
            回测报告 <span class="mono xs muted">{{ current.run?.backtest_id }}</span>
            <span class="tag" :class="statusClass(current.run?.status)">{{ current.run?.status }}</span>
            <span v-if="report?.quality_gates" class="tag" :class="report.quality_gates.passed ? 'green' : 'red'">观察门槛：{{ report.quality_gates.passed ? '通过' : '未通过' }}</span>
          </div>
          <div class="flex gap-2">
            <template v-if="report">
              <button class="btn sm" @click="exportReport('json')">导出 JSON</button>
              <button class="btn sm" @click="exportReport('csv')">导出 CSV</button>
              <button class="btn sm" @click="exportReport('html')">导出 HTML 报告</button>
            </template>
            <button class="btn sm" @click="openRun(current.run.backtest_id)">刷新</button>
          </div>
        </div>
        <div class="panel-body">
          <StateBox v-if="!report" :loading="current.run?.status === 'running' || current.run?.status === 'queued'" :error="current.run?.error || ''" :text="current.run?.error || '报告尚未生成'" />
          <template v-else>
            <div class="grid grid-4" style="margin-bottom: 12px">
              <div class="stat-card"><div class="label">净收益率</div><div class="value" :class="pnlClass(m.net_return_pct)">{{ fmtPct(m.net_return_pct) }}</div><div class="sub">买入持有 {{ fmtPct(m.buy_hold_return_pct) }}</div></div>
              <div class="stat-card"><div class="label">最大回撤</div><div class="value down">{{ fmtPct(m.max_drawdown_pct, 2, false) }}</div><div class="sub">夏普 {{ fmtNum(m.sharpe, 2) }}</div></div>
              <div class="stat-card"><div class="label">交易次数 / 胜率</div><div class="value">{{ m.trades ?? 0 }} <span class="muted" style="font-size: 15px">/ {{ fmtPct(m.win_rate_pct, 1, false) }}</span></div><div class="sub">盈利因子 {{ fmtNum(m.profit_factor, 2) }} · 盈亏比 {{ fmtNum(m.payoff_ratio, 2) }}</div></div>
              <div class="stat-card"><div class="label">成本合计</div><div class="value" style="font-size: 17px">{{ fmtNum(m.total_fees) }} <span class="muted">/</span> {{ fmtNum(m.total_slippage) }}</div><div class="sub">手续费 / 滑点（USDT）</div></div>
            </div>
            <div class="grid grid-2">
              <div class="stat-card">
                <div class="label">样本划分（In / Validation / Out-of-sample）</div>
                <table class="tbl" style="margin-top: 6px">
                  <thead><tr><th>区间</th><th class="num">净收益</th><th class="num">最大回撤</th><th class="num">交易</th><th class="num">盈利因子</th></tr></thead>
                  <tbody><tr v-for="k in ['in_sample', 'validation', 'out_of_sample']" :key="k">
                    <td>{{ k }}</td>
                    <td class="num mono" :class="pnlClass(report.splits?.[k]?.net_return_pct)">{{ fmtPct(report.splits?.[k]?.net_return_pct) }}</td>
                    <td class="num mono">{{ fmtPct(report.splits?.[k]?.max_drawdown_pct, 2, false) }}</td>
                    <td class="num mono">{{ report.splits?.[k]?.trades ?? '—' }}</td>
                    <td class="num mono">{{ fmtNum(report.splits?.[k]?.profit_factor, 2) }}</td>
                  </tr></tbody>
                </table>
              </div>
              <div class="stat-card">
                <div class="label">观察门槛明细</div>
                <table class="tbl" style="margin-top: 6px">
                  <tbody><tr v-for="(v, k) in report.quality_gates?.items || {}" :key="k">
                    <td class="xs">{{ k }}</td>
                    <td class="right"><span class="tag" :class="gateOk(v) ? 'green' : 'red'">{{ gateOk(v) ? '通过' : '未通过' }}</span></td>
                  </tr></tbody>
                </table>
              </div>
            </div>
            <div class="grid grid-3 mt-3">
              <div class="stat-card"><div class="label">前视偏差检查</div><div class="value" style="font-size: 17px" :class="report.lookahead?.passed ? 'up' : 'down'">{{ report.lookahead?.passed ? '通过' : '未通过' }}</div><div class="sub">执行审计违规 {{ report.execution_audit?.checked ?? 0 }} 笔中 {{ report.execution_audit?.violations?.length ?? 0 }} 条</div></div>
              <div class="stat-card"><div class="label">压力测试</div><div class="value" style="font-size: 17px" :class="pnlClass(report.stress?.metrics?.net_return_pct)">{{ fmtPct(report.stress?.metrics?.net_return_pct) }}</div><div class="sub">双倍成本情景 · 交易 {{ report.stress?.metrics?.trades ?? '—' }} 笔</div></div>
              <div class="stat-card"><div class="label">Walk-forward</div><div class="value" style="font-size: 17px" :class="wfInfo.cls">{{ wfInfo.title }}</div><div class="sub">{{ wfInfo.sub }}</div></div>
            </div>
          </template>
        </div>
      </div>

      <template v-if="report">
        <div class="panel">
          <div class="panel-head"><div class="panel-title">权益曲线 <span class="hint">USDT</span></div><span class="xs muted">{{ equity.length }} 个采样点</span></div>
          <div class="panel-body">
            <StateBox v-if="!equity.length" loading />
            <PriceChart v-else :points="equity" kind="area" />
          </div>
        </div>
        <div class="panel">
          <div class="panel-head">
            <div class="panel-title">Monte Carlo 交易序列压力测试 <span class="hint">参考 Jesse Monte Carlo</span></div>
            <div class="flex gap-2 items-center">
              <select v-model="mcMethod" class="select" style="width: 150px" @change="mc = null">
                <option value="bootstrap">有放回重采样</option>
                <option value="shuffle">交易顺序重排</option>
              </select>
              <button class="btn sm" :disabled="mcLoading || reportLoading || !trades.length" @click="runMonteCarlo">{{ mcLoading ? '模拟中…' : '运行 Monte Carlo' }}</button>
            </div>
          </div>
          <div class="panel-body">
            <div v-if="!trades.length" class="xs muted">该回测没有已平仓交易，无法做交易序列重排模拟。</div>
            <div v-else-if="!mc" class="xs muted">把历史逐笔净盈亏按“有放回重采样”或“交易顺序重排”重复 1000 次，观察同样一组交易在不同顺序下的收益与最大回撤分布；不重算仓位与手续费。</div>
            <template v-else>
              <div class="grid grid-4" style="margin-bottom: 10px">
                <div class="stat-card" style="padding: 10px 12px"><div class="label">正收益概率</div><div class="value" style="font-size: 19px" :class="mc.prob_profit_pct >= 50 ? 'up' : 'down'">{{ fmtNum(mc.prob_profit_pct, 1) }}%</div><div class="sub">{{ mc.simulations }} 次 · {{ mc.method === 'shuffle' ? '顺序重排' : '有放回重采样' }} · 种子 {{ mc.seed }}</div></div>
                <div class="stat-card" style="padding: 10px 12px"><div class="label">最终收益分布</div><div class="value" style="font-size: 17px">{{ fmtPct(mc.final_return_pct?.p50) }}</div><div class="sub">P5 {{ fmtPct(mc.final_return_pct?.p5) }} · P95 {{ fmtPct(mc.final_return_pct?.p95) }}</div></div>
                <div class="stat-card" style="padding: 10px 12px"><div class="label">最大回撤分布</div><div class="value" style="font-size: 17px" :class="'down'">{{ fmtNum(mc.max_drawdown_pct?.p50, 2) }}%</div><div class="sub">P95 {{ fmtNum(mc.max_drawdown_pct?.p95, 2) }}% · 最差 {{ fmtNum(mc.max_drawdown_pct?.worst, 2) }}%</div></div>
                <div class="stat-card" style="padding: 10px 12px"><div class="label">回撤 ≥ {{ mc.ruin_dd_pct }}% 概率</div><div class="value" style="font-size: 19px" :class="mc.prob_ruin_pct >= 10 ? 'down' : ''">{{ fmtNum(mc.prob_ruin_pct, 1) }}%</div><div class="sub">原始 {{ fmtPct(mc.actual?.final_return_pct) }} · 回撤 {{ fmtNum(mc.actual?.max_drawdown_pct, 2) }}%</div></div>
              </div>
              <div class="xs muted" style="margin-bottom: 6px">收益分布直方图（{{ mc.histogram?.length || 0 }} 个区间）</div>
              <div style="display: flex; flex-direction: column; gap: 4px">
                <div v-for="(h, i) in mc.histogram || []" :key="i" class="flex items-center gap-2">
                  <span class="mono xs muted" style="width: 118px; text-align: right">{{ fmtNum(h.from, 1) }}% ~ {{ fmtNum(h.to, 1) }}%</span>
                  <div style="flex: 1; background: var(--bg-3, #eef1f5); height: 12px; border-radius: 3px; overflow: hidden">
                    <div :style="{ width: histWidth(h.count), height: '100%', background: h.to > 0 ? 'var(--up, #16a34a)' : 'var(--down, #dc2626)' }"></div>
                  </div>
                  <span class="mono xs muted" style="width: 44px">{{ h.count }} 次</span>
                </div>
              </div>
              <div class="xs muted mt-2">{{ mc.note }}</div>
            </template>
          </div>
        </div>
        <div class="panel">
          <div class="panel-head"><div class="panel-title">逐笔交易明细</div><span class="xs muted">{{ trades.length }} 笔</span></div>
          <div class="panel-body flush">
            <div class="table-wrap" style="max-height: 420px; overflow-y: auto">
              <table class="tbl">
                <thead><tr><th>#</th><th>方向</th><th>入场时间</th><th class="num">入场价</th><th>出场时间</th><th class="num">出场价</th><th class="num">数量</th><th class="num">手续费</th><th class="num">资金费</th><th class="num">净盈亏</th><th class="num">收益率</th><th>出场原因</th><th class="num">持仓K线</th></tr></thead>
                <tbody>
                  <tr v-for="(t, i) in trades" :key="t.trade_id || i">
                    <td>{{ i + 1 }}</td>
                    <td><span class="tag" :class="t.direction === 'LONG' ? 'green' : 'red'">{{ t.direction }}</span></td>
                    <td class="mono xs">{{ fmtTimeShort(t.entry_time) }}</td>
                    <td class="num mono">{{ fmtPrice(t.entry_price) }}</td>
                    <td class="mono xs">{{ fmtTimeShort(t.exit_time) }}</td>
                    <td class="num mono">{{ fmtPrice(t.exit_price) }}</td>
                    <td class="num mono">{{ fmtNum(t.qty, 4) }}</td>
                    <td class="num mono">{{ fmtNum(t.fee_entry, 2) }}</td>
                    <td class="num mono">{{ fmtNum(t.funding, 2) }}</td>
                    <td class="num mono" :class="pnlClass(t.pnl)">{{ fmtNum(t.pnl) }}</td>
                    <td class="num mono" :class="pnlClass(t.pnl_pct)">{{ fmtPct(t.pnl_pct) }}</td>
                    <td>{{ t.exit_reason }}</td>
                    <td class="num mono">{{ t.bars_held }}</td>
                  </tr>
                  <tr v-if="!trades.length"><td colspan="13"><div class="empty">该区间内未产生交易</div></td></tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { get, post, errorText } from '@/api/client'
import { fmtNum, fmtPct, fmtPrice, fmtTimeShort, pnlClass } from '@/utils/format'
import { toast } from '@/utils/toast'
import StateBox from '@/components/StateBox.vue'
import PriceChart from '@/components/PriceChart.vue'

const strategies = ref<any[]>([])
const instOptions = ref<any[]>([])
const runs = ref<any[]>([])
const current = ref<any>(null)
const trades = ref<any[]>([])
const equity = ref<any[]>([])
const creating = ref(false)
const formError = ref('')
const mc = ref<any>(null)
const mcLoading = ref(false)
const mcMethod = ref('bootstrap')
const reportLoading = ref(false)
let openSeq = 0
let pollTimer: number | undefined

const form = reactive({ strategy_id: 'breakout', inst_id: 'BTC-USDT-SWAP', bar: '1H', bars: 500, initial_capital: '10000', leverage: 1, slippage_bps: '5', analyze: true })

const report = computed(() => current.value?.report || null)
const m = computed<any>(() => report.value?.metrics || {})
const wfInfo = computed(() => {
  const s = report.value?.walk_forward?.summary
  if (!s) return { title: '未启用', sub: '新建回测时勾选分析可启用', cls: '' }
  if (!s.windows) {
    const need = (Number(s.train_bars) || 0) + (Number(s.test_bars) || 0)
    const have = Number(report.value?.data?.bars) || 0
    return { title: '窗口不足', sub: `每个窗口需 ${need} 根 K 线（当前 ${have} 根），请增大 K 线根数`, cls: 'muted' }
  }
  const avg = Number(s.oos_avg_return_pct) || 0
  return {
    title: `样本外均值 ${fmtPct(avg)}`,
    sub: `窗口 ${s.windows} · 正收益 ${s.oos_positive_windows ?? 0}/${s.windows} · OOS 交易 ${s.oos_trades ?? '—'} 笔`,
    cls: pnlClass(avg),
  }
})

function statusClass(s: any) {
  return s === 'completed' ? 'green' : s === 'failed' ? 'red' : s === 'cancelled' ? 'gray' : s === 'running' ? 'blue' : 'gold'
}
function gateOk(v: any): boolean {
  if (typeof v === 'boolean') return v
  if (v && typeof v === 'object') return !!(v.passed ?? v.ok ?? v.pass)
  return !!v
}

async function loadRuns() {
  try {
    const d = await get('/api/v1/backtests', { limit: 50 })
    runs.value = d.items || []
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

async function create() {
  creating.value = true
  formError.value = ''
  try {
    const body = {
      strategy_id: form.strategy_id, inst_id: form.inst_id.toUpperCase(), bar: form.bar, bars: Number(form.bars) || 500,
      initial_capital: String(form.initial_capital), leverage: Number(form.leverage) || 1, slippage_bps: String(form.slippage_bps || '5'),
      analyze: !!form.analyze, walk_forward: !!form.analyze,
    }
    const r = await post('/api/v1/backtests', body)
    toast(`回测已提交：${r.backtest_id}`, 'ok')
    await loadRuns()
    await openRun(r.backtest_id)
  } catch (e: any) {
    formError.value = errorText(e)
    toast(formError.value, 'err')
  } finally {
    creating.value = false
  }
}

function schedulePoll() {
  if (pollTimer) window.clearTimeout(pollTimer)
  const st = current.value?.run?.status
  if (st === 'queued' || st === 'running') {
    pollTimer = window.setTimeout(async () => {
      if (current.value?.run?.backtest_id) {
        await refreshCurrent(true)
        schedulePoll()
      }
    }, 1200)
  }
}

async function refreshCurrent(silent = false) {
  const id = current.value?.run?.backtest_id
  if (!id) return
  try {
    const d = await get(`/api/v1/backtests/${id}`)
    if (current.value?.run?.backtest_id !== id) return
    current.value = d
    if (d.report) {
      const [tr, eq] = await Promise.all([get(`/api/v1/backtests/${id}/trades`), get(`/api/v1/backtests/${id}/equity`, { max_points: 1200 })])
      if (current.value?.run?.backtest_id !== id) return
      trades.value = tr.items || []
      equity.value = (eq.items || []).map((p: any) => ({ time: p.ts ?? p.time, value: Number(p.equity ?? p.value) }))
      loadRuns()
    } else if (!silent) {
      trades.value = []
      equity.value = []
    }
  } catch (e: any) {
    if (!silent) toast(errorText(e), 'err')
  }
}

async function openRun(id: string) {
  if (pollTimer) window.clearTimeout(pollTimer)
  const seq = ++openSeq
  reportLoading.value = true
  mc.value = null
  trades.value = []
  equity.value = []
  try {
    const d = await get(`/api/v1/backtests/${id}`)
    if (seq !== openSeq) return
    current.value = d
    if (d.report) {
      const [tr, eq] = await Promise.all([get(`/api/v1/backtests/${id}/trades`), get(`/api/v1/backtests/${id}/equity`, { max_points: 1200 })])
      if (seq !== openSeq) return
      trades.value = tr.items || []
      equity.value = (eq.items || []).map((p: any) => ({ time: p.ts ?? p.time, value: Number(p.equity ?? p.value) }))
      loadRuns()
    } else {
      schedulePoll()
    }
  } catch (e: any) {
    if (seq === openSeq) toast(errorText(e), 'err')
  } finally {
    if (seq === openSeq) reportLoading.value = false
  }
}

function histWidth(count: number): string {
  const counts = (mc.value?.histogram || []).map((x: any) => Number(x.count) || 0)
  const maxCount = Math.max(1, ...counts)
  return Math.max(1, (Number(count) || 0) / maxCount * 100).toFixed(1) + '%'
}

async function runMonteCarlo() {
  const id = current.value?.run?.backtest_id
  if (!id || reportLoading.value) return
  mcLoading.value = true
  try {
    const res = await get(`/api/v1/backtests/${id}/monte-carlo`, { simulations: 1000, method: mcMethod.value, seed: 42, ruin_dd_pct: 20 })
    // 防止请求返回时用户已经切到别的回测，造成面板数据串报告
    if (current.value?.run?.backtest_id !== id) return
    mc.value = res
    toast(`Monte Carlo 完成：正收益概率 ${mc.value.prob_profit_pct}%`, 'ok')
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    mcLoading.value = false
  }
}

async function cancelRun(id: string) {
  try {
    await post(`/api/v1/backtests/${id}/cancel`)
    toast('已请求取消', 'ok')
    await loadRuns()
    if (current.value?.run?.backtest_id === id) await refreshCurrent()
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

async function exportReport(fmt: string) {
  const id = current.value?.run?.backtest_id
  if (!id) return
  try {
    const d = await get(`/api/v1/backtests/${id}/export`, { format: fmt })
    const blob = new Blob([d.content || ''], { type: fmt === 'json' ? 'application/json' : fmt === 'csv' ? 'text/csv' : 'text/html' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = d.filename || `backtest_${id}.${fmt}`
    document.body.appendChild(a)
    a.click()
    a.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 3000)
    toast('已导出 ' + (d.filename || fmt), 'ok')
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

onMounted(async () => {
  await loadRuns()
  // 默认展开最近一条已完成回测，避免页面只剩空白表单
  const first = runs.value.find((r) => r.status === 'completed') || runs.value[0]
  if (first) await openRun(first.backtest_id)
  try {
    const [ss, inst] = await Promise.all([get('/api/v1/strategies'), get('/api/v1/market/instruments', { page_size: 30, search: 'BTC' })])
    strategies.value = ss.items || []
    const inst2 = await get('/api/v1/market/instruments', { page_size: 40, search: 'ETH' })
    instOptions.value = [...(inst.items || []), ...(inst2.items || [])]
  } catch {
    /* non-blocking */
  }
})
onUnmounted(() => pollTimer && window.clearTimeout(pollTimer))
</script>