<template>
  <div>
    <div class="page-head">
      <div>
        <h1>我的自选</h1>
        <div class="sub">自选最多 60 个；全部通过 OKX WS 实时推送 tickers + 多周期 K 线（L2）。当前 {{ items.length }} 个 <span class="tag" :class="session.wsState === 'open' ? 'green' : 'gold'" style="margin-left:6px">{{ session.wsState === 'open' ? 'WS 实时' : '重连中' }}</span></div>
      </div>
      <div class="page-actions">
        <button class="btn" @click="openImport = !openImport">{{ openImport ? '收起导入导出' : '导入 / 导出' }}</button>
        <button class="btn" :disabled="loading" @click="load()">刷新</button>
      </div>
    </div>

    <div class="panel" style="margin-bottom: 14px">
      <div class="panel-head"><div class="panel-title">添加自选 <span class="hint">支持 USDT 现货与 USDT 永续</span></div></div>
      <div class="panel-body">
        <div class="form-row">
          <div class="field" style="flex: 2">
            <label>品种代码（inst_id）</label>
            <input v-model.trim="form.inst_id" class="input" list="inst-list" placeholder="如 BTC-USDT / ETH-USDT-SWAP" @input="searchInst" />
            <datalist id="inst-list"><option v-for="i in suggestions" :key="i.inst_id" :value="i.inst_id">{{ i.base_ccy }} · {{ i.inst_type }}</option></datalist>
          </div>
          <div class="field" style="max-width: 110px"><label>优先级</label><input v-model.number="form.priority" type="number" class="input" /></div>
          <div class="field" style="flex: 2"><label>备注</label><input v-model.trim="form.note" class="input" placeholder="可选，例如：重点观察突破" /></div>
          <button class="btn primary" :disabled="adding || !form.inst_id" @click="add">{{ adding ? '添加中…' : '加入自选' }}</button>
        </div>
        <div v-if="suggestions.length" class="pills" style="margin-top: 10px">
          <button v-for="i in suggestions.slice(0, 8)" :key="i.inst_id" class="pill" @click="form.inst_id = i.inst_id">{{ i.inst_id }}</button>
        </div>
      </div>
    </div>

    <div v-if="openImport" class="panel" style="margin-bottom: 14px">
      <div class="panel-head"><div class="panel-title">导入 / 导出</div></div>
      <div class="panel-body">
        <div class="grid grid-2">
          <div>
            <div class="field-label mb-2">导出</div>
            <div class="flex gap-2">
              <button class="btn sm" @click="doExport('json')">导出 JSON</button>
              <button class="btn sm" @click="doExport('csv')">导出 CSV</button>
              <button v-if="exportText" class="btn sm" @click="copy(exportText)">复制</button>
            </div>
            <pre v-if="exportText" class="code mt-2" style="max-height: 180px">{{ exportText }}</pre>
          </div>
          <div>
            <div class="field-label mb-2">导入（JSON：{"items":[{"inst_id":"BTC-USDT","priority":1,"note":""}]} 或 CSV）</div>
            <textarea v-model="importText" class="textarea" rows="5" placeholder="粘贴 JSON 或 CSV 内容"></textarea>
            <div class="flex gap-2 mt-2 items-center">
              <select v-model="importMode" class="select"><option value="merge">合并（跳过已存在）</option><option value="replace">替换全部</option></select>
              <button class="btn sm primary" :disabled="!importText.trim()" @click="doImport">导入</button>
              <span v-if="importResult" class="xs muted">新增 {{ importResult.added?.length || 0 }} · 跳过 {{ importResult.skipped?.length || 0 }} · 无效 {{ importResult.invalid?.length || 0 }}</span>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="panel">
      <div class="panel-head">
        <div class="panel-title">自选列表</div>
        <span class="xs muted">OKX WS 实时推送 · 断线自动重连并轮询兜底</span>
      </div>
      <div class="panel-body flush">
        <StateBox v-if="loading && !items.length" loading />
        <div v-else-if="error" class="state-box error">{{ error }}</div>
        <div v-else class="table-wrap">
          <table class="tbl">
            <thead><tr><th>品种</th><th>分组</th><th class="num">最新价</th><th class="num">24H</th><th class="num">24H 成交额</th><th class="num">优先级</th><th>备注</th><th>行情</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="it in items" :key="it.inst_id">
                <td><router-link :to="'/instrument/' + it.inst_id" class="strong">{{ it.inst_id }}</router-link></td>
                <td><span class="tag" :class="it.group === 'SPOT' ? 'blue' : 'purple'">{{ it.group }}</span></td>
                <td class="num mono">{{ fmtPrice(it.last) }}</td>
                <td class="num mono" :class="pnlClass(it.change_24h_pct)">{{ fmtPct(it.change_24h_pct) }}</td>
                <td class="num mono">{{ fmtCompact(it.turnover_24h) }}</td>
                <td class="num">
                  <input v-model.number="it._priority" type="number" class="input" style="width: 68px; padding: 3px 6px" @change="update(it)" />
                </td>
                <td>
                  <input v-model="it._note" class="input" style="width: 100%; min-width: 150px; padding: 3px 7px" @keyup.enter="update(it)" @blur="update(it)" />
                </td>
                <td><span v-if="it.stale" class="tag gold">陈旧</span><span v-else class="tag green">新鲜</span></td>
                <td>
                  <button class="btn xs danger" @click="remove2(it)">移除</button>
                </td>
              </tr>
              <tr v-if="!items.length"><td colspan="9"><div class="empty">自选为空，添加你关注的品种开始跟踪</div></td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, reactive, ref } from 'vue'
import { del, get, post, put, errorText } from '@/api/client'
import { fmtCompact, fmtPct, fmtPrice, pnlClass } from '@/utils/format'
import { toast } from '@/utils/toast'
import { onStreamEvent, session } from '@/stores/session'
import { useMarketFocus } from '@/composables/useMarketFocus'
import StateBox from '@/components/StateBox.vue'

const items = ref<any[]>([])
const loading = ref(true)
const error = ref('')
const adding = ref(false)
const form = reactive({ inst_id: 'BTC-USDT', priority: 0, note: '' })
const suggestions = ref<any[]>([])
const openImport = ref(false)
const exportText = ref('')
const importText = ref('')
const importMode = ref('merge')
const importResult = ref<any>(null)

const { pushFocus } = useMarketFocus(() => ({ ticker_inst_ids: items.value.map((i) => i.inst_id) }))

async function load(silent = false) {
  if (!silent) loading.value = true
  try {
    const d = await get('/api/v1/market/watchlist')
    const mapped = (d.items || []).map((i: any) => ({ ...i, _priority: i.priority, _note: i.note || '' }))
    if (silent) {
      const prev = new Map(items.value.map((i: any) => [i.inst_id, i]))
      items.value = mapped.map((n: any) => {
        const p: any = prev.get(n.inst_id)
        return p ? { ...n, _priority: p._priority, _note: p._note } : n
      })
    } else {
      items.value = mapped
    }
    error.value = ''
  } catch (e: any) {
    if (!silent) error.value = errorText(e)
  } finally {
    if (!silent) loading.value = false
  }
  pushFocus()
}

let offStream: (() => void) | null = null
let fallbackTimer: number | undefined
onMounted(() => {
  load()
  offStream = onStreamEvent((evt: any) => {
    if (evt?.event_type === 'market.ticker.updated') {
      const p = evt.payload || {}
      const it = items.value.find((i: any) => i.inst_id === p.inst_id)
      if (!it) return
      if (p.last !== undefined && p.last !== null) it.last = p.last
      if (p.change_24h_pct !== undefined && p.change_24h_pct !== null) it.change_24h_pct = p.change_24h_pct
      if (p.turnover_24h !== undefined && p.turnover_24h !== null) it.turnover_24h = p.turnover_24h
      it.stale = false
    } else if (evt?.event_type === 'system.status' && evt.payload?.watchlist_changed) {
      load(true)
    }
  })
  fallbackTimer = window.setInterval(() => load(true), 20000)
})
onUnmounted(() => {
  offStream?.()
  if (fallbackTimer) window.clearInterval(fallbackTimer)
})

let searchTimer: number | undefined
function searchInst() {
  if (searchTimer) window.clearTimeout(searchTimer)
  searchTimer = window.setTimeout(async () => {
    if (!form.inst_id) {
      suggestions.value = []
      return
    }
    try {
      const d = await get('/api/v1/market/instruments', { search: form.inst_id, page_size: 10 })
      suggestions.value = d.items || []
    } catch {
      suggestions.value = []
    }
  }, 250)
}

async function add() {
  adding.value = true
  try {
    await post('/api/v1/market/watchlist', { inst_id: form.inst_id.toUpperCase(), priority: form.priority || 0, note: form.note })
    toast(`已加入自选：${form.inst_id}`, 'ok')
    form.note = ''
    await load()
  } catch (e: any) {
    toast(errorText(e), 'err')
  } finally {
    adding.value = false
  }
}

async function update(it: any) {
  if (it._priority === it.priority && it._note === (it.note || '')) return
  try {
    await put(`/api/v1/market/watchlist/${encodeURIComponent(it.inst_id)}`, { priority: Number(it._priority) || 0, note: it._note })
    it.priority = Number(it._priority) || 0
    it.note = it._note
    toast('已更新', 'ok')
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

async function remove2(it: any) {
  try {
    await del(`/api/v1/market/watchlist/${encodeURIComponent(it.inst_id)}`)
    toast(`已移除 ${it.inst_id}`, 'ok')
    await load()
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

async function doExport(fmt: string) {
  try {
    const d = await get('/api/v1/market/watchlist/export', { format: fmt })
    exportText.value = d.content || ''
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    toast('已复制到剪贴板', 'ok')
  } catch {
    toast('复制失败，请手动选择文本', 'err')
  }
}

async function doImport() {
  try {
    const d = await post('/api/v1/market/watchlist/import', { content: importText.value, format: importText.value.trim().startsWith('[') || importText.value.trim().startsWith('{') ? 'json' : 'csv', mode: importMode.value })
    importResult.value = d
    toast(`导入完成：新增 ${d.added?.length || 0}，跳过 ${d.skipped?.length || 0}`, 'ok')
    await load()
  } catch (e: any) {
    toast(errorText(e), 'err')
  }
}

</script>