<template>
  <div ref="el" class="chart-box" :class="{ tall, short: !tall && small }"></div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'

const props = defineProps<{
  candles?: any[]
  points?: { time: number | string; value: number }[]
  kind?: 'candle' | 'area' | 'line'
  tall?: boolean
  small?: boolean
  height?: number
  /** 相同 key 下的数据变化按“只更新最后一根 K 线”处理，避免实时推送重置用户缩放位置 */
  liveKey?: string
}>()

const el = ref<HTMLDivElement | null>(null)
let chart: any = null
let series: any = null
let ro: ResizeObserver | null = null
let renderedLiveKey: string | null = null
let lastRenderedTime: number | null = null

function toTime(t: any): any {
  if (typeof t === 'number') return t > 1e11 ? Math.floor(t / 1000) : t
  const d = new Date(t)
  return Number.isNaN(d.getTime()) ? Math.floor(Date.now() / 1000) : Math.floor(d.getTime() / 1000)
}

function css(name: string, fallback: string) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return v || fallback
}

async function init() {
  if (!el.value) return
  const lw: any = await import('lightweight-charts')
  const { createChart } = lw
  chart = createChart(el.value, {
    autoSize: true,
    layout: { background: { type: 'solid', color: 'transparent' }, textColor: css('--muted', '#7d8ba3'), fontSize: 11, fontFamily: 'Segoe UI, Microsoft YaHei, sans-serif' },
    grid: { vertLines: { color: 'rgba(31,43,64,.55)' }, horzLines: { color: 'rgba(31,43,64,.55)' } },
    rightPriceScale: { borderColor: 'rgba(31,43,64,.9)' },
    timeScale: { borderColor: 'rgba(31,43,64,.9)', timeVisible: true, secondsVisible: false, rightOffset: 4 },
    crosshair: { mode: 1 },
    handleScroll: { mouseWheel: true, pressedMouseMove: true },
    handleScale: { mouseWheel: true, pinch: true },
  })
  const kind = props.kind || 'candle'
  if (kind === 'candle') {
    const closes = (props.candles || []).map((c) => Number(c.close)).filter((n) => Number.isFinite(n) && n > 0)
    const last = closes.length ? closes[closes.length - 1] : 100
    const precision = last >= 1000 ? 2 : last >= 1 ? 4 : last >= 0.01 ? 6 : 8
    series = chart.addCandlestickSeries({
      upColor: '#16c784', downColor: '#ea3943', wickUpColor: '#16c784', wickDownColor: '#ea3943',
      borderUpColor: '#16c784', borderDownColor: '#ea3943',
      priceFormat: { type: 'price', precision, minMove: Math.pow(10, -precision) },
    })
  } else if (kind === 'area') {
    series = chart.addAreaSeries({
      lineColor: '#3d7dff', topColor: 'rgba(61,125,255,.35)', bottomColor: 'rgba(61,125,255,.02)', lineWidth: 2,
      priceFormat: { type: 'price', precision: 2, minMove: 0.01 },
    })
  } else {
    series = chart.addLineSeries({ color: '#f0b90b', lineWidth: 2 })
  }
  render()
  ro = new ResizeObserver(() => chart?.applyOptions({ width: el.value?.clientWidth || 300, height: el.value?.clientHeight || 300 }))
  ro.observe(el.value)
}

function render() {
  if (!series) return
  const kind = props.kind || 'candle'
  if (kind === 'candle') {
    const data = (props.candles || [])
      .map((c) => ({ time: toTime(c.ts), open: Number(c.open), high: Number(c.high), low: Number(c.low), close: Number(c.close) }))
      .filter((c) => Number.isFinite(c.open) && Number.isFinite(c.close))
      .sort((a, b) => a.time - b.time)
    // dedupe timestamps (lightweight-charts requires strictly ascending)
    const seen = new Map<number, any>()
    for (const d of data) seen.set(d.time, d)
    const rows = Array.from(seen.values())
    if (props.liveKey && renderedLiveKey === props.liveKey && lastRenderedTime !== null && rows.length) {
      const last = rows[rows.length - 1]
      if (last.time >= lastRenderedTime) {
        // 实时推送：只替换/追加最后一根，不调用 fitContent，保留用户的缩放与拖动位置
        series.update(last)
        lastRenderedTime = last.time
        return
      }
    }
    series.setData(rows)
    renderedLiveKey = props.liveKey || null
    lastRenderedTime = rows.length ? rows[rows.length - 1].time : null
  } else {
    const data = (props.points || [])
      .map((p) => ({ time: toTime(p.time), value: Number(p.value) }))
      .filter((p) => Number.isFinite(p.value))
      .sort((a, b) => a.time - b.time)
    const seen = new Map<number, any>()
    for (const d of data) seen.set(d.time, d)
    series.setData(Array.from(seen.values()))
    renderedLiveKey = null
    lastRenderedTime = null
  }
  chart?.timeScale()?.fitContent()
}

watch(() => props.candles, render, { deep: false })
watch(() => props.points, render, { deep: false })
watch(() => props.liveKey, () => {
  // key 变化后先等父组件载入新数据；这里仅清除增量状态，下一次 render 会全量 setData
  renderedLiveKey = null
  lastRenderedTime = null
})

onMounted(init)
onUnmounted(() => {
  ro?.disconnect()
  chart?.remove()
  chart = null
})
</script>