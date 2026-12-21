<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Loader2 } from 'lucide-vue-next'
import { fetchReport } from '../api/client'
import { glossaryTerms, loadGlossaryTerms } from '../lib/glossary'
import { metricText } from '../lib/alertFormat'
import { formatPercent, quoteClass } from '../lib/format'
import { TOUCH_LABELS } from '../lib/ma'
import GlossaryText from './GlossaryText.vue'
import AppShell from './AppShell.vue'
import Badge from './ui/Badge.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'
import CardContent from './ui/CardContent.vue'
import CardHeader from './ui/CardHeader.vue'
import CardTitle from './ui/CardTitle.vue'

const route = useRoute()
const router = useRouter()

const data = ref(null)
const loading = ref(false)
const error = ref('')

const report = computed(() => data.value?.report || null)
const summary = computed(() => report.value?.watchlistSummary || null)
const maPositions = computed(() => report.value?.maPositions?.items || [])
// 快照不可用时不能显示「今日无到线」：那是「算过了，一条都没有」，与「算不出来」是两件事
const maUnavailable = computed(() => Boolean(report.value?.maPositions?.unavailable))
// 交易计划区块（10 号票）：与推送正文同源，旧日报没有这两个字段时按空列表处理
const planAlerts = computed(() => report.value?.planAlerts || [])
const holdingPlans = computed(() => report.value?.holdingPlans || [])

// 行业异动：与推送同源（`content.industryMoves`），页面只多给成交额占比与有效样本
const movesBlock = computed(() => report.value?.industryMoves || null)
const moves = computed(() => movesBlock.value?.items || [])
const movesTitle = computed(() => {
  if (!movesBlock.value) return '行业异动'
  if (movesBlock.value.unavailable) return '行业异动（数据不可用）'
  return `行业异动（${moves.value.length} 个）`
})

// 四种「没有行业信息」的文案互不相同：用户据此判断该去补分类、补行情，还是今天真的没有
const MOVES_REASONS = {
  'no-classification': '未导入行业分类，本次日报不含行业信息。在控制台「数据状态」里上传分类工作簿即可。',
  'no-quotes': '当日行情未入库，本次日报不含行业信息。',
  'no-sample': '按当日口径没有可比的行业样本（各行业有效样本均不足 5 只）。',
  error: '行业数据读取失败，本次日报不含行业信息。',
}
const movesReason = computed(() => {
  const block = movesBlock.value
  if (!block) return '这份日报生成于行业维度上线之前，不含行业信息。'
  if (!block.unavailable) return '今日没有可比的行业涨幅。'
  return MOVES_REASONS[block.reason] || '本次日报不含行业信息。'
})

/** 一只票一行：`MA5、MA20 下探回升，收盘 +0.80%（连续 3 天在上方）`。 */
function maTouchText(item) {
  const touches = [...(item.touches || [])]
    .filter((touch) => TOUCH_LABELS[touch.touchType])
    .sort((left, right) => (left.window || 0) - (right.window || 0))
  if (!touches.length) return '—'

  const groups = []
  for (const touch of touches) {
    const label = TOUCH_LABELS[touch.touchType]
    const name = `MA${touch.window}`
    const last = groups[groups.length - 1]
    if (last && last.label === label) last.names.push(name)
    else groups.push({ label, names: [name] })
  }
  const body = groups.map((group) => `${group.names.join('、')} ${group.label}`).join('、')

  const first = touches[0]
  if (first.deviationPct === null || first.deviationPct === undefined) return body
  const deviation = Number(first.deviationPct)
  let detail = `，收盘 ${deviation >= 0 ? '+' : ''}${deviation.toFixed(2)}%`
  if (first.streakDays) {
    detail += `（连续 ${first.streakDays} 天在${first.closeSide === 'above' ? '上方' : '下方'}）`
  }
  return `${body}${detail}`
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    data.value = await fetchReport(String(route.params.date))
  } catch (err) {
    error.value = err.message
    data.value = null
  } finally {
    loading.value = false
  }
}

function summaryText(value) {
  if (!value || !value.total) return '暂无自选'
  const parts = [`涨 ${value.up}`, `跌 ${value.down}`, `平 ${value.flat}`]
  if (value.suspended) parts.push(`无数据 ${value.suspended}`)
  return parts.join(' · ')
}

function planActionLabel(item) {
  return item.action === 'exit' ? '离场提醒' : '入场提醒'
}

function planSummary(item) {
  if (item.summary) return item.summary
  return (item.conditions || [])
    .map((condition) => condition.label || '')
    .filter(Boolean)
    .join('；')
}

function planLevelsText(item) {
  const levels = item.levels || []
  if (levels.length) {
    return levels
      .map((level) => {
        const label = level.label || level.name || (Number.isInteger(level.index) ? `第 ${level.index + 1} 档` : '档位')
        const parts = [label]
        if (level.price !== null && level.price !== undefined) parts.push(Number(level.price).toFixed(2))
        if (level.shares !== null && level.shares !== undefined) parts.push(`${level.shares} 股`)
        return parts.join(' ')
      })
      .join(' / ')
  }
  const parts = []
  const fields = [
    ['entryRef', '入场参考'],
    ['initialStop', '初始止损'],
    ['trailingLine', '移动止盈线'],
    ['targetPrice', '+1R 目标'],
  ]
  for (const [key, label] of fields) {
    const value = item[key]
    if (value !== null && value !== undefined) parts.push(`${label} ${Number(value).toFixed(2)}`)
  }
  return parts.join(' / ')
}

function planHoldingAsOf(item) {
  if (!item.holdingsAsOf) return ''
  return `持仓数据截至 ${item.holdingsAsOf}${item.holdingsStale ? '（陈旧）' : ''}`
}

function holdingCostText(item) {
  if (!item.holdingsSynced || item.cost === null || item.cost === undefined) return '—'
  return `${Number(item.cost).toFixed(4)} 元`
}

function signedPct(value) {
  return `${Number(value) >= 0 ? '+' : ''}${Number(value).toFixed(2)}%`
}

onMounted(() => {
  load()
  loadGlossaryTerms()
})
</script>

<template>
  <AppShell>
    <div class="mb-5">
      <Button variant="ghost" size="sm" class="-ml-2 mb-2 text-muted-foreground" @click="router.push('/reports')">
        <ArrowLeft class="h-3.5 w-3.5" /> 返回日报列表
      </Button>

      <div v-if="report" class="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 class="text-xl font-semibold tracking-tight">{{ report.tradeDate }} 收盘日报</h1>
          <p class="mt-1 text-sm text-muted-foreground">
            数据日期 {{ report.dataDate }} · 自选 {{ summaryText(summary) }}
          </p>
        </div>
        <Badge v-if="data" :variant="data.pushedAt ? 'success' : 'secondary'">
          {{ data.pushedAt ? `已投递（${data.pushChannel || '未知通道'}）` : '未投递' }}
        </Badge>
      </div>
    </div>

    <p v-if="error" class="mb-4 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive">
      {{ error }}
    </p>

    <p v-if="loading" class="flex items-center gap-2 text-sm text-muted-foreground">
      <Loader2 class="h-4 w-4 animate-spin" /> 加载中
    </p>

    <div v-if="report" class="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle>计划提醒（{{ planAlerts.length }}）</CardTitle>
        </CardHeader>
        <CardContent>
          <ul v-if="planAlerts.length" class="divide-y">
            <li
              v-for="item in planAlerts"
              :key="item.id ?? `${item.planId}-${item.action}`"
              class="py-2.5 text-sm first:pt-0 last:pb-0"
            >
              <div class="flex flex-wrap items-center gap-2">
                <Badge :variant="item.action === 'exit' ? 'warning' : 'default'">
                  {{ planActionLabel(item) }}
                </Badge>
                <span class="w-24 font-mono text-xs text-muted-foreground">{{ item.code }}</span>
                <span class="font-medium">{{ item.name || '—' }}</span>
                <span class="text-muted-foreground">{{ item.templateLabel || item.template || '—' }}</span>
                <Badge :variant="item.pushed ? 'success' : 'secondary'">
                  {{ item.pushed ? '已推送' : '未推送' }}
                </Badge>
              </div>
              <p v-if="planSummary(item)" class="mt-1 text-muted-foreground">{{ planSummary(item) }}</p>
              <p class="mt-0.5 flex flex-wrap gap-x-3 text-xs text-muted-foreground">
                <span v-if="planLevelsText(item)">
                  关键价位 {{ planLevelsText(item) }}{{ item.priceBasis ? `（${item.priceBasis}）` : '' }}
                </span>
                <span v-if="planHoldingAsOf(item)">{{ planHoldingAsOf(item) }}</span>
              </p>
            </li>
          </ul>
          <p v-else class="text-sm text-muted-foreground">今日无计划提醒。</p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>触发清单（{{ report.triggers.length }}）</CardTitle>
        </CardHeader>
        <CardContent>
          <ul v-if="report.triggers.length" class="divide-y">
            <li v-for="item in report.triggers" :key="`${item.code}-${item.ruleId}`" class="flex flex-wrap items-center gap-3 py-2.5 text-sm first:pt-0 last:pb-0">
              <span class="w-24 font-mono text-xs text-muted-foreground">{{ item.code }}</span>
              <span class="min-w-[90px] flex-1 truncate">{{ item.name || '—' }}</span>
              <span class="min-w-[120px] text-muted-foreground">{{ item.ruleName }}</span>
              <span class="font-mono">{{ metricText(item) }}</span>
            </li>
          </ul>
          <p v-else class="text-sm text-muted-foreground">今日无触发。</p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>接近阈值（{{ report.nearMisses.length }}）</CardTitle>
        </CardHeader>
        <CardContent>
          <ul v-if="report.nearMisses.length" class="divide-y">
            <li v-for="item in report.nearMisses" :key="`${item.code}-${item.ruleId}`" class="flex flex-wrap items-center gap-3 py-2.5 text-sm first:pt-0 last:pb-0">
              <span class="w-24 font-mono text-xs text-muted-foreground">{{ item.code }}</span>
              <span class="min-w-[90px] flex-1 truncate">{{ item.name || '—' }}</span>
              <span class="min-w-[120px] text-muted-foreground">{{ item.ruleName }}</span>
              <span class="font-mono">{{ metricText(item) }}</span>
            </li>
          </ul>
          <p v-else class="text-sm text-muted-foreground">没有接近阈值的标的。</p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>均线到线（{{ maUnavailable ? '数据不可用' : maPositions.length + ' 条' }}）</CardTitle>
        </CardHeader>
        <CardContent>
          <ul v-if="maPositions.length" class="divide-y">
            <li v-for="item in maPositions" :key="item.code" class="flex flex-wrap items-center gap-3 py-2.5 text-sm first:pt-0 last:pb-0">
              <span class="w-24 font-mono text-xs text-muted-foreground">{{ item.code }}</span>
              <span class="min-w-[90px] flex-1 truncate">{{ item.name || '—' }}</span>
              <span class="font-mono">{{ maTouchText(item) }}</span>
            </li>
          </ul>
          <p v-else-if="maUnavailable" class="text-sm text-muted-foreground">
            均线数据不可用（当日行情未就绪），本次日报未能计算到线。
          </p>
          <p v-else class="text-sm text-muted-foreground">今日无到线。</p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <CardTitle>持有中计划（{{ holdingPlans.length }}）</CardTitle>
            <span v-if="holdingPlans.length" class="text-xs text-muted-foreground">
              成本来自持仓快照；最新收盘与止损 / 止盈线为后复权口径
            </span>
          </div>
        </CardHeader>
        <CardContent>
          <ul v-if="holdingPlans.length" class="divide-y">
            <li
              v-for="item in holdingPlans"
              :key="item.planId"
              class="py-2.5 text-sm first:pt-0 last:pb-0"
            >
              <div class="flex flex-wrap items-center gap-2">
                <span class="w-24 font-mono text-xs text-muted-foreground">{{ item.code }}</span>
                <span class="min-w-[90px] flex-1 truncate font-medium">{{ item.name || '—' }}</span>
                <span class="text-muted-foreground">{{ item.templateLabel || item.template || '—' }}</span>
                <Badge :variant="item.exitTriggered ? 'warning' : 'secondary'">
                  {{ item.exitTriggered ? '已触发离场（待确认）' : '离场条件未触发' }}
                </Badge>
                <Badge v-if="!item.holdingsSynced" variant="warning">尚未同步持仓</Badge>
                <Badge v-else-if="item.holdingsStale" variant="warning">
                  持仓数据截至 {{ item.holdingsAsOf }}
                </Badge>
                <Badge v-else-if="!item.inSnapshot" variant="warning">快照中未找到该持仓</Badge>
              </div>
              <p class="mt-1 flex flex-wrap gap-x-3 font-mono text-xs text-muted-foreground">
                <span>入场 {{ item.entryDate || '—' }}</span>
                <span>成本 {{ holdingCostText(item) }}</span>
                <span>
                  最新收盘 {{ item.latestClose == null ? '—' : Number(item.latestClose).toFixed(2) }}
                </span>
                <span v-if="item.stopDistancePct != null">距止损 {{ signedPct(item.stopDistancePct) }}</span>
                <span v-if="item.targetDistancePct != null">距止盈 {{ signedPct(item.targetDistancePct) }}</span>
              </p>
            </li>
          </ul>
          <p v-else class="text-sm text-muted-foreground">当前没有持有中的计划。</p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{{ movesTitle }}</CardTitle>
        </CardHeader>
        <CardContent>
          <div
            v-if="moves.length"
            class="mb-1 hidden grid-cols-[1fr_90px_80px_100px_70px] gap-3 text-xs text-muted-foreground sm:grid"
          >
            <span>行业</span>
            <span class="text-right">当日涨幅</span>
            <span class="text-right">上涨家数</span>
            <span class="text-right">成交额占比</span>
            <span class="text-right">有效样本</span>
          </div>
          <ul v-if="moves.length" class="divide-y">
            <li
              v-for="item in moves"
              :key="item.code"
              class="grid grid-cols-[1fr_90px_80px_100px_70px] items-center gap-3 py-2 text-sm first:pt-0 last:pb-0"
            >
              <span class="truncate">{{ item.name }}</span>
              <span class="text-right font-mono" :class="quoteClass(item.pct)">{{ formatPercent(item.pct) }}</span>
              <span class="text-right font-mono text-xs">{{ item.upCount }}</span>
              <span class="text-right font-mono text-xs text-muted-foreground">
                {{ item.amountShare == null ? '—' : `${item.amountShare.toFixed(2)}%` }}
              </span>
              <span class="text-right font-mono text-xs text-muted-foreground">{{ item.sampleCount }}</span>
            </li>
          </ul>
          <p v-else class="text-sm text-muted-foreground"><GlossaryText :text="movesReason" :terms="glossaryTerms" /></p>
        </CardContent>
      </Card>

      <p class="text-xs text-muted-foreground">{{ data?.disclaimer || '本内容仅为数据分析，不构成投资建议' }}</p>
    </div>
  </AppShell>
</template>
