<template>
  <div>
    <div class="page-head">
      <div>
        <h1>交易记录</h1>
        <div class="sub">模拟成交、策略信号与实盘逐笔人工审批（设计预留、硬关闭）。所有记录来自本地数据库，不造假数据。</div>
      </div>
      <div class="page-actions"><button class="btn" @click="loadAll">刷新</button></div>
    </div>

    <div class="alert warn" style="margin-bottom: 14px">
      <span>实盘审批为只读确认单流程：AI、定时任务、自动重试都不能确认订单。<b>首期构建 LIVE_TRADING_ENABLED=false 硬关闭</b>，点击“人工批准”也只会返回 <code class="inline">LIVE_DISABLED</code> 并写入审计日志，不会发送任何真实订单。</span>
    </div>

    <div class="panel">
      <div class="panel-head"><div class="panel-title">实盘审批队列 <span class="hint">逐笔人工确认设计 · 当前硬关闭</span></div>
        <span class="xs muted">待处理 {{ pendingCount }} 条</span></div>
      <div class="panel-body">
        <div class="form-row" style="margin-bottom: 12px">
          <div class="field"><label>品种</label><input v-model.trim="propForm.inst_id" class="input" placeholder="BTC-USDT" /></div>
          <div class="field" style="max-width: 100px"><label>方向</label><select v-model="propForm.side" class="select"><option value="BUY">BUY</option><option value="SELL">SELL</option></select></div>
          <div class="field" style="max-width: 110px"><label>类型</label><select v-model="propForm.ord_type" class="select"><option value="limit">limit</option><option value="market">market</option></select></div>
          <div class="field" style="max-width: 120px"><label>价格</label><input v-model="propForm.price" class="input" /></div>
          <div class="field" style="max-width: 110px"><label>数量</label><input v-model="propForm.size" class="input" /></div>
          <button class="btn" :disabled="propBusy" @click="createProposal">生成只读确认单</button>
          <span class="xs muted" style="padding-bottom: 8px">仅生成审批单预览，不构成下单</span>
        </div>
        <div v-if="propError" class="alert error" style="margin-bottom: 10px">{{ propError }}</div>
        <div class="table-wrap">
          <table class="tbl">
            <thead><tr><th>ID</th><th>品种</th><th>方向</th><th class="num">价格</th><th class="num">数量</th><th class="num">名义价值</th><th class="num">预估费用</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="p in proposals" :key="p.proposal_id || p.id">
                <td class="mono xs">{{ p.proposal_id || p.id }}</td>
                <td>{{ p.sheet?.inst_id || p.inst_id }} <span class="xs muted">{{ p.sheet?.inst_type || p.inst_type }}</span></td>
                <td><span class="tag" :class="(p.sheet?.side || p.side) === 'BUY' ? 'green' : 'red'">{{ p.sheet?.side || p.side }}</span></td>
                <td class="num mono">{{ fmtPrice(p.sheet?.price ?? p.price) }}</td>
                <td class="num mono">{{ p.sheet?.size ?? p.size }}</td>
                <td class="num mono">{{ fmtNum(p.sheet?.notional_usdt ?? p.notional_usdt) }}</td>
                <td class="num mono">{{ fmtNum(p.sheet?.est_fee_usdt ?? p.est_fee_usdt, 4) }}</td>
                <td><span class="tag" :class="statusCls(p.status)">{{ p.status }}</span></td>
                <td class="mono xs">{{ fmtTimeShort(p.created_at) }}</td>
                <td>
                  <template v-if="p.status === 'PENDING'">
                    <button class="btn xs danger" :disabled="actingId === p.proposal_id" @click="approve(p)">人工批准（预期被拒）</button>
                    <button class="btn xs" style="margin-left: 4px" :disabled="actingId === p.proposal_id" @click="reject(p)">拒绝</button>
                  </template>
                  <span v-else class="xs muted">—</span>
                </td>
              </tr>
              <tr v-if="!proposals.length"><td colspan="10"><div class="empty">暂无审批单</div></td></tr>
            </tbody>
          </table>
        </div>
        <div v-if="lastApproveMsg" class="alert info mt-2">{{ lastApproveMsg }}</div>
      </div>
    </div>

    <div class="panel">
      <div class="panel-head"><div class="panel-title">模拟成交记录</div><span class="xs muted">{{ fills.length }} 条</span></div>
      <div class="panel-body flush">
        <table class="tbl">
          <thead><tr><th>成交 ID</th><th>时间</th><th>账户</th><th class="num">成交价</th><th class="num">数量</th><th class="num">手续费</th><th class="num">已实现盈亏</th><th>备注</th></tr></thead>
          <tbody>
            <tr v-for="f in fills" :key="f.id">
              <td class="mono">{{ f.id }}</td><td class="mono xs">{{ fmtTime(f.ts) }}</td><td class="mono">{{ f.account_id }}</td>
              <td class="num mono">{{ fmtPrice(f.fill_price) }}</td><td class="num mono">{{ f.fill_size }}</td>
              <td class="num mono">{{ fmtNum(f.fee, 4) }}</td><td class="num mono" :class="pnlClass(f.realized_pnl)">{{ fmtNum(f.realized_pnl) }}</td>
              <td class="xs muted">{{ f.note || '—' }}</td>
            </tr>
            <tr v-if="!fills.length"><td colspan="8"><div class="empty">暂无模拟成交</div></td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-head"><div class="panel-title">策略信号流水</div><span class="xs muted">最近 {{ signals.length }} 条</span></div>
      <div class="panel-body flush">
        <div class="table-wrap" style="max-height: 360px; overflow-y: auto">
          <table class="tbl">
            <thead><tr><th>时间</th><th>策略</th><th>品种</th><th>周期</th><th>方向</th><th>类型</th><th>状态</th><th class="num">入场参考</th><th class="num">止损</th><th class="num">止盈</th></tr></thead>
            <tbody>
              <tr v-for="s in signals" :key="s.signal_id || s.id">
                <td class="mono xs">{{ fmtTimeShort(s.created_at) }}</td>
                <td class="mono xs">{{ s.strategy_id }}</td>
                <td><router-link :to="'/instrument/' + s.inst_id">{{ s.inst_id }}</router-link></td>
                <td>{{ s.timeframe }}</td>
                <td><span class="tag" :class="s.direction === 'LONG' ? 'green' : s.direction === 'SHORT' ? 'red' : 'gray'">{{ s.direction }}</span></td>
                <td>{{ s.signal_type }}</td>
                <td><span class="tag" :class="s.status === 'ACTIVE' ? 'blue' : 'gray'">{{ s.status || '—' }}</span></td>
                <td class="num mono">{{ fmtPrice(s.entry_reference) }}</td>
                <td class="num mono">{{ fmtPrice(s.stop_reference) }}</td>
                <td class="num mono">{{ fmtPrice(s.take_profit_reference) }}</td>
              </tr>
              <tr v-if="!signals.length"><td colspan="10"><div class="empty">暂无策略信号</div></td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="panel">
      <div class="panel-head"><div class="panel-title">模拟委托记录</div><span class="xs muted">{{ orders.length }} 条</span></div>
      <div class="panel-body flush">
        <table class="tbl">
          <thead><tr><th>时间</th><th>策略</th><th>品种</th><th>方向</th><th class="num">委托价</th><th class="num">数量</th><th>状态</th><th>原因</th></tr></thead>
          <tbody>
            <tr v-for="o in orders" :key="o.id">
              <td class="mono xs">{{ fmtTimeShort(o.created_at) }}</td><td class="mono xs">{{ o.strategy_id }}</td><td>{{ o.inst_id }}</td>
              <td><span class="tag" :class="o.side === 'BUY' ? 'green' : 'red'">{{ o.side }}</span></td>
              <td class="num mono">{{ fmtPrice(o.price) }}</td><td class="num mono">{{ o.size }}</td>
              <td><span class="tag" :class="o.status === 'FILLED' ? 'green' : o.status === 'REJECTED' ? 'red' : 'gold'">{{ o.status }}</span></td>
              <td class="xs muted wrap">{{ o.reason || '—' }}</td>
            </tr>
            <tr v-if="!orders.length"><td colspan="8"><div class="empty">暂无模拟委托</div></td></tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { get, post, errorText, ApiError } from '@/api/client'
import { fmtNum, fmtPrice, fmtTime, fmtTimeShort, pnlClass } from '@/utils/format'
import { toast } from '@/utils/toast'

const proposals = ref<any[]>([])
const fills = ref<any[]>([])
const orders = ref<any[]>([])
const signals = ref<any[]>([])
const actingId = ref('')
const propBusy = ref(false)
const propError = ref('')
const lastApproveMsg = ref('')
const propForm = reactive({ inst_id: 'BTC-USDT', side: 'BUY', ord_type: 'limit', price: '1000', size: '0.001' })

const pendingCount = computed(() => proposals.value.filter((p) => p.status === 'PENDING').length)

function statusCls(s: any) {
  return s === 'PENDING' ? 'gold' : s === 'REJECTED' ? 'gray' : s === 'EXPIRED' ? 'gray' : 'blue'
}

async function loadAll() {
  try {
    const [pv, f, o, ss] = await Promise.all([
      get('/api/v1/live/proposals'),
      get('/api/v1/paper/fills', { limit: 100 }),
      get('/api/v1/paper/orders', { limit: 100 }),
      get('/api/v1/strategies'),
    ])
    proposals.value = pv.items || []
    fills.value = f.items || []
    orders.value = o.items || []
    const all: any[] = []
    for (const s of ss.items || []) {
      try {
        const r = await get(`/api/v1/strategies/${s.strategy_id}/signals`, { limit: 50 })
        all.push(...(r.items || []))
      } catch {
        /* ignore single strategy signal failure */
      }
    }
    all.sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')))
    signals.value = all.slice(0, 120)
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

async function createProposal() {
  propBusy.value = true
  propError.value = ''
  try {
    await post('/api/v1/live/proposals', {
      inst_id: propForm.inst_id.toUpperCase(), side: propForm.side, ord_type: propForm.ord_type,
      price: String(propForm.price), size: String(propForm.size), strategy_id: 'manual', signal_source: 'manual',
    })
    toast('只读确认单已生成（不会下单）', 'ok')
    await loadAll()
  } catch (e: any) {
    propError.value = errorText(e)
    toast(propError.value, 'err')
  } finally {
    propBusy.value = false
  }
}

async function approve(p: any) {
  actingId.value = p.proposal_id
  lastApproveMsg.value = ''
  try {
    await post(`/api/v1/live/proposals/${p.proposal_id}/approve`)
    lastApproveMsg.value = '意外：审批接口没有拒绝'
    await loadAll()
  } catch (e: any) {
    if (e instanceof ApiError && e.code === 'LIVE_DISABLED') {
      lastApproveMsg.value = `已按设计拒绝：${e.message}（LIVE_DISABLED）—— 已写入审计日志，未发送任何订单。`
      toast('实盘硬关闭：审批被拒绝（LIVE_DISABLED）', 'ok')
    } else {
      toast(errorText(e), 'err')
    }
    await loadAll()
  } finally {
    actingId.value = ''
  }
}

async function reject(p: any) {
  actingId.value = p.proposal_id
  try {
    await post(`/api/v1/live/proposals/${p.proposal_id}/reject`, { reason: '用户在交易记录页拒绝' })
    toast('审批单已拒绝', 'ok')
    await loadAll()
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    actingId.value = ''
  }
}

onMounted(loadAll)
</script>