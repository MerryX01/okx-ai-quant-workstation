<template>
  <div>
    <div class="page-head">
      <div>
        <h1>AI 市场分析</h1>
        <div class="sub">研究辅助报告：AI 只做解释与风险提示，不确认订单、不修改风控参数，也不能改写策略规则。</div>
      </div>
      <div class="page-actions">
        <button class="btn" @click="loadAll">刷新</button>
      </div>
    </div>

    <div class="grid grid-4" style="margin-bottom: 14px">
      <div class="stat-card accent">
        <div class="label">当前 AI 提供方</div>
        <div class="value" style="font-size: 18px">{{ ai?.provider || '—' }} <span class="muted" style="font-size: 13px">/ {{ ai?.model || '—' }}</span></div>
        <div class="sub">{{ ai?.llm_configured ? '已配置外部 LLM' : '离线规则分析师（非大模型）' }}</div>
      </div>
      <div class="stat-card"><div class="label">今日 LLM 调用</div><div class="value">{{ ai?.calls_today ?? '—' }} <span class="muted" style="font-size: 14px">/ {{ ai?.daily_max_calls ?? '—' }}</span></div><div class="sub">预算上限 ${{ ai?.daily_budget_usd ?? '—' }} · 已花费 ${{ ai?.cost_today_usd ?? '0' }}</div></div>
      <div class="stat-card"><div class="label">最近报告时间</div><div class="value" style="font-size: 17px">{{ fmtTimeShort(ai?.last_report_at) }}</div><div class="sub">可用提供方：{{ (ai?.available_providers || []).join(', ') || '—' }}</div></div>
      <div class="stat-card"><div class="label">安全边界</div><div class="value up" style="font-size: 17px">只读研究</div><div class="sub">AI 不能下单 · 不能改风控：{{ ai?.ai_can_trade === false && ai?.ai_can_modify_risk === false ? '已强制' : '—' }}</div></div>
    </div>

    <div class="panel" style="margin-bottom: 14px">
      <div class="panel-head"><div class="panel-title">生成研究报告</div><span class="xs muted">{{ ai?.mode_note }}</span></div>
      <div class="panel-body">
        <div class="form-row">
          <div class="field">
            <label>报告类型</label>
            <select v-model="form.report_type" class="select">
              <option v-for="t in reportTypes" :key="t.v" :value="t.v">{{ t.l }}</option>
            </select>
          </div>
          <div class="field">
            <label>品种（instrument_analysis 必填 / 其它可选）</label>
            <input v-model.trim="form.inst_id" class="input" placeholder="如 BTC-USDT" />
          </div>
          <div class="field">
            <label>策略（strategy_review 必填 / 其它可选）</label>
            <select v-model="form.strategy_id" class="select">
              <option value="">（无）</option>
              <option v-for="s in strategies" :key="s.strategy_id" :value="s.strategy_id">{{ s.name }} ({{ s.strategy_id }})</option>
            </select>
          </div>
          <label class="checkbox" style="padding-bottom: 8px"><input v-model="form.force" type="checkbox" /> 忽略缓存强制重算</label>
          <button class="btn primary" :disabled="running" @click="run">{{ running ? '生成中…' : '生成报告' }}</button>
        </div>
        <div v-if="runError" class="alert error mt-2">{{ runError }}</div>
      </div>
    </div>

    <div class="cols-main-side">
      <div class="panel">
        <div class="panel-head">
          <div class="panel-title">{{ current?.title || '报告详情' }}
            <span v-if="current" class="tag" :class="current.is_llm ? 'purple' : 'blue'">{{ current.is_llm ? 'LLM' : '规则分析师' }}</span>
            <span v-if="current?.cached" class="tag gray">缓存命中</span>
          </div>
          <span v-if="current" class="xs muted">{{ fmtTime(current.created_at) }} · {{ current.provider }} / {{ current.model }}</span>
        </div>
        <div class="panel-body">
          <StateBox v-if="!current" text="选择左侧历史报告，或在上方生成一份新报告" />
          <template v-else>
            <div class="flex gap-2 items-center mb-2">
              <span class="tag" :class="confClass(current.output?.confidence)">置信度 {{ current.output?.confidence || '—' }}</span>
              <span class="xs muted">{{ current.output?.confidence_note }}</span>
            </div>
            <p style="line-height: 1.7; margin: 10px 0; color: var(--text)">{{ current.output?.summary }}</p>
            <div class="grid grid-2">
              <div>
                <div class="field-label mb-2">结论</div>
                <ul style="margin: 0; padding-left: 18px; line-height: 1.75; font-size: 13px">
                  <li v-for="(c, i) in current.output?.conclusions || []" :key="i">{{ typeof c === 'string' ? c : JSON.stringify(c) }}</li>
                </ul>
              </div>
              <div>
                <div class="field-label mb-2">风险因素</div>
                <ul style="margin: 0; padding-left: 18px; line-height: 1.75; font-size: 13px">
                  <li v-for="(c, i) in current.output?.risk_factors || []" :key="i">{{ typeof c === 'string' ? c : JSON.stringify(c) }}</li>
                </ul>
              </div>
              <div>
                <div class="field-label mb-2">依据</div>
                <ul style="margin: 0; padding-left: 18px; line-height: 1.75; font-size: 13px">
                  <li v-for="(c, i) in current.output?.evidence || []" :key="i">{{ typeof c === 'string' ? c : JSON.stringify(c) }}</li>
                </ul>
              </div>
              <div>
                <div class="field-label mb-2">失效条件</div>
                <ul style="margin: 0; padding-left: 18px; line-height: 1.75; font-size: 13px">
                  <li v-for="(c, i) in current.output?.invalidation_conditions || []" :key="i">{{ typeof c === 'string' ? c : JSON.stringify(c) }}</li>
                </ul>
              </div>
            </div>
            <div class="alert warn mt-3">本报告由 AI / 规则引擎自动生成，仅用于研究与风险提示，不构成投资建议，也不会触发任何真实交易。</div>
          </template>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head"><div class="panel-title">历史报告</div><span class="xs muted">{{ reports.length }} 份</span></div>
        <div class="panel-body flush" style="max-height: 620px; overflow-y: auto">
          <div v-for="r in reports" :key="r.report_id" class="nav-item" style="border-radius: 0; border-bottom: 1px solid var(--line); align-items: flex-start; flex-direction: column; gap: 4px; padding: 11px 14px" :style="current?.report_id === r.report_id ? 'background: rgba(61,125,255,.1)' : ''" @click="openReport(r)">
            <div class="flex items-center justify-between w-full gap-2">
              <span class="strong" style="font-size: 13px">{{ r.title || r.report_type }}</span>
              <span class="tag" :class="r.is_llm ? 'purple' : 'blue'">{{ r.report_type }}</span>
            </div>
            <div class="xs muted">{{ fmtTimeShort(r.created_at) }} · {{ r.inst_id || r.strategy_id || '全局' }} · {{ r.provider }}</div>
          </div>
          <div v-if="!reports.length" class="empty">暂无报告</div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { get, post, errorText } from '@/api/client'
import { fmtTime, fmtTimeShort } from '@/utils/format'
import { toast } from '@/utils/toast'
import StateBox from '@/components/StateBox.vue'

const reportTypes = [
  { v: 'market_summary', l: '市场总览（market_summary）' },
  { v: 'instrument_analysis', l: '品种分析（instrument_analysis）' },
  { v: 'strategy_review', l: '策略复盘（strategy_review）' },
  { v: 'trade_review', l: '交易复盘（trade_review）' },
  { v: 'daily', l: '日报（daily）' },
  { v: 'weekly', l: '周报（weekly）' },
]
const ai = ref<any>(null)
const reports = ref<any[]>([])
const current = ref<any>(null)
const strategies = ref<any[]>([])
const running = ref(false)
const runError = ref('')
const form = reactive({ report_type: 'market_summary', inst_id: 'BTC-USDT', strategy_id: '', force: false })

function confClass(c: any) {
  return c === 'high' ? 'green' : c === 'medium' ? 'gold' : 'gray'
}

async function loadAll() {
  try {
    const [st, rp, ss] = await Promise.all([get('/api/v1/analysis/ai/status'), get('/api/v1/analysis/ai/reports', { limit: 60 }), get('/api/v1/strategies')])
    ai.value = st
    reports.value = rp.items || []
    strategies.value = ss.items || []
    if (!current.value && reports.value.length) current.value = reports.value[0]
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

async function openReport(r: any) {
  try {
    current.value = await get(`/api/v1/analysis/ai/reports/${encodeURIComponent(r.report_id)}`)
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

async function run() {
  running.value = true
  runError.value = ''
  try {
    const body: any = { report_type: form.report_type, force: form.force }
    if (form.inst_id && (form.report_type === 'instrument_analysis' || form.inst_id)) body.inst_id = form.inst_id
    if (form.strategy_id) body.strategy_id = form.strategy_id
    const r = await post('/api/v1/analysis/ai/run', body, 180000)
    current.value = r
    toast(r.cached ? '缓存命中，已返回历史报告' : '报告已生成', 'ok')
    await loadAll()
    current.value = r
  } catch (e: any) {
    runError.value = errorText(e)
    toast(runError.value, 'err')
  } finally {
    running.value = false
  }
}

onMounted(loadAll)
</script>