<template>
  <div class="state-box" :class="{ error }">
    <template v-if="loading"><span class="spinner"></span>{{ loadingText || '加载中…' }}</template>
    <template v-else>{{ error || text || '暂无数据' }}</template>
  </div>
</template>

<script setup lang="ts">
defineProps<{ loading?: boolean; error?: string; text?: string; loadingText?: string }>()
</script>