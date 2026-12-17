<template>
  <nav class="sidenav">
    <router-link v-for="r in navs" :key="r.path" :to="r.path" class="nav-item" :class="{ active: isActive(r.path) }">
      <span class="nav-icon">{{ r.icon }}</span><span>{{ r.title }}</span>
    </router-link>
    <div class="nav-foot">
      <div>PUBLIC 公开行情</div>
      <div>仅研究 / 回测 / 本地模拟盘</div>
      <div style="margin-top: 6px">首期实盘硬关闭 · v{{ session.version?.app || '0.1.0' }}</div>
    </div>
  </nav>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { session } from '@/stores/session'

const route = useRoute()
const router = useRouter()
const navs = computed(() =>
  router.getRoutes()
    .filter((r) => r.meta?.title && !r.meta?.hidden)
    .sort((a, b) => order(a.path) - order(b.path))
    .map((r) => ({ path: r.path, title: String(r.meta.title), icon: String(r.meta.icon || '•') })),
)
function order(p: string) {
  return ['/market', '/scan', '/watchlist', '/ai', '/strategies', '/backtests', '/paper', '/journal', '/risk', '/settings'].indexOf(p)
}
function isActive(path: string) {
  return route.path === path || (path === '/market' && route.path.startsWith('/instrument'))
}
</script>