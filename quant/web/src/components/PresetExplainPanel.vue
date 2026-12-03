<script setup>
import { ChevronDown } from 'lucide-vue-next'
import { cn } from '../lib/utils'
import GlossaryText from './GlossaryText.vue'

/**
 * 「这套条件在找什么」说明面板（04 号票）：/screen 用它渲染方案说明，
 * /ma 下一票复用同一组件（05 号票），内容全部来自后端 `explain`，前端只排版、不拼业务口径。
 *
 * 三件事固定住：
 * - 顺序：一句话定义 → 判定条件 → 前置硬过滤 → 排序与截断 → 不适合 → 注意；
 *   缺哪段就整段不渲染，不留空标题。
 * - 展开/收起是纯展示状态，不触发任何请求；切换方案由页面把 `open` 置回 false。
 * - 元数据失败时降级为一行「说明加载失败，重试」，不占掉整块页面。
 */
const props = defineProps({
  summary: { type: String, default: '' },
  explain: { type: Object, default: null },
  terms: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  failed: { type: Boolean, default: false },
  open: { type: Boolean, default: false },
  // 前置硬过滤与排序截断是「全市场扫一遍」才成立的两段：/ma 是自选当日读数，
  // 不过滤也不截断，所以关掉它们，只共用判定条件与边界说明（05 号票）
  showFilters: { type: Boolean, default: true },
  showRanking: { type: Boolean, default: true },
})
const emit = defineEmits(['update:open', 'retry'])

// 标题两类页面共用一处，/ma 不必再写一遍
const TITLE = '这套条件在找什么'
const BODY_ID = 'preset-explain-body'

const textList = (value) => (Array.isArray(value) ? value.filter(Boolean) : [])
</script>

<template>
  <section class="mb-4 rounded-xl border bg-card text-card-foreground shadow-sm">
    <div class="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5">
      <button
        v-if="explain"
        type="button"
        class="flex items-center gap-1.5 text-left text-sm font-medium hover:text-primary"
        :aria-expanded="open ? 'true' : 'false'"
        :aria-controls="BODY_ID"
        @click="emit('update:open', !open)"
      >
        <ChevronDown :class="cn('h-4 w-4 transition-transform', open && 'rotate-180')" />
        {{ TITLE }}
      </button>
      <span v-else class="text-sm font-medium">{{ TITLE }}</span>

      <span v-if="loading" class="text-xs text-muted-foreground">说明加载中…</span>
      <button
        v-else-if="failed"
        type="button"
        class="text-xs text-destructive underline underline-offset-2"
        @click="emit('retry')"
      >
        说明加载失败，重试
      </button>
      <span v-else-if="summary && !open" class="text-xs text-muted-foreground">{{ summary }}</span>
    </div>

    <div
      v-if="open && explain"
      :id="BODY_ID"
      class="space-y-3 break-words border-t px-4 py-3 text-xs text-muted-foreground"
    >
      <div v-if="summary">
        <p class="font-medium text-foreground/70">一句话定义</p>
        <p class="mt-1 text-sm text-foreground">
          <GlossaryText :text="summary" :terms="terms" />
        </p>
      </div>

      <div v-if="textList(explain.conditions).length">
        <p class="font-medium text-foreground/70">判定条件</p>
        <ul class="mt-1 list-disc space-y-1 pl-4">
          <li v-for="(text, index) in textList(explain.conditions)" :key="`condition-${index}`">
            <GlossaryText :text="text" :terms="terms" />
          </li>
        </ul>
      </div>

      <div v-if="showFilters && textList(explain.filters).length">
        <p class="font-medium text-foreground/70">前置硬过滤（所有方案共用，先过滤再比条件）</p>
        <ul class="mt-1 list-disc space-y-1 pl-4">
          <li v-for="(text, index) in textList(explain.filters)" :key="`filter-${index}`">
            <GlossaryText :text="text" :terms="terms" />
          </li>
        </ul>
      </div>

      <p v-if="showRanking && explain.ranking">
        <span class="font-medium text-foreground/70">排序与截断：</span>
        <GlossaryText :text="explain.ranking" :terms="terms" />
      </p>

      <p v-if="explain.notFor">
        <span class="font-medium text-foreground/70">不适合：</span>
        <GlossaryText :text="explain.notFor" :terms="terms" />
      </p>

      <div v-if="textList(explain.caveats).length">
        <p class="font-medium text-foreground/70">注意</p>
        <ul class="mt-1 list-disc space-y-1 pl-4">
          <li v-for="(text, index) in textList(explain.caveats)" :key="`caveat-${index}`">
            <GlossaryText :text="text" :terms="terms" />
          </li>
        </ul>
      </div>
    </div>
  </section>
</template>
