<template>
  <div>
    <div class="page-head">
      <div>
        <h1>风控中心</h1>
        <div class="sub">全局风控作用于本地模拟盘与模拟开仓：单笔风险、日内亏损、连亏、回撤、数据陈旧、价差、持仓数量等规则。实盘不开放。</div>
      </div>
      <div class="page-actions">
        <button class="btn" @click="loadAll">刷新</button>
        <button v-if="!status?.halted" class="btn danger" :disabled="acting" @click="halt">手动熔断</button>
        <button v-else class="btn primary" :disabled="acting" @click="resume">尝试恢复</button>
      </div>
    </div>

    <StateBox v-if="loading && !status" loading loading-text="加载风控状态…" />
    <div v-else-if="error && !status" class="alert error">{{ error }}</div>
    <template v-else-if="status">
      <div v-if="status.halted" class="alert error" style="margin-bottom: 14px">
        <span><b>全局风控已熔断</b>（{{ status.halt_reason || '未说明原因' }}）· 触发时间 {{ fmtTime(status.halted_at) }} · 触发人 {{ status.halted_by || 'system' }}。熔断期间新的模拟开仓会被拒绝；恢复需满足全部条件。</span>
      </div>
      <div v-else-if="!status.halted" class="alert success" style="margin-bottom: 14px">
        <span>风控状态正常（{{ status.status }}）· 作用范围 {{ status.scope }} · 规则版本 {{ status.rules_version }} · 评估于 {{ fmtTime(status.evaluated_at) }}</span>
      </div>
      <div v-if="message" class="alert warn" style="margin-bottom: 14px">{{ message }}</div>

      <div class="grid grid-5" style="margin-bottom: 14px">
        <div class="stat-card accent"><div class="label">风控状态</div><div class="value" :class="status?.halted ? 'down' : 'up'" style="font-size: 20px">{{ status?.halted ? 'HALTED' : status?.status }}</div><div class="sub">{{ status?.halted ? '拒绝新开仓' : '允许通过风控的模拟开仓' }}</div></div>
        <div class="stat-card"><div class="label">模拟盘总权益</div><div class="value">{{ fmtNum(status.equity) }}</div><div class="sub">当日起始 {{ fmtNum(status.day_start_equity) }}</div></div>
        <div class="stat-card"><div class="label">当日盈亏</div><div class="value" :class="pnlClass(status.day_pnl_pct)">{{ fmtPct(status.day_pnl_pct) }}</div><div class="sub">日内亏损熔断线 -{{ status.daily_loss_limit_pct }}%</div></div>
        <div class="stat-card"><div class="label">最大回撤</div><div class="value" :class="(num(status?.max_drawdown_pct) ?? 0) >= (num(status?.max_drawdown_alert_pct) ?? 999) ? 'down' : ''">{{ fmtPct(status.max_drawdown_pct, 2, false) }}</div><div class="sub">警戒线 {{ status.max_drawdown_alert_pct }}%</div></div>
        <div class="stat-card"><div class="label">连续亏损</div><div class="value">{{ status.consecutive_losses }} <span class="muted" style="font-size: 14px">/ {{ status.max_consecutive_losses }}</span></div><div class="sub">持仓 {{ status.open_positions }} / {{ status.max_concurrent_positions }}</div></div>
      </div>

      <div class="cols-main-side">
        <div class="panel">
          <div class="panel-head"><div class="panel-title">风控规则 <span class="hint">只读展示（规则版本 {{ rules?.rules_version }}）</span></div><span class="tag blue">{{ rules?.scope }}</span></div>
          <div class="panel-body">
            <div class="grid grid-3">
              <div v-for="(v, k) in rules?.rules || {}" :key="k" class="stat-card" style="padding: 10px 12px">
                <div class="label">{{ ruleLabels[k] || k }}</div>
                <div class="mono strong" style="font-size: 15px">{{ typeof v === 'boolean' ? (v ? '允许' : '禁止') : v }}</div>
                <div class="xs muted" style="margin-top: 3px">{{ k }}</div>
              </div>
            </div>
            <div class="alert info mt-3">分项说明：单笔风险 = 权益 × {{ rules?.rules?.risk_per_trade_pct }}%；单品种最大仓位 = 权益 × {{ rules?.rules?.max_position_pct }}%；杠杆上限 {{ rules?.rules?.max_leverage }}x；数据陈旧阈值 {{ rules?.rules?.max_ticker_age_sec }} 秒；价差阈值 {{ rules?.rules?.max_spread_bps }} bps。规则由后端强制实施，前端不可绕过。</div>
          </div>
        </div>

        <div class="panel">
          <div class="panel-head"><div class="panel-title">当前触发校验</div></div>
          <div class="panel-body">
            <div class="kv">
              <dt>单笔风险比例</dt><dd>{{ status.risk_per_trade_pct }}%</dd>
              <dt>最大仓位比例</dt><dd>{{ status.max_position_pct }}%</dd>
              <dt>日内亏损上限</dt><dd>-{{ status.daily_loss_limit_pct }}%</dd>
              <dt>回撤警戒线</dt><dd>{{ status.max_drawdown_alert_pct }}%</dd>
              <dt>最大连亏次数</dt><dd>{{ status.max_consecutive_losses }}</dd>
              <dt>最大同时持仓</dt><dd>{{ status.max_concurrent_positions }}</dd>
              <dt>当前持仓数</dt><dd>{{ status.open_positions }}</dd>
              <dt>交易日</dt><dd>{{ status.day }}</dd>
            </div>
            <div class="divider"></div>
            <button class="btn danger w-full" :disabled="acting || status.halted" @click="halt">{{ status.halted ? '已处于熔断状态' : '手动触发全局熔断' }}</button>
            <button class="btn w-full" style="margin-top: 8px" :disabled="acting || !status.halted" @click="resume">{{ status.halted ? '尝试恢复（需满足条件）' : '未熔断，无需恢复' }}</button>
          </div>
        </div>
      </div>

      <div class="panel" style="margin-top: 14px">
        <div class="panel-head"><div class="panel-title">风控事件流水</div><span class="xs muted">{{ alerts.length }} 条</span></div>
        <div class="panel-body flush">
          <div class="table-wrap" style="max-height: 420px; overflow-y: auto">
            <table class="tbl">
              <thead><tr><th>时间</th><th>级别</th><th>规则</th><th>说明</th><th>明细</th></tr></thead>
              <tbody>
                <tr v-for="a in alerts" :key="a.id">
                  <td class="mono xs">{{ fmtTime(a.created_at) }}</td>
                  <td><span class="tag" :class="a.level === 'ERROR' || a.level === 'CRITICAL' ? 'red' : a.level === 'WARN' ? 'gold' : 'gray'">{{ a.level }}</span></td>
                  <td class="mono xs">{{ a.rule_id }}</td>
                  <td class="wrap">{{ a.message }}</td>
                  <td class="xs muted mono wrap">{{ JSON.stringify(a.payload).slice(0, 160) }}</td>
                </tr>
                <tr v-if="!alerts.length"><td colspan="5"><div class="empty">暂无风控事件</div></td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { get, post, errorText, ApiError } from '@/api/client'
import { fmtNum, fmtPct, fmtTime, num, pnlClass } from '@/utils/format'
import { toast } from '@/utils/toast'
import StateBox from '@/components/StateBox.vue'

const status = ref<any>(null)
const rules = ref<any>(null)
const alerts = ref<any[]>([])
const loading = ref(true)
const error = ref('')
const acting = ref(false)
const message = ref('')

const ruleLabels: Record<string, string> = {
  risk_per_trade_pct: '单笔风险 %', daily_loss_limit_pct: '日内亏损熔断 %', max_consecutive_losses: '最大连续亏损次数',
  max_drawdown_alert_pct: '回撤警戒线 %', max_concurrent_positions: '最大同时持仓数', max_ticker_age_sec: '行情最大允许陈旧(秒)',
  max_spread_bps: '最大价差(bps)', min_turnover_24h: '最小 24H 成交额(USDT)', max_position_pct: '单品种最大仓位 %',
  default_leverage: '默认杠杆', max_leverage: '最大杠杆', paper_fee_rate: '模拟手续费率', paper_slippage_bps: '模拟滑点(bps)',
  allow_short_swap: '永续允许做空', funding_rate_8h: '资金费率(8h)',
}

async function loadAll() {
  try {
    const [st, rl, al] = await Promise.all([get('/api/v1/risk/status'), get('/api/v1/risk/rules'), get('/api/v1/risk/alerts', { limit: 120 })])
    status.value = st
    rules.value = rl
    alerts.value = al.items || []
    error.value = ''
  } catch (e: any) {
    error.value = errorText(e)
  } finally {
    loading.value = false
  }
}

async function halt() {
  acting.value = true
  message.value = ''
  try {
    await post('/api/v1/risk/halt', { reason: 'USER_MANUAL_HALT' })
    message.value = '已手动熔断：新的模拟开仓将被拒绝，直到满足恢复条件并人工恢复。'
    toast('已触发全局风控熔断', 'ok')
    await loadAll()
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    acting.value = false
  }
}

async function resume() {
  acting.value = true
  message.value = ''
  try {
    await post('/api/v1/risk/resume')
    message.value = '风控已恢复正常。'
    toast('风控已恢复', 'ok')
    await loadAll()
  } catch (e: any) {
    if (e instanceof ApiError && e.code === 'RISK_CONDITIONS_UNMET') {
      const blockers = e.details?.blockers || []
      message.value = `恢复被阻止：${blockers.join('；') || e.message}`
      toast('恢复条件未满足（RISK_CONDITIONS_UNMET）', 'err')
    } else {
      toast(errorText(e), 'err')
    }
    await loadAll()
  } finally {
    acting.value = false
  }
}

onMounted(loadAll)
</script>