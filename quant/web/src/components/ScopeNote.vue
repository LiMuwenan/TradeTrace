<script setup>
import { computed } from 'vue'
import { scopeNote } from '../lib/screeningScope'

/**
 * 「筛选 ≠ 预警」的固定说明：不可关闭，句式来自 `lib/screeningScope.js`。
 * 页面只传自己是哪一页（`screening` / `ma`），文案不在这里写死。
 */
const props = defineProps({ page: { type: String, default: 'screening' } })
const text = computed(() => scopeNote(props.page))
</script>

<template>
  <p class="mb-4 rounded-lg bg-secondary/50 px-3 py-2 text-xs text-muted-foreground">
    {{ text }}
  </p>
</template>
