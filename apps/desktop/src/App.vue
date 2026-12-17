<template>
  <div class="app-shell">
    <StatusBar />
    <div class="app-body">
      <SideNav />
      <main class="app-main">
        <router-view v-slot="{ Component }">
          <component :is="Component" :key="route.fullPath" />
        </router-view>
      </main>
    </div>
    <div class="toast">
      <div v-for="t in toasts" :key="t.id" class="toast-item" :class="t.kind">{{ t.text }}</div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, reactive } from 'vue'
import { useRoute } from 'vue-router'
import StatusBar from '@/components/StatusBar.vue'
import SideNav from '@/components/SideNav.vue'
import { startSession, stopSession } from '@/stores/session'
import { toastState } from '@/utils/toast'

const route = useRoute()
const toasts = reactive(toastState.items)

onMounted(() => startSession())
onUnmounted(() => stopSession())
</script>