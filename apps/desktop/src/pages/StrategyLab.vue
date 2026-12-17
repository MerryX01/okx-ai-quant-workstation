<template>
  <div>
    <div class="page-head">
      <div>
        <h1>策略实验室</h1>
        <div class="sub">4 个内置研究策略 · 仅用于研究与本地模拟运行（RESEARCH_AND_PAPER_ONLY），不会向交易所发送任何订单</div>
      </div>
      <div class="page-actions"><button class="btn" @click="loadList">刷新</button></div>
    </div>

    <div class="grid grid-4" style="margin-bottom: 14px">
      <div v-for="s in strategies" :key="s.strategy_id" class="stat-card" style="cursor: pointer" :style="selectedId === s.strategy_id ? 'border-color: var(--accent); box-shadow: 0 0 0 1px rgba(61,125,255,.35)' : ''" @click="select(s.strategy_id)">
        <div class="flex items-center justify-between">
          <span class="strong">{{ s.name }}</span>
          <span class="tag" :class="s.state?.status === 'running' ? 'green' : 'gray'">{{ s.state?.status === 'running' ? '运行中' : '已暂停' }}</span>
        </div>
        <div class="xs muted" style="margin: 7px 0; line-height: 1.5; min-height: 34px">{{ s.description }}</div>
        <div class="flex items-center justify-between xs muted">
          <span>v{{ s.version }} · {{ s.family }} · {{ s.state?.timeframe }}</span>
          <span>信号 {{ s.signal_count ?? 0 }} · 版本 {{ s.version_count ?? 0 }}</span>
        </div>
      </div>
    </div>

    <StateBox v-if="loading && !detail" loading loading-text="加载策略详情…" />
    <div v-else-if="error && !detail" class="alert error">{{ error }}</div>
    <template v-else-if="detail">
      <div class="panel">
        <div class="panel-head">
          <div class="panel-title">
            {{ detail.name }} <span class="tag blue">v{{ detail.version }}</span>
            <span class="tag" :class="detail.state?.status === 'running' ? 'green' : 'gray'">{{ detail.state?.status === 'running' ? '运行中' : '已暂停' }}</span>
            <span class="tag gray">{{ detail.strategy_id }}</span>
          </div>
          <div class="flex gap-2">
            <button v-if="detail.state?.status !== 'running'" class="btn sm primary" :disabled="acting" @click="toggleRun(true)">启动策略</button>
            <button v-else class="btn sm warn" :disabled="acting" @click="toggleRun(false)">暂停策略</button>
          </div>
        </div>
        <div class="panel-body">
          <div class="xs muted" style="line-height: 1.65; margin-bottom: 10px">{{ detail.description }}</div>
          <div class="grid grid-4">
            <div class="stat-card" style="padding: 10px 12px"><div class="label">当前周期</div><div class="mono strong">{{ detail.state?.timeframe }}</div></div>
            <div class="stat-card" style="padding: 10px 12px"><div class="label">监控品种</div><div class="mono strong" style="font-size: 13px">{{ (detail.state?.inst_ids || []).join(', ') || '未绑定' }}</div></div>
            <div class="stat-card" style="padding: 10px 12px"><div class="label">活跃版本</div><div class="mono strong">{{ detail.state?.active_version || '—' }}</div></div>
            <div class="stat-card" style="padding: 10px 12px"><div class="label">代码指纹</div><div class="mono strong" style="font-size: 12px">{{ (detail.state?.code_hash || '').slice(0, 16) || '—' }}</div></div>
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head">
          <div class="pills">
            <button v-for="t in tabs" :key="t.k" class="pill" :class="{ active: tab === t.k }" @click="tab = t.k">{{ t.label }}</button>
          </div>
          <div class="flex gap-2 items-center">
            <input v-model.trim="evalInst" class="input" placeholder="评估品种 如 BTC-USDT" style="width: 170px" />
            <button class="btn sm" :disabled="evaluating" @click="evaluate">{{ evaluating ? '评估中…' : '立即评估一次' }}</button>
          </div>
        </div>

        <!-- 参数配置 -->
        <div v-if="tab === 'config'" class="panel-body">
          <div v-if="evalResult" class="alert info mb-2" style="margin-bottom: 12px">
            最近评估：{{ evalResult.inst_id }} · {{ evalResult.timeframe }} →
            <b :class="evalResult.direction === 'LONG' ? 'up' : evalResult.direction === 'SHORT' ? 'down' : ''">{{ evalResult.direction }}</b>
            （{{ evalResult.signal_type }}）{{ evalResult.explanation || '' }}
          </div>
          <div class="grid grid-4">
            <div v-for="f in detail.param_schema || []" :key="f.name" class="field">
              <label :title="f.name">{{ f.label || f.name }} <span class="muted">({{ f.name }})</span></label>
              <input v-if="f.type === 'int' || f.type === 'float'" v-model.number="editConfig[f.name]" type="number" class="input" :min="f.min" :max="f.max" :step="f.type === 'int' ? 1 : 'any'" />
              <select v-else-if="f.type === 'bool'" v-model="editConfig[f.name]" class="select"><option :value="true">true</option><option :value="false">false</option></select>
              <input v-else v-model="editConfig[f.name]" class="input" />
              <span v-if="f.type === 'int' || f.type === 'float'" class="xs muted">范围 {{ f.min ?? '—' }} ~ {{ f.max ?? '—' }}</span>
              <span v-else class="xs muted">&nbsp;</span>
            </div>
          </div>
          <div class="divider"></div>
          <div class="form-row">
            <div class="field" style="max-width: 130px">
              <label>运行周期</label>
              <select v-model="editTf" class="select"><option v-for="b in bars" :key="b" :value="b">{{ b }}</option></select>
            </div>
            <div class="field" style="flex: 2">
              <label>监控品种（逗号分隔）</label>
              <input v-model.trim="editInsts" class="input" placeholder="BTC-USDT, ETH-USDT" />
            </div>
            <button class="btn primary" :disabled="saving" @click="saveConfig">{{ saving ? '保存中…' : '保存为新版本' }}</button>
            <button class="btn" :disabled="saving" @click="resetConfig">重置为当前生效配置</button>
          </div>
          <div class="xs muted mt-2">说明：参数变更会生成新的不可变版本（记录 code_hash），历史回测使用的旧版本不会被覆盖。</div>
          <div class="field-label mt-3 mb-2">当前生效配置（只读）</div>
          <pre class="code">{{ JSON.stringify(detail.state?.config || {}, null, 2) }}</pre>
        </div>

        <!-- 版本记录 -->
        <div v-else-if="tab === 'versions'" class="panel-body flush">
          <table class="tbl">
            <thead><tr><th>版本</th><th>代码指纹</th><th>创建时间</th><th>配置摘要</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="v in detail.versions || []" :key="v.id">
                <td class="strong">{{ v.version }} <span v-if="v.version === detail.state?.active_version" class="tag green">生效中</span></td>
                <td class="mono xs">{{ (v.code_hash || '').slice(0, 20) }}</td>
                <td class="mono xs">{{ fmtTime(v.created_at) }}</td>
                <td class="wrap xs muted mono">{{ JSON.stringify(v.config).slice(0, 150) }}</td>
                <td><button class="btn xs" @click="loadVersion(v)">载入到编辑器</button></td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- 参数优化（参考 Freqtrade Hyperopt / Jesse Optimize） -->
        <div v-else-if="tab === 'optimize'" class="panel-body">
          <div class="alert info" style="margin-bottom: 12px">
            参数优化器：在当前策略的候选参数空间里按目标函数做网格/随机搜索，每个候选都跑真实回测引擎；按 70%/30% 把交易切为样本内与样本外用于提示过拟合。
            <b>只给出建议，不会自动修改策略配置。</b>
          </div>
          <div class="form-row" style="flex-wrap: wrap; align-items: flex-end">
            <div class="field" style="max-width: 150px"><label>品种</label><input v-model.trim="optForm.inst_id" class="input" placeholder="BTC-USDT-SWAP" /></div>
            <div class="field" style="max-width: 95px"><label>周期</label>
              <select v-model="optForm.bar" class="select"><option v-for="b in bars" :key="b" :value="b">{{ b }}</option></select>
            </div>
            <div class="field" style="max-width: 100px"><label>K 线根数</label><input v-model.number="optForm.bars" type="number" class="input" min="250" max="2000" /></div>
            <div class="field" style="max-width: 190px"><label>优化目标</label>
              <select v-model="optForm.objective" class="select">
                <option value="expectancy">单笔期望值（推荐）</option>
                <option value="win_rate">胜率</option>
                <option value="profit_factor">盈利因子</option>
                <option value="net_return_pct">净收益率</option>
              </select>
            </div>
            <div class="field" style="max-width: 100px"><label>最小交易数</label><input v-model.number="optForm.min_trades" type="number" class="input" min="1" max="200" /></div>
            <div class="field" style="max-width: 100px"><label>最多评估</label><input v-model.number="optForm.max_evals" type="number" class="input" min="2" max="60" /></div>
            <button class="btn primary" :disabled="optimizing" @click="runOptimize">{{ optimizing ? '优化中…' : '开始参数优化' }}</button>
          </div>
          <div class="xs muted mt-2">
            候选空间（来自策略作者预设的关键参数）：<span v-for="(vals, k) in detail.optimize_space || {}" :key="k" class="tag gray" style="margin-right: 6px">{{ k }} × {{ vals.length }}</span>
            <span v-if="!(detail.optimize_space && Object.keys(detail.optimize_space).length)">该策略未定义可优化空间</span>
          </div>
          <div v-if="optError" class="alert error" style="margin-top: 10px">{{ optError }}</div>
          <div v-if="optimizing" class="alert info" style="margin-top: 12px">正在用真实回测引擎评估候选参数（最多 {{ optForm.max_evals }} 组，约需数秒到十几秒）…</div>
          <template v-if="optResult">
            <div class="grid grid-4 mt-3">
              <div class="stat-card" style="padding: 10px 12px"><div class="label">评估 / 达标</div><div class="mono strong">{{ optResult.evaluated }} / {{ optResult.qualified }}</div><div class="sub">共 {{ optResult.total_combinations }} 种组合 · 需 ≥{{ optResult.min_trades }} 笔且净收益为正</div></div>
              <div class="stat-card" style="padding: 10px 12px"><div class="label">优化目标</div><div class="strong" style="font-size: 14px">{{ optResult.objective_label }}</div><div class="sub">耗时 {{ (optResult.elapsed_ms / 1000).toFixed(1) }} 秒</div></div>
              <div class="stat-card" style="padding: 10px 12px"><div class="label">数据 / 样本切分</div><div class="mono strong">{{ optResult.data.bars }} 根</div><div class="sub">样本内 {{ optResult.split.train_bars }} · 样本外 {{ optResult.split.oos_bars }}</div></div>
              <div class="stat-card" style="padding: 10px 12px"><div class="label">当前生效配置（基准）</div><div class="mono strong">{{ fmtNum(optResult.baseline?.full?.win_rate_pct, 1) }}% / PF {{ fmtNum(optResult.baseline?.full?.profit_factor, 2) }}</div><div class="sub">{{ optResult.baseline?.full?.trades ?? 0 }} 笔 · 收益 {{ fmtPct(optResult.baseline?.full?.net_return_pct) }} · 目标 {{ fmtNum(optResult.baseline?.score, 2) }}</div></div>
            </div>
            <div class="alert" :class="optResult.best ? 'info' : 'error'" style="margin: 12px 0">
              <template v-if="optResult.best">
                最优达标候选 <b>#{{ optResult.best.rank }}</b>：
                <span v-for="(v, k) in optResult.best.changed" :key="k" class="tag blue" style="margin-right: 4px">{{ k }} = {{ v }}</span>
                全样本 {{ optResult.best.full.trades }} 笔 · 胜率 {{ fmtNum(optResult.best.full.win_rate_pct, 1) }}% · 盈利因子 {{ fmtNum(optResult.best.full.profit_factor, 2) }} · 期望 {{ fmtNum(optResult.best.full.expectancy, 2) }} USDT；
                样本外 {{ optResult.best.oos.trades }} 笔 · 胜率 {{ fmtNum(optResult.best.oos.win_rate_pct, 1) }}% · 收益 {{ fmtNum(optResult.best.oos.net_return_pct, 2) }}%
                <span v-if="optResult.best.robust" class="tag green">样本外为正</span>
                <span v-else class="tag gold">需谨慎</span>
              </template>
              <template v-else>没有候选达到“最少 {{ optResult.min_trades }} 笔且全样本净收益为正”门槛，请增大 K 线根数、放宽最小交易数或更换优化目标。</template>
            </div>
            <div class="table-wrap">
              <table class="tbl">
                <thead><tr><th>#</th><th>改动参数</th><th class="num">目标值</th><th class="num">全样本</th><th class="num">样本内</th><th class="num">样本外</th><th>提示</th><th>操作</th></tr></thead>
                <tbody>
                  <tr v-for="r in optResult.results.slice(0, 10)" :key="r.rank">
                    <td class="mono">{{ r.rank }}</td>
                    <td class="xs mono">{{ Object.keys(r.changed).length ? Object.entries(r.changed).map(([k, v]) => k + '=' + v).join(', ') : '基准参数' }}</td>
                    <td class="num mono strong">{{ fmtNum(r.score, 2) }}</td>
                    <td class="num xs mono">{{ r.full.trades }} 笔 / {{ fmtNum(r.full.win_rate_pct, 1) }}% / PF {{ fmtNum(r.full.profit_factor, 2) }}<br /><span class="muted">期望 {{ fmtNum(r.full.expectancy, 2) }} · 收益 {{ fmtPct(r.full.net_return_pct) }}</span></td>
                    <td class="num xs mono">{{ r.train.trades }} 笔 / {{ fmtNum(r.train.win_rate_pct, 1) }}%<br /><span class="muted">期望 {{ fmtNum(r.train.expectancy, 2) }}</span></td>
                    <td class="num xs mono">{{ r.oos.trades }} 笔 / {{ fmtNum(r.oos.win_rate_pct, 1) }}%<br /><span class="muted">期望 {{ fmtNum(r.oos.expectancy, 2) }} · 收益 {{ fmtNum(r.oos.net_return_pct, 2) }}%</span></td>
                    <td class="xs">
                      <span class="tag" :class="r.robust ? 'green' : r.qualified ? 'gold' : 'red'">{{ r.robust ? '样本外为正' : r.qualified ? '需谨慎' : '样本不足' }}</span>
                      <div v-for="(w, wi) in r.warnings" :key="wi" class="muted" style="margin-top: 3px">{{ w }}</div>
                    </td>
                    <td><button class="btn xs" @click="applyOptConfig(r.config)">载入到编辑器</button></td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div class="xs muted mt-2">{{ optResult.note }} 样本外切分时间：{{ fmtTime(optResult.split.split_time) }}。</div>
          </template>
        </div>

        <!-- 信号记录 -->
        <div v-else-if="tab === 'signals'" class="panel-body flush">
          <table class="tbl">
            <thead><tr><th>时间</th><th>周期</th><th>品种</th><th>方向</th><th>类型</th><th>状态</th><th class="num">参考入场</th><th class="num">止损</th><th class="num">止盈</th></tr></thead>
            <tbody>
              <tr v-for="s in signals" :key="s.signal_id || s.id">
                <td class="mono xs">{{ fmtTimeShort(s.created_at) }}</td>
                <td>{{ s.timeframe }}</td>
                <td><router-link :to="'/instrument/' + s.inst_id">{{ s.inst_id }}</router-link></td>
                <td><span class="tag" :class="s.direction === 'LONG' ? 'green' : s.direction === 'SHORT' ? 'red' : 'gray'">{{ s.direction }}</span></td>
                <td>{{ s.signal_type }}</td>
                <td>{{ s.status || '—' }}</td>
                <td class="num mono">{{ fmtPrice(s.entry_reference) }}</td>
                <td class="num mono">{{ fmtPrice(s.stop_reference) }}</td>
                <td class="num mono">{{ fmtPrice(s.take_profit_reference) }}</td>
              </tr>
              <tr v-if="!signals.length"><td colspan="9"><div class="empty">暂无信号记录（启动策略或手动评估（持久化）后产生）</div></td></tr>
            </tbody>
          </table>
        </div>

        <!-- 绩效 -->
        <div v-else class="panel-body">
          <template v-if="perf">
            <div class="grid grid-4" style="margin-bottom: 12px">
              <div class="stat-card"><div class="label">信号总数</div><div class="value">{{ perf.signals?.total ?? 0 }}</div><div class="sub">24H 新增 {{ perf.signals?.last_24h ?? 0 }} · 活跃 {{ perf.signals?.active ?? 0 }}</div></div>
              <div class="stat-card"><div class="label">多 / 空信号</div><div class="value"><span class="up">{{ perf.signals?.long ?? 0 }}</span> / <span class="down">{{ perf.signals?.short ?? 0 }}</span></div><div class="sub">过期 {{ perf.signals?.expired ?? 0 }}</div></div>
              <div class="stat-card"><div class="label">模拟子账户权益</div><div class="value">{{ fmtNum(perf.paper?.equity ?? perf.paper?.total_equity) }}</div><div class="sub">实盘收益占比 {{ fmtPct(perf.paper?.return_pct, 2) }}</div></div>
              <div class="stat-card"><div class="label">模拟成交</div><div class="value">{{ perf.paper?.fills ?? perf.paper?.trades ?? '—' }}</div><div class="sub">已实现 {{ fmtNum(perf.paper?.realized_pnl) }} · 手续费 {{ fmtNum(perf.paper?.fees) }}</div></div>
            </div>
            <div class="alert info">{{ perf.note || '模拟绩效来自该策略独立虚拟子账户，与真实市场成交可能有差异。' }}</div>
          </template>
          <StateBox v-else loading />
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { get, post, put, errorText } from '@/api/client'
import { fmtNum, fmtPct, fmtPrice, fmtTime, fmtTimeShort } from '@/utils/format'
import { toast } from '@/utils/toast'
import StateBox from '@/components/StateBox.vue'

const tabs = [{ k: 'config', label: '参数配置' }, { k: 'versions', label: '版本记录' }, { k: 'optimize', label: '参数优化' }, { k: 'signals', label: '信号记录' }, { k: 'performance', label: '绩效概览' }]
const bars = ['15m', '1H', '4H', '1D']
const strategies = ref<any[]>([])
const selectedId = ref('')
const detail = ref<any>(null)
const loading = ref(false)
const error = ref('')
const tab = ref('config')
const editConfig = reactive<any>({})
const editTf = ref('1H')
const editInsts = ref('')
const saving = ref(false)
const acting = ref(false)
const signals = ref<any[]>([])
const perf = ref<any>(null)
const evalInst = ref('BTC-USDT')
const evaluating = ref(false)
const evalResult = ref<any>(null)
const optimizing = ref(false)
const optResult = ref<any>(null)
const optError = ref('')
const optForm = reactive({ inst_id: 'BTC-USDT-SWAP', bar: '1H', bars: 500, objective: 'expectancy', min_trades: 5, max_evals: 16 })

function fillEdit() {
  const st = detail.value?.state || {}
  for (const k of Object.keys(editConfig)) delete editConfig[k]
  Object.assign(editConfig, JSON.parse(JSON.stringify(st.config || {})))
  editTf.value = st.timeframe || '1H'
  editInsts.value = (st.inst_ids || []).join(', ')
}

function applyOptConfig(cfg: any) {
  for (const k of Object.keys(editConfig)) delete editConfig[k]
  Object.assign(editConfig, JSON.parse(JSON.stringify(cfg || {})))
  tab.value = 'config'
  toast('已把优化候选参数载入编辑器，确认后点击“保存为新版本”才会生效', 'ok')
}

function loadVersion(v: any) {
  for (const k of Object.keys(editConfig)) delete editConfig[k]
  Object.assign(editConfig, JSON.parse(JSON.stringify(v.config || {})))
  tab.value = 'config'
  toast('已把该版本参数载入编辑器，保存后才会生效', 'ok')
}

async function loadList() {
  try {
    const d = await get('/api/v1/strategies')
    strategies.value = d.items || []
    if (!selectedId.value && strategies.value.length) selectedId.value = strategies.value[0].strategy_id
    error.value = ''
  } catch (e: any) {
    error.value = errorText(e)
  }
}

async function select(id: string) {
  selectedId.value = id
  await loadDetail()
}

async function loadDetail() {
  if (!selectedId.value) return
  loading.value = true
  try {
    detail.value = await get(`/api/v1/strategies/${selectedId.value}`)
    fillEdit()
    evalResult.value = null
    optResult.value = null
    optError.value = ''
    optForm.bar = detail.value?.state?.timeframe || '1H'
    optForm.inst_id = (detail.value?.state?.inst_ids || [])[0] || 'BTC-USDT-SWAP'
    error.value = ''
    if (tab.value === 'signals') await loadSignals()
    if (tab.value === 'performance') await loadPerf()
  } catch (e: any) {
    error.value = errorText(e)
  } finally {
    loading.value = false
  }
}

async function loadSignals() {
  try {
    const d = await get(`/api/v1/strategies/${selectedId.value}/signals`, { limit: 100 })
    signals.value = d.items || []
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}
async function loadPerf() {
  try {
    perf.value = await get(`/api/v1/strategies/${selectedId.value}/performance`)
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

function resetConfig() {
  fillEdit()
  toast('已重置为当前生效配置', 'info')
}

async function saveConfig() {
  saving.value = true
  try {
    const insts = editInsts.value.split(',').map((s) => s.trim().toUpperCase()).filter(Boolean)
    await put(`/api/v1/strategies/${selectedId.value}/config`, { config: { ...editConfig }, timeframe: editTf.value, inst_ids: insts })
    toast('配置已保存（如参数变化会生成新版本）', 'ok')
    await Promise.all([loadDetail(), loadList()])
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    saving.value = false
  }
}

async function toggleRun(start: boolean) {
  acting.value = true
  try {
    await post(`/api/v1/strategies/${selectedId.value}/${start ? 'start' : 'pause'}`)
    toast(start ? '策略已启动（仅研究 / 本地模拟）' : '策略已暂停', 'ok')
    await Promise.all([loadDetail(), loadList()])
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    acting.value = false
  }
}

async function evaluate() {
  evaluating.value = true
  try {
    const r = await post(`/api/v1/strategies/${selectedId.value}/evaluate`, { inst_id: evalInst.value.toUpperCase(), timeframe: editTf.value, persist: false })
    evalResult.value = r
    toast(`评估完成：${r.direction} / ${r.signal_type}`, 'ok')
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    evaluating.value = false
  }
}

async function runOptimize() {
  if (optimizing.value) return
  optimizing.value = true
  optError.value = ''
  try {
    const body = {
      inst_id: (optForm.inst_id || '').trim().toUpperCase(), bar: optForm.bar, bars: Number(optForm.bars) || 500,
      objective: optForm.objective, min_trades: Number(optForm.min_trades) || 5, max_evals: Number(optForm.max_evals) || 16,
    }
    optResult.value = await post(`/api/v1/strategies/${selectedId.value}/optimize`, body)
    const best = optResult.value?.best
    toast(best ? `优化完成：最优候选 #${best.rank}，样本外 ${best.oos?.trades ?? 0} 笔` : '优化完成：没有候选达到最少交易数门槛', best ? 'ok' : 'info')
  } catch (e: any) {
    optError.value = errorText(e)
    toast(optError.value, 'err')
  } finally {
    optimizing.value = false
  }
}

onMounted(async () => {
  await loadList()
  await loadDetail()
})
</script>