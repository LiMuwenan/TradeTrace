<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowLeft, Check, Info, Loader2, LogOut, Plus, X } from 'lucide-vue-next'
import {
  addToWatchlist,
  cancelPlan,
  confirmPlanEntry,
  confirmPlanExit,
  fetchPlan,
  fetchWatchlist,
  fixGridLevel,
} from '../api/client'
import {
  ENTRY_EDGE_LABELS,
  STATUS_LABELS,
  STATUS_VARIANTS,
  calibrationText,
  calibrationVariant,
  entrySourceText,
  eventLabel,
  eventSummary,
  findTemplate,
  formatGridPrice,
  formatParamValue,
  gridBreakoutVariantLabel,
  gridLevelStatusLabel,
  gridLevelStatusVariant,
  loadPlanTemplates,
  localDateString,
  reasonText,
} from '../lib/plans'
import AppShell from './AppShell.vue'
import PlanHints from './PlanHints.vue'
import Badge from './ui/Badge.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'
import CardContent from './ui/CardContent.vue'
import CardHeader from './ui/CardHeader.vue'
import CardTitle from './ui/CardTitle.vue'

const props = defineProps({
  id: { type: String, required: true },
})

const router = useRouter()

const plan = ref(null)
const loading = ref(false)
const error = ref('')
const notice = ref('')
const actionError = ref('')
const busyAction = ref('')

const watchlist = ref(new Set())
const addWatchlistBusy = ref(false)
const addWatchlistNotice = ref('')
const addWatchlistError = ref('')

const entryDialogOpen = ref(false)
const entryDate = ref('')
const entryError = ref('')
const confirmExitOpen = ref(false)
const confirmCancelOpen = ref(false)

const template = computed(() => findTemplate(plan.value?.template))
const inWatchlist = computed(() => Boolean(plan.value && watchlist.value.has(plan.value.code)))
const holdings = computed(() => plan.value?.holdings || null)
const holdingsStatus = computed(() => {
  const view = holdings.value
  if (!view) return { label: '未知', variant: 'outline' }
  if (!view.synced) return { label: '尚未同步', variant: 'warning' }
  if (view.stale) return { label: '陈旧', variant: 'warning' }
  return { label: '正常', variant: 'success' }
})

const comparisonRows = computed(() => {
  const item = plan.value
  const view = holdings.value
  if (!item) return []
  const synced = Boolean(view?.synced)
  return [
    { label: '计划入场日', value: item.entryDate || '—' },
    { label: '计划状态', value: item.statusLabel || STATUS_LABELS[item.status] || item.status },
    {
      label: '真实股数',
      value: !synced ? '尚未同步' : view.inSnapshot ? `${view.shares} 股` : '快照中未找到',
    },
    {
      label: '真实均价 avgCost',
      value:
        synced && view.avgCost !== null && view.avgCost !== undefined
          ? `${Number(view.avgCost).toFixed(4)} 元`
          : '—',
    },
    {
      label: '周期净投入 cycleCost',
      value:
        synced && view.cycleCost !== null && view.cycleCost !== undefined
          ? `${Number(view.cycleCost).toFixed(2)} 元`
          : '—',
    },
    { label: '真实周期起始日', value: synced ? view.cycleStartDate || '—' : '—' },
    { label: '持仓数据截至', value: synced ? view.asOf || '—' : '—' },
    { label: '快照状态', value: holdingsStatus.value.label },
  ]
})

const stateRows = computed(() => {
  const item = plan.value
  if (!item) return []
  const rows = [
    { label: '状态原因', value: reasonText(item.statusReason) },
    { label: '建档交易日', value: item.createdDate || '—' },
    { label: '入场日', value: item.entryDate || '—' },
    { label: '入场来源', value: item.entrySource ? entrySourceText(item.entrySource) : '—' },
  ]
  if (item.status === 'pending') {
    rows.push({
      label: '入场提醒状态',
      value: ENTRY_EDGE_LABELS[item.entryEdgeState] || '等待入场信号',
    })
  }
  if (item.planCapital !== null && item.planCapital !== undefined) {
    rows.push({ label: '计划资金', value: `${item.planCapital} 元` })
  }
  rows.push(
    { label: '创建时间', value: formatTime(item.createdAt) },
    { label: '更新时间', value: formatTime(item.updatedAt) },
    { label: '结束时间', value: item.endedAt ? formatTime(item.endedAt) : '—' }
  )
  return rows
})

const paramRows = computed(() => {
  const item = plan.value
  if (!item) return []
  const params = item.params || {}
  const specs = template.value?.params || []
  const known = new Set(specs.map((spec) => spec.name))
  const rows = specs
    .filter((spec) => Object.prototype.hasOwnProperty.call(params, spec.name))
    .map((spec) => ({
      name: spec.name,
      label: spec.label,
      value: formatParamValue(spec, params[spec.name]),
      help: spec.help,
    }))
  for (const [name, value] of Object.entries(params)) {
    if (known.has(name)) continue
    rows.push({ name, label: name, value: formatParamValue(null, value), help: '' })
  }
  return rows
})

const events = computed(() => [...(plan.value?.events || [])].reverse())

const grid = computed(() => plan.value?.grid || null)
const gridLevels = computed(() => grid.value?.levels || [])
const gridHeldShares = computed(() =>
  gridLevels.value.reduce((sum, level) => sum + Number(level.heldShares || 0), 0)
)
const gridBoughtLevels = computed(
  () => gridLevels.value.filter((level) => level.status === 'bought_wait_sell').length
)
const gridCanFix = computed(
  () => Boolean(plan.value) && (plan.value.status === 'holding' || plan.value.status === 'pending')
)
const gridBreakoutState = computed(() => grid.value?.breakoutState || null)
const gridRows = computed(() => {
  const item = grid.value
  if (!item) return []
  const params = plan.value?.params || {}
  const breakout = gridBreakoutState.value
  let breakoutText = '正常'
  if (breakout?.active) {
    const parts = [`${breakout.date || '—'} 跌破下沿`]
    if (breakout.cleared) parts.push('已清仓')
    else parts.push('停止加仓')
    breakoutText = parts.join(' · ')
  }
  return [
    { label: '上沿（触顶线）', value: formatGridPrice(item.upper) },
    { label: '下沿', value: formatGridPrice(item.lower) },
    { label: '格距', value: formatGridPrice(item.step) },
    { label: '格数', value: item.levelCount ?? '—' },
    { label: 'ATR(14)', value: formatGridPrice(item.atr) },
    { label: '建计划现价', value: formatGridPrice(item.currentPrice) },
    {
      label: '首个买入档',
      value: item.firstBuyLevel
        ? `第 ${item.firstBuyLevel} 档（${formatGridPrice(item.firstBuyPrice)}）`
        : '—',
    },
    {
      label: '计划资金',
      value:
        item.totalBudget !== null && item.totalBudget !== undefined
          ? `${item.totalBudget} 元`
          : '—',
    },
    {
      label: '每格预算',
      value:
        item.perLevelBudget !== null && item.perLevelBudget !== undefined
          ? `${item.perLevelBudget} 元`
          : '—',
    },
    {
      label: '单格占比',
      value:
        item.perLevelPct !== null && item.perLevelPct !== undefined
          ? `${item.perLevelPct}%`
          : '—',
    },
    {
      label: '已买档位 / 已买份数',
      value: `${gridBoughtLevels.value} 档 / ${gridHeldShares.value} 股`,
    },
    {
      label: '破网变体',
      value: gridBreakoutVariantLabel(params.breakoutVariant),
    },
    { label: '破网状态', value: breakoutText },
    { label: '数据截至', value: item.asOfDate || '—' },
  ]
})

function formatTime(value) {
  if (!value) return '—'
  return String(value).replace('T', ' ').slice(0, 19)
}

function templateTypeLabel(type) {
  if (type === 'swing') return '波段'
  if (type === 'grid') return '网格'
  return type || ''
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await fetchPlan(props.id)
    plan.value = data
  } catch (err) {
    plan.value = null
    error.value = err.message
  } finally {
    loading.value = false
  }
}

async function loadWatchlist() {
  try {
    const data = await fetchWatchlist()
    watchlist.value = new Set((data.items || []).map((item) => item.code))
  } catch {
    // 自选状态读不到不阻断详情；点击「加入自选」时仍会走接口并展示可读错误
  }
}

async function addWatchlist() {
  if (!plan.value || addWatchlistBusy.value || inWatchlist.value) return
  addWatchlistBusy.value = true
  addWatchlistError.value = ''
  addWatchlistNotice.value = ''
  try {
    await addToWatchlist(plan.value.code)
    watchlist.value = new Set([...watchlist.value, plan.value.code])
    addWatchlistNotice.value = '已加入自选；可被「全部自选」规则跟踪'
  } catch (err) {
    addWatchlistError.value = err.message
  } finally {
    addWatchlistBusy.value = false
  }
}

function openEntryDialog() {
  entryError.value = ''
  actionError.value = ''
  entryDate.value = localDateString()
  entryDialogOpen.value = true
}

function closeEntryDialog() {
  if (busyAction.value) return
  entryDialogOpen.value = false
}

async function submitEntry() {
  if (!plan.value || busyAction.value) return
  if (!entryDate.value) {
    entryError.value = '请选择入场日'
    return
  }
  busyAction.value = 'entry'
  entryError.value = ''
  actionError.value = ''
  notice.value = ''
  try {
    const updated = await confirmPlanEntry(plan.value.id, entryDate.value)
    plan.value = updated
    entryDialogOpen.value = false
    confirmCancelOpen.value = false
    confirmExitOpen.value = false
    notice.value = '已确认入场，计划转为持有中'
  } catch (err) {
    entryError.value = err.message
  } finally {
    busyAction.value = ''
  }
}

async function submitExit() {
  if (!plan.value || busyAction.value) return
  busyAction.value = 'exit'
  actionError.value = ''
  notice.value = ''
  try {
    const updated = await confirmPlanExit(plan.value.id)
    plan.value = updated
    confirmExitOpen.value = false
    notice.value = '已确认离场，计划转为已离场'
  } catch (err) {
    actionError.value = err.message
  } finally {
    busyAction.value = ''
  }
}

async function submitCancel() {
  if (!plan.value || busyAction.value) return
  busyAction.value = 'cancel'
  actionError.value = ''
  notice.value = ''
  try {
    const updated = await cancelPlan(plan.value.id)
    plan.value = updated
    confirmCancelOpen.value = false
    notice.value = '已取消计划，计划转为已失效'
  } catch (err) {
    actionError.value = err.message
  } finally {
    busyAction.value = ''
  }
}

async function fixLevel(level, filled) {
  if (!plan.value || busyAction.value) return
  const key = `grid-${level.level}-${filled ? 'fill' : 'unfill'}`
  busyAction.value = key
  actionError.value = ''
  notice.value = ''
  try {
    const updated = await fixGridLevel(plan.value.id, level.level, filled)
    plan.value = updated
    notice.value = filled
      ? `已补记第 ${level.level} 档成交`
      : `已将第 ${level.level} 档改回未成交`
  } catch (err) {
    actionError.value = err.message
  } finally {
    busyAction.value = ''
  }
}

watch(
  () => props.id,
  () => {
    notice.value = ''
    actionError.value = ''
    addWatchlistNotice.value = ''
    addWatchlistError.value = ''
    confirmExitOpen.value = false
    confirmCancelOpen.value = false
    entryDialogOpen.value = false
    load()
    loadWatchlist()
  }
)

onMounted(() => {
  loadPlanTemplates()
  load()
  loadWatchlist()
})
</script>

<template>
  <AppShell>
    <Button variant="ghost" size="sm" class="-ml-2 mb-4" @click="router.push('/plans')">
      <ArrowLeft class="h-3.5 w-3.5" /> 返回交易计划
    </Button>

    <p
      v-if="error"
      class="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
    >
      <span>{{ error }}</span>
      <button type="button" class="text-xs underline underline-offset-2" @click="load">重试</button>
    </p>
    <div v-else-if="loading && !plan" class="p-10 text-center text-sm text-muted-foreground">加载中…</div>

    <template v-else-if="plan">
      <div class="mb-5 flex flex-wrap items-start justify-between gap-3">
        <div>
          <div class="flex flex-wrap items-center gap-2">
            <h1 class="text-xl font-semibold tracking-tight">{{ plan.name || plan.code }}</h1>
            <span class="font-mono text-xs text-muted-foreground">{{ plan.code }}</span>
            <Badge variant="outline">{{ plan.templateLabel || plan.template }}</Badge>
            <Badge v-if="template?.typeLabel || plan.templateType" variant="secondary">
              {{ template?.typeLabel || templateTypeLabel(plan.templateType) }}
            </Badge>
            <Badge :variant="STATUS_VARIANTS[plan.status] || 'secondary'">
              {{ plan.statusLabel || STATUS_LABELS[plan.status] || plan.status }}
            </Badge>
            <Badge
              v-if="template?.calibration"
              :variant="calibrationVariant(template.calibration)"
            >
              {{ calibrationText(template.calibration, { template: true }) }}
            </Badge>
          </div>
          <p class="mt-1.5 text-xs text-muted-foreground">
            计划 #{{ plan.id }} · 建档 {{ plan.createdDate }} · 更新 {{ formatTime(plan.updatedAt) }}
          </p>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <Button
            v-if="plan.status === 'pending'"
            size="sm"
            :disabled="busyAction !== ''"
            @click="openEntryDialog"
          >
            <Check class="h-3.5 w-3.5" /> 已入场
          </Button>
          <Button
            v-if="plan.status === 'pending'"
            variant="outline"
            size="sm"
            :disabled="busyAction !== ''"
            @click="confirmCancelOpen = true; confirmExitOpen = false; actionError = ''"
          >
            <X class="h-3.5 w-3.5" /> 取消
          </Button>
          <Button
            v-if="plan.status === 'holding'"
            size="sm"
            :disabled="busyAction !== ''"
            @click="confirmExitOpen = true; confirmCancelOpen = false; actionError = ''"
          >
            <LogOut class="h-3.5 w-3.5" /> 已离场
          </Button>
          <Button
            variant="outline"
            size="sm"
            :disabled="inWatchlist || addWatchlistBusy"
            @click="addWatchlist"
          >
            <Loader2 v-if="addWatchlistBusy" class="h-3.5 w-3.5 animate-spin" />
            <Plus v-else-if="!inWatchlist" class="h-3.5 w-3.5" />
            {{ addWatchlistBusy ? '加入中…' : inWatchlist ? '已在自选' : '加入自选' }}
          </Button>
        </div>
      </div>

      <p v-if="notice" class="mb-3 rounded-lg border border-success bg-success-soft px-3 py-2 text-sm text-success">
        {{ notice }}
      </p>
      <p
        v-if="actionError"
        class="mb-3 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
      >
        {{ actionError }}
      </p>
      <p
        v-if="addWatchlistNotice"
        class="mb-3 rounded-lg border border-success bg-success-soft px-3 py-2 text-sm text-success"
      >
        {{ addWatchlistNotice }}
      </p>
      <p
        v-if="addWatchlistError"
        class="mb-3 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
      >
        {{ addWatchlistError }}
      </p>

      <div
        v-if="confirmCancelOpen || confirmExitOpen"
        class="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-warning/40 bg-warning-soft px-4 py-3 text-sm text-warning"
      >
        <span class="flex items-start gap-2">
          <Info class="mt-0.5 h-4 w-4 shrink-0" />
          <span v-if="confirmCancelOpen">确认取消该待入场计划？取消后转为已失效，状态不可回退，重来需新建计划。</span>
          <span v-else>确认该计划已离场？确认后转为已离场，状态不可回退。</span>
        </span>
        <span class="flex items-center gap-2">
          <Button
            size="sm"
            :disabled="busyAction !== ''"
            @click="confirmCancelOpen ? submitCancel() : submitExit()"
          >
            <Loader2 v-if="busyAction !== ''" class="h-3.5 w-3.5 animate-spin" />
            {{ confirmCancelOpen ? '确认取消' : '确认离场' }}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            :disabled="busyAction !== ''"
            @click="confirmCancelOpen = false; confirmExitOpen = false"
          >
            返回
          </Button>
        </span>
      </div>

      <Card class="mb-4">
        <CardHeader class="pb-3">
          <CardTitle class="text-base">提示</CardTitle>
        </CardHeader>
        <CardContent>
          <PlanHints :plan="plan" />
        </CardContent>
      </Card>

      <div class="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader class="pb-3">
            <CardTitle class="text-base">状态与入场</CardTitle>
          </CardHeader>
          <CardContent>
            <dl class="grid grid-cols-2 gap-x-4 gap-y-3">
              <div v-for="row in stateRows" :key="row.label">
                <dt class="text-xs text-muted-foreground">{{ row.label }}</dt>
                <dd class="mt-0.5 break-all text-sm">{{ row.value }}</dd>
              </div>
            </dl>
            <p class="mt-4 text-xs text-muted-foreground">
              状态单调不回退；手动确认入场可在待入场状态随时操作，不依赖持仓快照。
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader class="pb-3">
            <div class="flex flex-wrap items-center gap-2">
              <CardTitle class="text-base">模板与参数</CardTitle>
              <Badge v-if="template?.calibration" :variant="calibrationVariant(template.calibration)">
                {{ calibrationText(template.calibration, { template: true }) }}
              </Badge>
            </div>
          </CardHeader>
          <CardContent>
            <p v-if="template?.description" class="mb-3 text-sm leading-relaxed text-muted-foreground">
              {{ template.description }}
            </p>
            <dl v-if="paramRows.length" class="grid grid-cols-2 gap-x-4 gap-y-3">
              <div v-for="row in paramRows" :key="row.name">
                <dt class="text-xs text-muted-foreground">{{ row.label }}</dt>
                <dd class="mt-0.5 text-sm">
                  <span class="font-mono">{{ row.value }}</span>
                </dd>
              </div>
            </dl>
            <p v-else class="text-sm text-muted-foreground">该计划未记录模板参数。</p>
            <p class="mt-4 text-xs text-muted-foreground">
              默认值来自后端模板常量；单次建计划时修改的参数只对本计划生效，不回写默认值。
            </p>
          </CardContent>
        </Card>
      </div>

      <Card v-if="grid" class="mt-4">
        <CardHeader class="pb-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <CardTitle class="text-base">网格档位与格位台账</CardTitle>
              <Badge variant="outline">{{ grid.priceBasis || '后复权' }}</Badge>
            </div>
            <span class="text-xs text-muted-foreground">
              空仓起步、无初始底仓 · 截至 {{ grid.asOfDate || '—' }}
            </span>
          </div>
        </CardHeader>
        <CardContent>
          <dl class="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3 lg:grid-cols-4">
            <div v-for="row in gridRows" :key="row.label">
              <dt class="text-xs text-muted-foreground">{{ row.label }}</dt>
              <dd class="mt-0.5 break-all text-sm font-mono">{{ row.value }}</dd>
            </div>
          </dl>
          <div class="mt-4 overflow-x-auto rounded-lg border">
            <table class="w-full text-left text-sm">
              <thead class="bg-secondary/50 text-xs text-muted-foreground">
                <tr>
                  <th class="px-3 py-2 font-medium">档位</th>
                  <th class="px-3 py-2 font-medium">价位（{{ grid.priceBasis || '后复权' }}）</th>
                  <th class="px-3 py-2 font-medium">每档股数</th>
                  <th class="px-3 py-2 font-medium">格位状态</th>
                  <th class="px-3 py-2 font-medium">已买份数</th>
                  <th class="px-3 py-2 font-medium">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="level in gridLevels"
                  :key="level.level"
                  class="border-t"
                  :class="level.level === grid.firstBuyLevel ? 'bg-accent/40' : ''"
                >
                  <td class="px-3 py-2">
                    第 {{ level.level }} 档
                    <Badge
                      v-if="level.level === grid.firstBuyLevel"
                      variant="outline"
                      class="ml-1.5"
                    >
                      首个买入档
                    </Badge>
                  </td>
                  <td class="px-3 py-2 font-mono">{{ formatGridPrice(level.price) }}</td>
                  <td class="px-3 py-2">{{ level.shares }} 股</td>
                  <td class="px-3 py-2">
                    <Badge :variant="gridLevelStatusVariant(level.status)">
                      {{ gridLevelStatusLabel(level.status) }}
                    </Badge>
                  </td>
                  <td class="px-3 py-2">{{ level.heldShares ?? 0 }} 股</td>
                  <td class="px-3 py-2">
                    <Button
                      v-if="gridCanFix && level.status === 'pending_buy'"
                      variant="outline"
                      size="sm"
                      :disabled="busyAction !== ''"
                      @click="fixLevel(level, true)"
                    >
                      <Loader2
                        v-if="busyAction === `grid-${level.level}-fill`"
                        class="h-3.5 w-3.5 animate-spin"
                      />
                      补记成交
                    </Button>
                    <Button
                      v-else-if="gridCanFix && level.status === 'bought_wait_sell'"
                      variant="outline"
                      size="sm"
                      :disabled="busyAction !== ''"
                      @click="fixLevel(level, false)"
                    >
                      <Loader2
                        v-if="busyAction === `grid-${level.level}-unfill`"
                        class="h-3.5 w-3.5 animate-spin"
                      />
                      改回未成交
                    </Button>
                    <span v-else class="text-xs text-muted-foreground">—</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="mt-3 text-xs leading-relaxed text-muted-foreground">
            上沿同时是触顶线；收盘价 &gt; 上沿 / &lt; 下沿 判定突破，盘中刺破不算。格距 = k × ATR(14)，自下沿起等距向上排档，末档不超过上沿；计划资金按格数等分每格预算，每档股数按 100 股向下取整。quant 不读取、不推算账户现金。
          </p>
        </CardContent>
      </Card>

      <Card class="mt-4">
        <CardHeader class="pb-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <CardTitle class="text-base">持仓对照</CardTitle>
              <Badge :variant="holdingsStatus.variant">{{ holdingsStatus.label }}</Badge>
            </div>
            <span class="text-xs text-muted-foreground">来自 everything 持仓快照，按代码合并</span>
          </div>
        </CardHeader>
        <CardContent>
          <p
            v-if="holdings && !holdings.synced"
            class="mb-3 rounded-lg border border-dashed px-3 py-2 text-sm text-muted-foreground"
          >
            尚未同步持仓：不按 0 持仓或假持仓推断，依赖持仓的离场条件与提醒暂不启用。
          </p>
          <p
            v-else-if="holdings?.stale"
            class="mb-3 rounded-lg border border-warning/40 bg-warning-soft px-3 py-2 text-sm text-warning"
          >
            持仓数据截至 {{ holdings.asOf }}（超过 7 个自然日，自动匹配与提醒照常使用）。
          </p>
          <dl class="grid grid-cols-2 gap-x-4 gap-y-3 lg:grid-cols-4">
            <div v-for="row in comparisonRows" :key="row.label">
              <dt class="text-xs text-muted-foreground">{{ row.label }}</dt>
              <dd class="mt-0.5 break-all text-sm">
                <span class="font-mono">{{ row.value }}</span>
              </dd>
            </div>
          </dl>
          <div
            v-if="holdings?.synced && holdings.accounts?.length"
            class="mt-3 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground"
          >
            <span>分账户明细：</span>
            <span
              v-for="account in holdings.accounts"
              :key="account.accountId"
              class="rounded-md border px-2 py-0.5"
            >
              {{ account.accountName || account.accountId }} {{ account.shares }} 股 · 均价
              {{ Number(account.avgCost).toFixed(4) }}
            </span>
          </div>
          <p class="mt-4 text-xs text-muted-foreground">
            真实成本按约定口径合并：avgCost = |ΣcycleCost| ÷ Σshares，不重算建仓周期与成本；计划侧不另存成本。
          </p>
        </CardContent>
      </Card>

      <Card class="mt-4">
        <CardHeader class="pb-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <CardTitle class="text-base">事件历史</CardTitle>
            <span class="text-xs text-muted-foreground">共 {{ events.length }} 条 · 最新在前</span>
          </div>
        </CardHeader>
        <CardContent>
          <div v-if="!events.length" class="rounded-lg border border-dashed px-4 py-8 text-center">
            <p class="text-sm text-muted-foreground">尚无计划事件。</p>
            <p class="mt-1 text-xs text-muted-foreground">
              每日收盘后按模板求值，产生入场提醒、离场提醒、确认与自动收口等事件。
            </p>
          </div>
          <ol v-else class="space-y-3">
            <li v-for="event in events" :key="event.id" class="flex items-start gap-3">
              <span class="mt-0.5 w-20 shrink-0 font-mono text-xs text-muted-foreground">
                {{ event.tradeDate }}
              </span>
              <div class="min-w-0 flex-1 rounded-lg border px-3 py-2">
                <div class="flex flex-wrap items-center gap-2">
                  <Badge variant="outline">{{ eventLabel(event) }}</Badge>
                  <span v-if="eventSummary(event)" class="text-sm">{{ eventSummary(event) }}</span>
                </div>
                <div class="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px] text-muted-foreground">
                  <span>记录于 {{ formatTime(event.createdAt) }}</span>
                  <span v-if="event.pushedAt" class="text-success">
                    已推送（{{ event.pushChannel || '—' }} · {{ formatTime(event.pushedAt) }}）
                  </span>
                </div>
              </div>
            </li>
          </ol>
        </CardContent>
      </Card>

      <p class="mt-4 rounded-lg bg-secondary/50 px-3 py-2 text-xs text-muted-foreground">
        交易计划仅按收盘数据跟踪规则与计划状态，不构成投资建议；quant 只读行情，不提供下单、委托或自动成交入口。
      </p>
    </template>

    <Teleport to="body">
      <div
        v-if="entryDialogOpen"
        class="fixed inset-0 z-50 flex items-center justify-center bg-overlay/40 p-4"
        @click.self="closeEntryDialog"
      >
        <div
          role="dialog"
          aria-modal="true"
          aria-label="确认已入场"
          class="w-full max-w-md rounded-xl border bg-card text-card-foreground shadow-lg"
        >
          <div class="flex items-start justify-between gap-3 border-b px-5 py-4">
            <div>
              <h2 class="text-base font-semibold">确认已入场</h2>
              <p class="mt-1 text-xs text-muted-foreground">
                <span class="font-mono">{{ plan?.code }}</span>
                <span v-if="plan?.name" class="ml-1.5">{{ plan.name }}</span>
              </p>
            </div>
            <button
              type="button"
              class="rounded-md p-1 text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
              aria-label="关闭"
              :disabled="busyAction !== ''"
              @click="closeEntryDialog"
            >
              <X class="h-4 w-4" />
            </button>
          </div>
          <div class="space-y-3 px-5 py-4">
            <div>
              <label for="plan-entry-date" class="mb-1 block text-xs font-medium">入场日</label>
              <input
                id="plan-entry-date"
                v-model="entryDate"
                type="date"
                class="h-10 w-full rounded-lg border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1"
                :disabled="busyAction !== ''"
              />
            </div>
            <p class="text-xs text-muted-foreground">
              选择实际入场日期；确认后计划由待入场转为持有中，入场来源记为手动确认。
            </p>
            <p v-if="entryError" class="text-sm text-destructive">{{ entryError }}</p>
          </div>
          <div class="flex justify-end gap-2 border-t px-5 py-3">
            <Button variant="ghost" size="sm" :disabled="busyAction !== ''" @click="closeEntryDialog">取消</Button>
            <Button size="sm" :disabled="busyAction !== ''" @click="submitEntry">
              <Loader2 v-if="busyAction === 'entry'" class="h-3.5 w-3.5 animate-spin" />
              {{ busyAction === 'entry' ? '确认中…' : '确认入场' }}
            </Button>
          </div>
        </div>
      </div>
    </Teleport>
  </AppShell>
</template>
