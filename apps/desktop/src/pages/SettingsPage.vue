<template>
  <div>
    <div class="page-head">
      <div>
        <h1>系统设置</h1>
        <div class="sub">本地服务信息、数据备份、扫描规则、监控订阅与审计日志。所有变更仅作用于本机数据目录。</div>
      </div>
      <div class="page-actions"><button class="btn" @click="loadAll">刷新</button></div>
    </div>

    <div class="grid grid-4" style="margin-bottom: 14px">
      <div class="stat-card accent"><div class="label">应用版本</div><div class="value" style="font-size: 18px">v{{ version?.app || '—' }}</div><div class="sub">API {{ version?.api || 'v1' }} · Python {{ version?.python || '—' }}</div></div>
      <div class="stat-card"><div class="label">运行环境</div><div class="value" style="font-size: 18px">{{ status?.service?.env || 'PUBLIC' }}</div><div class="sub">{{ status?.service?.platform || '—' }} · PID {{ status?.service?.pid || '—' }}</div></div>
      <div class="stat-card"><div class="label">实盘交易开关</div><div class="value down" style="font-size: 18px">硬关闭</div><div class="sub">live_trading_enabled = {{ version?.live_trading_enabled ?? false }}</div></div>
      <div class="stat-card"><div class="label">前端托管</div><div class="value" style="font-size: 18px" :class="version?.frontend_dist_present ? 'up' : 'warn-txt'">{{ version?.frontend_dist_present ? '已构建' : '未构建' }}</div><div class="sub">仅监听 127.0.0.1</div></div>
    </div>

    <div class="grid grid-2">
      <div class="panel">
        <div class="panel-head"><div class="panel-title">数据目录与数据库备份</div><button class="btn sm primary" :disabled="backingUp" @click="createBackup">{{ backingUp ? '备份中…' : '创建备份' }}</button></div>
        <div class="panel-body">
          <div class="kv">
            <dt>数据目录</dt><dd class="mono" style="font-size: 12px">{{ backupsInfo?.data_dir || version?.data_dir || '—' }}</dd>
            <dt>数据库</dt><dd class="mono" style="font-size: 12px">{{ backupsInfo?.db_path || '—' }}</dd>
          </div>
          <div class="divider"></div>
          <table class="tbl">
            <thead><tr><th>备份文件</th><th class="num">大小</th><th>创建时间</th></tr></thead>
            <tbody>
              <tr v-for="b in backups" :key="b.name">
                <td class="mono xs">{{ b.name }}</td><td class="num mono">{{ fmtBytes(b.size) }}</td><td class="mono xs">{{ fmtTime(b.created_at || b.mtime) }}</td>
              </tr>
              <tr v-if="!backups.length"><td colspan="3"><div class="empty">暂无备份（可在升级/改配置前手动创建）</div></td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head"><div class="panel-title">AI 研究引擎配置 <span class="hint">通过环境变量配置，前端不保存密钥</span></div></div>
        <div class="panel-body">
          <div class="kv">
            <dt>当前提供方</dt><dd>{{ ai?.provider || '—' }} / {{ ai?.model || '—' }}</dd>
            <dt>外部 LLM</dt><dd :class="ai?.llm_configured ? 'up' : 'warn-txt'">{{ ai?.llm_configured ? '已配置' : '未配置（规则分析师）' }}</dd>
            <dt>今日 LLM 调用 / 上限</dt><dd>{{ ai?.calls_today ?? 0 }} / {{ ai?.daily_max_calls ?? 0 }}</dd>
            <dt>今日花费 / 预算</dt><dd>${{ ai?.cost_today_usd ?? '0' }} / ${{ ai?.daily_budget_usd ?? '—' }}</dd>
            <dt>AI 可下单</dt><dd class="down">{{ ai?.ai_can_trade ? '是' : '否（强制）' }}</dd>
            <dt>AI 可改风控</dt><dd class="down">{{ ai?.ai_can_modify_risk ? '是' : '否（强制）' }}</dd>
          </div>
          <div class="alert info mt-3">启用兼容 OpenAI 的模型：设置环境变量 <code class="inline">QUANT_AI_BASE_URL</code>、<code class="inline">QUANT_AI_MODEL</code>、<code class="inline">QUANT_AI_API_KEY</code>、<code class="inline">QUANT_AI_DAILY_BUDGET_USD</code> 后重启本地服务。未配置时使用离线规则分析师，不产生任何外部调用费用。</div>
          <div class="alert warn mt-2">OKX 网络：如本机需要代理访问 OKX，设置 <code class="inline">QUANT_OKX_PROXY=http://127.0.0.1:端口</code> 后重启；REST 与公有 WebSocket 都会走该代理。</div>
        </div>
      </div>
    </div>

    <div class="panel" style="margin-top: 14px">
      <div class="panel-head"><div class="panel-title">全市场扫描规则 <span class="hint">修改后立即生效并写入审计（规则版本号递增）</span></div>
        <div class="flex gap-2"><button class="btn sm" @click="loadScanRules">重置</button><button class="btn sm primary" :disabled="savingRules" @click="saveScanRules">{{ savingRules ? '保存中…' : '保存规则' }}</button></div>
      </div>
      <div class="panel-body">
        <div class="grid grid-4">
          <div v-for="(v, k) in scanRules" :key="k" class="field">
            <label>{{ scanRuleLabels[k] || k }}</label>
            <input v-model.number="scanRules[k]" type="number" step="any" class="input" />
          </div>
        </div>
      </div>
    </div>

    <div class="panel" style="margin-top: 14px">
      <div class="panel-head"><div class="panel-title">实时订阅范围 <span class="hint">WebSocket L2 自选 / L3 候选订阅周期</span></div>
        <button class="btn sm primary" :disabled="savingMon" @click="saveMonitor">{{ savingMon ? '保存并同步订阅…' : '保存并同步' }}</button>
      </div>
      <div class="panel-body">
        <div class="flex gap-3" style="flex-wrap: wrap; margin-bottom: 10px">
          <div><div class="field-label mb-2">自选订阅周期（tickers + candle）</div><div class="pills"><button v-for="b in allBars" :key="b" class="pill" :class="{ active: mon.watch.includes(b) }" @click="toggleMon('watch', b)">{{ b }}</button></div></div>
        </div>
        <div class="flex gap-3" style="flex-wrap: wrap">
          <div><div class="field-label mb-2">候选订阅周期（books5 + candle）</div><div class="pills"><button v-for="b in allBars" :key="b" class="pill" :class="{ active: mon.candidate.includes(b) }" @click="toggleMon('candidate', b)">{{ b }}</button></div></div>
        </div>
        <div class="xs muted mt-2">扫描间隔：{{ mon.scan_interval || '—' }} 秒（环境变量 QUANT_SCAN_INTERVAL 配置，修改后需重启）。</div>
      </div>
    </div>

    <div class="panel" style="margin-top: 14px">
      <div class="panel-head"><div class="panel-title">审计日志</div><span class="xs muted">最近 {{ audit.length }} 条 · 所有写操作留痕</span></div>
      <div class="panel-body flush">
        <div class="table-wrap" style="max-height: 420px; overflow-y: auto">
          <table class="tbl">
            <thead><tr><th>时间</th><th>操作者</th><th>动作</th><th>对象</th><th>变更前</th><th>变更后</th></tr></thead>
            <tbody>
              <tr v-for="a in audit" :key="a.id">
                <td class="mono xs">{{ fmtTime(a.created_at) }}</td>
                <td>{{ a.actor }}</td>
                <td><span class="tag blue">{{ a.action }}</span></td>
                <td class="mono xs">{{ a.target }}</td>
                <td class="xs muted mono wrap">{{ shortJson(a.before) }}</td>
                <td class="xs muted mono wrap">{{ shortJson(a.after) }}</td>
              </tr>
              <tr v-if="!audit.length"><td colspan="6"><div class="empty">暂无审计记录</div></td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { get, post, put, errorText } from '@/api/client'
import { session } from '@/stores/session'
import { fmtTime } from '@/utils/format'
import { toast } from '@/utils/toast'

const allBars = ['1m', '5m', '15m', '30m', '1H', '2H', '4H', '1D']
const version = ref<any>(null)
const backupsInfo = ref<any>(null)
const backups = ref<any[]>([])
const audit = ref<any[]>([])
const ai = ref<any>(null)
const scanRules = reactive<Record<string, number>>({})
const scanRulesBackup = ref<Record<string, number>>({})
const mon = reactive<{ watch: string[]; candidate: string[]; scan_interval: number | string }>({ watch: [], candidate: [], scan_interval: '' })
const backingUp = ref(false)
const savingRules = ref(false)
const savingMon = ref(false)

const scanRuleLabels: Record<string, string> = {
  pump_pct: '暴涨阈值 %（HIGH）', surge_pct: '上涨异动 %（MEDIUM）', dump_pct: '暴跌阈值 %（HIGH）', drop_pct: '下跌异动 %（MEDIUM）',
  high_vol_amp_pct: '高波动振幅 %', med_vol_amp_pct: '中波动振幅 %', spread_bps: '价差异常 bps', volume_spike_mult: '放量倍数（MEDIUM）',
  volume_spike_high_mult: '放量倍数（HIGH）', volume_min_turnover: '放量最小成交额', new_listing_days: '新币观察天数', cooldown_sec: '异动冷却(秒)',
}

const status = ref<any>(null)

function fmtBytes(n: any) {
  const v = Number(n)
  if (!Number.isFinite(v)) return '—'
  if (v > 1048576) return (v / 1048576).toFixed(2) + ' MB'
  if (v > 1024) return (v / 1024).toFixed(1) + ' KB'
  return v + ' B'
}
function shortJson(v: any) {
  if (v === null || v === undefined) return '—'
  const s = typeof v === 'string' ? v : JSON.stringify(v)
  return s.length > 110 ? s.slice(0, 110) + '…' : s
}

async function loadScanRules() {
  try {
    const d = await get('/api/v1/system/scan-rules')
    for (const k of Object.keys(scanRules)) delete scanRules[k]
    Object.assign(scanRules, d.rules || {})
    scanRulesBackup.value = { ...scanRules }
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

async function saveScanRules() {
  savingRules.value = true
  try {
    const out: Record<string, number> = {}
    for (const [k, v] of Object.entries(scanRules)) out[k] = Number(v)
    await put('/api/v1/system/scan-rules', out)
    toast('扫描规则已保存', 'ok')
    await loadScanRules()
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    savingRules.value = false
  }
}

function toggleMon(kind: 'watch' | 'candidate', b: string) {
  const arr = mon[kind]
  const i = arr.indexOf(b)
  if (i >= 0) {
    if (arr.length <= 1) {
      toast('至少保留一个周期', 'err')
      return
    }
    arr.splice(i, 1)
  } else arr.push(b)
}

async function saveMonitor() {
  savingMon.value = true
  try {
    await put('/api/v1/system/monitor-config', { watch_timeframes: mon.watch, candidate_timeframes: mon.candidate })
    toast('监控订阅已更新并同步到 WebSocket', 'ok')
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    savingMon.value = false
  }
}

async function createBackup() {
  backingUp.value = true
  try {
    const r = await post('/api/v1/system/backup')
    backups.value = r.items || []
    backupsInfo.value = { ...(backupsInfo.value || {}), db_path: backupsInfo.value?.db_path }
    toast(`备份已创建：${r.name}（${fmtBytes(r.size)}）`, 'ok')
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    backingUp.value = false
  }
}

async function loadAll() {
  try {
    const [ver, st, bk, au, ais, mc] = await Promise.all([
      get('/api/v1/system/version'), get('/api/v1/system/status'), get('/api/v1/system/backups'),
      get('/api/v1/system/audit', { limit: 80 }), get('/api/v1/analysis/ai/status'), get('/api/v1/system/monitor-config'),
    ])
    version.value = ver
    status.value = st || session.status
    backupsInfo.value = bk
    backups.value = bk.items || []
    audit.value = au.items || []
    ai.value = ais
    mon.watch = mc.watch_timeframes || []
    mon.candidate = mc.candidate_timeframes || []
    mon.scan_interval = mc.scan_interval_sec
    await loadScanRules()
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

onMounted(loadAll)
</script>