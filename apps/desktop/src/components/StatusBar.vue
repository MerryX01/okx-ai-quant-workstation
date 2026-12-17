<template>
  <header class="statusbar">
    <div class="brand">
      <div class="brand-logo">OK</div>
      <div>
        <div class="brand-title">OKX AI 量化工作站</div>
        <div class="brand-sub">本地个人版 · 仅公开行情与模拟交易</div>
      </div>
    </div>
    <div class="status-items">
      <span class="status-chip" title="当前运行环境">
        <span class="env-badge" :class="'env-' + env">{{ env }}</span>
        <b>环境</b>
      </span>
      <span class="status-chip" :title="status?.okx?.rest_last_error || 'OKX 公开行情连接状态'">
        <span class="dot" :class="wsConnected ? 'ok' : (serviceOk ? 'warn' : 'err')"></span>
        OKX 行情 <b>{{ wsConnected ? 'WS 实时' : (serviceOk ? 'REST 轮询' : '不可用') }}</b>
      </span>
      <span class="status-chip" title="最近一次行情/扫描更新时间">
        <span class="dot" :class="dataFresh ? 'ok' : (serviceOk ? 'warn' : 'err')"></span>
        数据更新 <b>{{ lastUpdateText }}</b>
      </span>
      <span class="status-chip" title="本地 Python 量化服务状态">
        <span class="dot" :class="serviceOk ? 'ok' : 'err'"></span>
        Python 服务 <b>{{ serviceOk ? '运行中 ' + (status?.service?.version || '') : '离线' }}</b>
      </span>
      <span class="status-chip" :title="aiTitle">
        <span class="dot" :class="ai?.enabled ? (ai?.llm_configured ? 'ok' : 'warn') : 'err'"></span>
        AI <b>{{ ai?.llm_configured ? (ai?.model || ai?.provider) : '规则分析师' }}</b>
      </span>
      <span class="status-chip" title="全局风控状态">
        <span class="dot" :class="halted ? 'err' : (serviceOk ? 'ok' : 'warn')"></span>
        风控 <b :class="halted ? 'down' : ''">{{ halted ? '已熔断' : (risk?.status || '—') }}</b>
      </span>
    </div>
    <span class="status-chip" title="首期实盘交易硬关闭：不会向任何交易所发送真实订单">
      <span class="dot err"></span>实盘 <b class="down">已关闭</b>
    </span>
  </header>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { session } from '@/stores/session'

const now = ref(Date.now())
let timer: number | undefined

const status = computed<any>(() => session.status)
const env = computed(() => status.value?.service?.env || 'PUBLIC')
const serviceOk = computed(() => !session.statusError && status.value?.service?.status === 'running')
const wsConnected = computed(() => (status.value?.okx?.ws_state || status.value?.market?.quality?.ws_state) === 'connected')
const ai = computed<any>(() => status.value?.ai || {})
const risk = computed<any>(() => status.value?.risk || {})
const halted = computed(() => !!risk.value?.halted)

const aiTitle = computed(() => ai.value?.llm_configured ? `LLM: ${ai.value?.provider} / ${ai.value?.model}` : '当前为离线规则分析师（未配置 LLM，不消耗外部调用）')

const lastUpdateText = computed(() => {
  if (!serviceOk.value) return '—'
  const raw = status.value?.market?.last_ws_message_at || status.value?.market?.last_update_at || status.value?.market?.scan?.last_scan_at
  if (!raw) return '等待中'
  const t = new Date(raw).getTime()
  if (Number.isNaN(t)) return '—'
  const sec = Math.max(0, Math.round((now.value - t) / 1000))
  if (sec < 60) return `${sec} 秒前`
  if (sec < 3600) return `${Math.floor(sec / 60)} 分钟前`
  return new Date(raw).toLocaleTimeString('zh-CN', { hour12: false })
})
const dataFresh = computed(() => {
  const raw = status.value?.market?.last_ws_message_at || status.value?.market?.last_update_at
  if (!raw) return false
  return now.value - new Date(raw).getTime() < 120000
})

onMounted(() => {
  timer = window.setInterval(() => (now.value = Date.now()), 5000)
})
onUnmounted(() => timer && window.clearInterval(timer))
</script>