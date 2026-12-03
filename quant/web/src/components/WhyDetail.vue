<script setup>
import { cn } from '../lib/utils'

/**
 * 结果行「为什么命中」的结构化明细（06 号票）：/screen 与 /ma 共用一块排版。
 *
 * 内容全部来自后端 `why`（`{label, actual, expected, passed}`），前端只排版：
 * - 数值格式（两位小数、一位小数带 %、亿/万）与「期望」文字都在服务端定死，
 *   页面不再重算指标、不再拼单位，避免与列表里的数字分叉；
 * - `tone` 只用来上色（涨红跌绿），不从字符串里猜正负号；
 * - `passed` 为 `null` 表示这一项没有判定（参考值，或该方案不使用这条过滤），只显示数值、
 *   不打勾，免得给读者一个「满足」的错觉；
 * - 明细为空（后端没返回或数据不足）时给一行「暂无明细」，不留空白面板。
 */
defineProps({
  items: { type: Array, default: () => [] },
  // 同一行有多组明细时（/ma 的一条股票有 MA5 / MA20 / MA60）用标题区分
  heading: { type: String, default: '' },
})

const TONE_CLASS = { up: 'text-up', down: 'text-down' }

function toneClass(tone) {
  return TONE_CLASS[tone] ?? 'text-foreground'
}
</script>

<template>
  <div class="min-w-0 break-words">
    <p v-if="heading" class="mb-1 text-[11px] font-medium text-foreground/70">{{ heading }}</p>
    <p v-if="!items || items.length === 0" class="text-xs text-muted-foreground">暂无明细</p>
    <!-- 窄屏单列、宽屏多列：每项自己换行，不给面板设最小宽度。
         列数按视口而不是容器，因为这块内容挂在宽表格里，1000px 下表格本来就要横向滚，
         多列会把右列推到可视区之外。 -->
    <dl v-else class="grid grid-cols-1 gap-x-6 gap-y-1.5 text-xs lg:grid-cols-2 2xl:grid-cols-3">
      <div
        v-for="(row, index) in items"
        :key="`${row.label}-${index}`"
        class="flex min-w-0 flex-wrap items-baseline gap-x-1.5 gap-y-0.5"
      >
        <dt class="text-muted-foreground">{{ row.label }}</dt>
        <dd class="font-mono" :class="toneClass(row.tone)">{{ row.actual }}</dd>
        <dd v-if="row.expected && row.expected !== '—'" class="text-muted-foreground">
          / {{ row.expected }}
        </dd>
        <dd
          v-if="row.passed === true || row.passed === false"
          :class="cn('font-medium', row.passed ? 'text-success' : 'text-warning')"
          :title="row.passed ? '满足' : '不满足'"
          :aria-label="row.passed ? '满足' : '不满足'"
        >
          {{ row.passed ? '✓' : '✗' }}
        </dd>
      </div>
    </dl>
  </div>
</template>
