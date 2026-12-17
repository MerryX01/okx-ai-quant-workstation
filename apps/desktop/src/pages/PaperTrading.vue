<template>
  <div>
    <div class="page-head">
      <div>
        <h1>模拟交易</h1>
        <div class="sub">LOCAL_PAPER 本地模拟盘：真实行情 + 风控仓位计算 + 滑点/手续费/资金费模拟。<b>不会连接交易所下单</b>。</div>
      </div>
      <div class="page-actions">
        <button class="btn" @click="loadAll">刷新</button>
        <button v-if="engine?.paused" class="btn primary" :disabled="acting" @click="toggleEngine(false)">恢复模拟引擎</button>
        <button v-else class="btn warn" :disabled="acting" @click="toggleEngine(true)">暂停模拟引擎</button>
      </div>
    </div>

    <div class="grid grid-5" style="margin-bottom: 14px">
      <div class="stat-card accent"><div class="label">总权益</div><div class="value">{{ fmtNum(summary?.total_equity) }}</div><div class="sub">初始 {{ fmtNum(summary?.total_initial) }} USDT</div></div>
      <div class="stat-card"><div class="label">总收益率</div><div class="value" :class="pnlClass(summary?.total_return_pct)">{{ fmtPct(summary?.total_return_pct) }}</div><div class="sub">已实现 {{ fmtNum(summary?.total_realized) }}</div></div>
      <div class="stat-card"><div class="label">浮动盈亏</div><div class="value" :class="pnlClass(summary?.total_unrealized)">{{ fmtNum(summary?.total_unrealized) }}</div><div class="sub">持仓 {{ summary?.open_positions ?? 0 }} 个</div></div>
      <div class="stat-card"><div class="label">累计手续费</div><div class="value">{{ fmtNum(summary?.total_fees) }}</div><div class="sub">成交 {{ summary?.fills ?? 0 }} 笔</div></div>
      <div class="stat-card"><div class="label">模拟引擎</div><div class="value" style="font-size: 18px" :class="engine?.paused ? 'warn-txt' : 'up'">{{ engine?.paused ? '已暂停' : '运行中' }}</div><div class="sub">{{ engine?.env_label || 'LOCAL_PAPER' }} · 账户 {{ summary?.accounts ?? 0 }}</div></div>
    </div>

    <div class="grid grid-2">
      <div class="panel">
        <div class="panel-head"><div class="panel-title">虚拟子账户</div><span class="xs muted">每个策略独立记账</span></div>
        <div class="panel-body">
          <div class="form-row">
            <div class="field" style="flex: 1"><label>账户名称</label><input v-model.trim="accForm.name" class="input" placeholder="例如：突破策略账户" /></div>
            <div class="field" style="flex: 1"><label>策略标识</label><input v-model.trim="accForm.strategy_id" class="input" placeholder="manual 或策略 id" /></div>
            <div class="field" style="max-width: 120px"><label>初始资金</label><input v-model="accForm.initial_balance" class="input" /></div>
            <button class="btn primary" :disabled="accBusy" @click="createAccount">创建账户</button>
          </div>
          <div class="table-wrap mt-3">
            <table class="tbl">
              <thead><tr><th>ID</th><th>名称</th><th>策略</th><th class="num">余额</th><th class="num">权益</th><th class="num">收益率</th><th class="num">持仓</th></tr></thead>
              <tbody>
                <tr v-for="a in accounts" :key="a.id">
                  <td class="mono">{{ a.id }}</td><td>{{ a.name }}</td><td class="mono xs">{{ a.strategy_id }}</td>
                  <td class="num mono">{{ fmtNum(a.balance) }}</td><td class="num mono">{{ fmtNum(a.equity) }}</td>
                  <td class="num mono" :class="pnlClass(a.return_pct)">{{ fmtPct(a.return_pct) }}</td>
                  <td class="num mono">{{ (a.positions || []).length }}</td>
                </tr>
                <tr v-if="!accounts.length"><td colspan="7"><div class="empty">暂无模拟账户</div></td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head"><div class="panel-title">OKX 模拟盘（Demo）接入 <span class="hint">仅占位，不下单</span></div></div>
        <div class="panel-body">
          <div class="alert info" style="margin-bottom: 12px">
            OKX Demo 仅支持模拟盘 API Key（Demo trading）。<b>禁止填写实盘 Key</b>（以 live 开头或 mode=LIVE 会被拒绝）；凭证只保存在内存，不写入数据库/日志；本版本不包含任何下单代码路径。
          </div>
          <div class="grid grid-2">
            <div class="stat-card" style="padding: 11px 13px"><div class="label">连接状态</div><div class="strong" :class="demo?.connected ? 'up' : 'muted'">{{ demo?.connected ? '已连接（占位）' : '未连接' }}</div><div class="xs muted mt-2">Key 指纹：{{ demo?.key_fingerprint || '—' }}</div></div>
            <div class="stat-card" style="padding: 11px 13px"><div class="label">下单能力</div><div class="strong down">已禁用</div><div class="xs muted mt-2">order_placement_enabled = {{ demo?.order_placement_enabled ?? false }}</div></div>
          </div>
          <div class="form-row mt-3">
            <div class="field" style="flex: 2; min-width: 150px"><label>API Key（Demo）</label><input v-model.trim="demoForm.api_key" class="input" placeholder="demo key" autocomplete="off" /></div>
            <div class="field" style="flex: 2; min-width: 140px"><label>Secret</label><input v-model="demoForm.secret" type="password" class="input" autocomplete="off" /></div>
            <div class="field" style="flex: 1; min-width: 110px"><label>Passphrase</label><input v-model="demoForm.passphrase" type="password" class="input" autocomplete="off" /></div>
            <button class="btn" :disabled="demoBusy" @click="connectDemo">{{ demo?.connected ? '重新登记' : '登记 Demo Key' }}</button>
          </div>
          <div v-if="demoError" class="alert error mt-2">{{ demoError }}</div>
        </div>
      </div>
    </div>

    <div class="panel" style="margin-top: 14px">
      <div class="panel-head"><div class="panel-title">当前持仓</div><span class="xs muted">{{ positions.length }} 个 · 可按市价模拟平仓</span></div>
      <div class="panel-body flush">
        <div class="table-wrap">
          <table class="tbl">
            <thead><tr><th>ID</th><th>账户</th><th>策略</th><th>品种</th><th>方向</th><th class="num">数量</th><th class="num">开仓价</th><th class="num">标记价</th><th class="num">保证金</th><th class="num">浮动盈亏</th><th class="num">收益率</th><th>止损 / 止盈</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="p in positions" :key="p.id">
                <td class="mono">{{ p.id }}</td><td class="mono">{{ p.account_id }}</td><td class="mono xs">{{ p.strategy_id || '—' }}</td>
                <td><router-link :to="'/instrument/' + p.inst_id">{{ p.inst_id }}</router-link></td>
                <td><span class="tag" :class="p.side === 'LONG' ? 'green' : 'red'">{{ p.side }}</span></td>
                <td class="num mono">{{ p.size ?? p.qty }}</td>
                <td class="num mono">{{ fmtPrice(p.entry_price) }}</td>
                <td class="num mono">{{ fmtPrice(p.mark_price) }}</td>
                <td class="num mono">{{ fmtNum(p.margin) }}</td>
                <td class="num mono" :class="pnlClass(p.unrealized_pnl)">{{ fmtNum(p.unrealized_pnl) }}</td>
                <td class="num mono" :class="pnlClass(p.unrealized_pct)">{{ fmtPct(p.unrealized_pct) }}</td>
                <td class="mono xs">{{ fmtPrice(p.stop_loss) }} / {{ fmtPrice(p.take_profit) }}</td>
                <td><button class="btn xs danger" :disabled="closingId === p.id" @click="closePos(p)">{{ closingId === p.id ? '平仓中…' : '市价模拟平仓' }}</button></td>
              </tr>
              <tr v-if="!positions.length"><td colspan="13"><div class="empty">当前无模拟持仓（策略产生可执行信号且通过风控后会自动模拟开仓）</div></td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="grid grid-2" style="margin-top: 14px">
      <div class="panel">
        <div class="panel-head"><div class="panel-title">模拟委托</div><span class="xs muted">最近 {{ orders.length }} 条</span></div>
        <div class="panel-body flush">
          <div class="table-wrap" style="max-height: 300px; overflow-y: auto">
            <table class="tbl">
              <thead><tr><th>时间</th><th>品种</th><th>方向</th><th class="num">委托价</th><th class="num">数量</th><th>状态</th><th>原因</th></tr></thead>
              <tbody>
                <tr v-for="o in orders" :key="o.id">
                  <td class="mono xs">{{ fmtTimeShort(o.created_at) }}</td>
                  <td>{{ o.inst_id }}</td>
                  <td><span class="tag" :class="o.side === 'BUY' ? 'green' : 'red'">{{ o.side }}</span></td>
                  <td class="num mono">{{ fmtPrice(o.price) }}</td>
                  <td class="num mono">{{ o.size }}</td>
                  <td><span class="tag" :class="o.status === 'FILLED' ? 'green' : o.status === 'REJECTED' ? 'red' : 'gold'">{{ o.status }}</span></td>
                  <td class="xs muted wrap">{{ o.reason || '—' }}</td>
                </tr>
                <tr v-if="!orders.length"><td colspan="7"><div class="empty">暂无模拟委托</div></td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
      <div class="panel">
        <div class="panel-head"><div class="panel-title">模拟成交</div><span class="xs muted">最近 {{ fills.length }} 条</span></div>
        <div class="panel-body flush">
          <div class="table-wrap" style="max-height: 300px; overflow-y: auto">
            <table class="tbl">
              <thead><tr><th>时间</th><th>账户</th><th class="num">成交价</th><th class="num">数量</th><th class="num">手续费</th><th class="num">已实现盈亏</th><th>备注</th></tr></thead>
              <tbody>
                <tr v-for="f in fills" :key="f.id">
                  <td class="mono xs">{{ fmtTimeShort(f.ts) }}</td>
                  <td class="mono">{{ f.account_id }}</td>
                  <td class="num mono">{{ fmtPrice(f.fill_price) }}</td>
                  <td class="num mono">{{ f.fill_size }}</td>
                  <td class="num mono">{{ fmtNum(f.fee, 4) }}</td>
                  <td class="num mono" :class="pnlClass(f.realized_pnl)">{{ fmtNum(f.realized_pnl) }}</td>
                  <td class="xs muted">{{ f.note || '—' }}</td>
                </tr>
                <tr v-if="!fills.length"><td colspan="7"><div class="empty">暂无模拟成交</div></td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { get, post, errorText } from '@/api/client'
import { fmtNum, fmtPct, fmtPrice, fmtTimeShort, pnlClass } from '@/utils/format'
import { toast } from '@/utils/toast'

const perf = ref<any>(null)
const positions = ref<any[]>([])
const orders = ref<any[]>([])
const fills = ref<any[]>([])
const demo = ref<any>(null)
const acting = ref(false)
const accBusy = ref(false)
const demoBusy = ref(false)
const demoError = ref('')
const closingId = ref<number | null>(null)
const accForm = reactive({ name: '', strategy_id: 'manual', initial_balance: '10000' })
const demoForm = reactive({ api_key: '', secret: '', passphrase: '' })

const summary = computed(() => perf.value?.summary || null)
const accounts = computed(() => perf.value?.accounts || [])
const engine = computed(() => perf.value?.engine || null)

async function loadAll() {
  try {
    const [p, pos, o, f, ds] = await Promise.all([
      get('/api/v1/paper/performance'),
      get('/api/v1/paper/positions'),
      get('/api/v1/paper/orders', { limit: 100 }),
      get('/api/v1/paper/fills', { limit: 100 }),
      get('/api/v1/okx-demo/status'),
    ])
    perf.value = p
    positions.value = pos.items || []
    orders.value = o.items || []
    fills.value = f.items || []
    demo.value = ds.okx_demo || null
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

async function createAccount() {
  accBusy.value = true
  try {
    const name = accForm.name || `账户 ${Date.now() % 100000}`
    const strat = accForm.strategy_id || 'manual'
    await post('/api/v1/paper/accounts', { name, strategy_id: strat, initial_balance: String(accForm.initial_balance || '10000') })
    toast('模拟账户已创建', 'ok')
    accForm.name = ''
    await loadAll()
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    accBusy.value = false
  }
}

async function toggleEngine(pause: boolean) {
  acting.value = true
  try {
    await post(`/api/v1/paper/engine/${pause ? 'pause' : 'start'}`)
    toast(pause ? '模拟引擎已暂停' : '模拟引擎已恢复', 'ok')
    await loadAll()
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    acting.value = false
  }
}

async function closePos(p: any) {
  closingId.value = p.id
  try {
    await post(`/api/v1/paper/positions/${p.id}/close`)
    toast(`已模拟平仓 #${p.id}`, 'ok')
    await loadAll()
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    closingId.value = null
  }
}

async function connectDemo() {
  demoBusy.value = true
  demoError.value = ''
  try {
    const r = await post('/api/v1/okx-demo/connect', { api_key: demoForm.api_key, secret: demoForm.secret, passphrase: demoForm.passphrase, mode: 'DEMO' })
    demo.value = r
    demoForm.api_key = ''
    demoForm.secret = ''
    demoForm.passphrase = ''
    toast('Demo Key 已登记（仅占位，不会下单）', 'ok')
  } catch (e: any) {
    demoError.value = errorText(e)
    toast(demoError.value, 'err')
  } finally {
    demoBusy.value = false
  }
}

onMounted(loadAll)
</script>