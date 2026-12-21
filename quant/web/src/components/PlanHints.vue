<script setup>
import { computed } from 'vue'
import { Info } from 'lucide-vue-next'
import { normalizeHints } from '../lib/plans'
import { cn } from '../lib/utils'

const props = defineProps({
  plan: { type: Object, default: null },
})

const hints = computed(() => normalizeHints(props.plan))
</script>

<template>
  <div>
    <ul v-if="hints.length" class="space-y-2">
      <li
        v-for="(hint, index) in hints"
        :key="`${hint.text}-${index}`"
        :class="cn(
          'flex items-start gap-2 rounded-lg border px-3 py-2 text-sm',
          hint.level === 'success'
            ? 'border-success bg-success-soft text-success'
            : hint.level === 'danger' || hint.level === 'error'
              ? 'border-destructive bg-background text-destructive'
              : 'border-warning/40 bg-warning-soft text-warning'
        )"
      >
        <Info class="mt-0.5 h-4 w-4 shrink-0" />
        <span>{{ hint.text }}</span>
      </li>
    </ul>
    <p v-else class="rounded-lg border border-dashed px-3 py-2 text-sm text-muted-foreground">
      暂无需要确认的提示。
    </p>
  </div>
</template>
