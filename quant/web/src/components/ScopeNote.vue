<script setup>
import { computed } from 'vue'
import { scopeNote } from '../lib/screeningScope'

/**
 * 「筛选 ≠ 预警」的固定说明：不可关闭，句式来自 `lib/screeningScope.js`。
 * 页面只传主语（筛选 / 均线位置），文案不在这里写死。
 */
const props = defineProps({ subject: { type: String, required: true } })
const text = computed(() => scopeNote(props.subject))
</script>

<template>
  <p class="mb-4 rounded-lg bg-secondary/50 px-3 py-2 text-xs text-muted-foreground">
    {{ text }}
  </p>
</template>
