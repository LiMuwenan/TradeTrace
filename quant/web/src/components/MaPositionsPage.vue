<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Loader2, ChevronDown, RefreshCw, Star } from 'lucide-vue-next'
import { fetchMaPositions, fetchWatchlist } from '../api/client'
import { formatPrice } from '../lib/format'
import { glossaryTerms, loadGlossaryTerms } from '../lib/glossary'
import { ALIGN_LABELS, ALIGN_TONE, TOUCH_MARKS } from '../lib/ma'
import { useRowExpansion } from '../lib/rowExpansion'
import { SCOPE_PAGE_MA } from '../lib/screeningScope'
import { loadScreeningPresets, presetExplainState } from '../lib/screeningPresets'
import { cn } from '../lib/utils'
import AppShell from './AppShell.vue'
import Badge from './ui/Badge.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'
import CardContent from './ui/CardContent.vue'
import PresetExplainPanel from './PresetExplainPanel.vue'
import ScopeNote from './ScopeNote.vue'
import WhyDetail from './WhyDetail.vue'

/**
 * 「均线位置」自选全景页（02 号票）：一张表看完自选里每只股票站在 MA5 / MA20 / MA60 的哪一侧。
 *
 * 数据只有一条来源：01 号票的 `GET /api/v1/ma-positions`（不带 `code` 即自选范围），
 * 与个股详情页卡片同一份响应，所以两边对同一只票同一天的数字必然一致。
 * 排序一律在前端本地做——服务端不固化顺序（spec「快照服务与接口」）。
 *
 * 说明面板（05 号票）不新增接口：`ma_touch` 方案的 `explain` 随 `GET /screenings` 下发，
 * 与 `/screen?preset=ma_touch` 看到的是同一份元数据，两处不会各写一遍文案。
 */
const WINDOWS = [5, 20, 60]
// 默认参考 MA20：最常用的一条，打开页面就有最有信息量的顺序
const DEFAULT_WINDOW = 20
// 触及标记与排列状态的词表在 `lib/ma.js`：与详情卡片、日报详情页共用一份，四态不会各写一套

const router = useRouter()
const snapshot = ref(null)
// 自选里的股票条目数：只用来区分「还没添加自选」与「有自选但今日无读数」；拿不到时为 null
const stockCount = ref(null)
const loading = ref(false)
const error = ref('')
const noMarketData = ref(false)
// null = 默认（MA20 偏离绝对值降序）；给了窗口号即按该条均线的偏离绝对值排
const sortWindow = ref(null)
const sortDir = ref('desc')
// 说明面板的展开态：纯展示，不进 URL，也不影响快照请求
const explainOpen = ref(false)
// 「为什么」的展开行：明细随快照一起下发，展开只是显隐，不额外请求
const { isOpen: isWhyOpen, toggle: toggleWhy } = useRowExpansion()

// 「均线到线」方案的说明与筛选页同一份元数据：判定条件与边界共用，前置过滤与截断不共用
const { preset: touchPreset, failed: explainFailed, loading: explainLoading } =
  presetExplainState('ma_touch')
const glossary = glossaryTerms

const items = computed(() => snapshot.value?.items ?? [])
const hasRows = computed(() => items.value.length > 0)
const showRank = computed(() => sortWindow.value === null)
const sortLabel = computed(() => {
  if (sortWindow.value === null) return '默认按 MA20 偏离绝对值降序'
  return `按 MA${sortWindow.value} 偏离绝对值${sortDir.value === 'asc' ? '升序' : '降序'}`
})
const subtitle = computed(() => {
  if (!snapshot.value) return '自选里的股票，看今日收盘相对 MA5 / MA20 / MA60 的位置'
  return `共 ${items.value.length} 只 · 数据日期 ${snapshot.value.tradeDate} · 后复权口径`
})
/** 三种空态各自可辨：无自选 / 当日行情未入库 / 有自选但当日无读数（多在停牌时）。 */
const emptyKind = computed(() => {
  if (!snapshot.value || hasRows.value) return ''
  return stockCount.value === 0 ? 'no-watchlist' : 'no-readings'
})
// 空态措辞依赖自选条目数：还没拿到自选时先别急着下结论，免得「无自选」闪一下又变成别的
const skeleton = computed(
  () =>
    !hasRows.value
    && !noMarketData.value
    && (loading.value || (snapshot.value !== null && stockCount.value === null))
)
// 「当日行情未入库」本身就是一条完整空态，没有旧结果时不必再压一条同义错误条
const showErrorBar = computed(() => Boolean(error.value) && (hasRows.value || !noMarketData.value))

const sortedItems = computed(() => {
  const window = sortWindow.value ?? DEFAULT_WINDOW
  const direction = sortWindow.value === null ? -1 : sortDir.value === 'asc' ? 1 : -1
  return [...items.value].sort((left, right) => {
    const leftValue = deviationOf(left, window)
    const rightValue = deviationOf(right, window)
    // 缺数（上市不足）永远排在最后，不随升/降序翻面
    if (leftValue === null && rightValue === null) return left.code.localeCompare(right.code)
    if (leftValue === null) return 1
    if (rightValue === null) return -1
    const compared = (leftValue - rightValue) * direction
    return compared || left.code.localeCompare(right.code)
  })
})

function maRow(item, window) {
  return (item.mas || []).find((row) => row.window === window) || null
}

/** 排序键：偏离百分比的绝对值；该条均线数据不足时为 null。 */
function deviationOf(item, window) {
  const value = maRow(item, window)?.deviationPct
  if (value === null || value === undefined) return null
  const number = Math.abs(Number(value))
  return Number.isFinite(number) ? number : null
}

function isBlank(row) {
  return !row || row.ma === null || row.ma === undefined
}

function deviationText(row) {
  if (isBlank(row)) return '—'
  const value = Number(row.deviationPct)
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
}

function deviationTone(row) {
  if (isBlank(row)) return 'text-muted-foreground'
  const value = Number(row.deviationPct)
  if (value > 0) return 'text-up'
  if (value < 0) return 'text-down'
  return 'text-flat'
}

function sideArrow(row) {
  return row?.closeSide === 'below' ? '↓' : '↑'
}

function sideTitle(row) {
  return row?.closeSide === 'below' ? '收盘在均线下方' : '收盘在均线上方'
}

function deltaText(row) {
  const value = row?.deltaPp
  if (value === null || value === undefined) return '—'
  return `${value > 0 ? '+' : ''}${Number(value).toFixed(2)}pp`
}

function touchMark(touchType) {
  return TOUCH_MARKS[touchType]?.text ?? ''
}

function touchLabel(touchType) {
  return TOUCH_MARKS[touchType]?.label ?? '未到线'
}

function touchTone(touchType) {
  return TOUCH_MARKS[touchType]?.tone ?? 'text-muted-foreground'
}

function touchChip(touchType) {
  return TOUCH_MARKS[touchType]?.chip ?? ''
}

function insufficientTitle(window) {
  return `上市不足 ${window} 个交易日`
}

function alignmentText(item) {
  return ALIGN_LABELS[item.alignment] ?? '—'
}

function alignmentTone(item) {
  return ALIGN_TONE[item.alignment] ?? 'text-muted-foreground'
}

/** 连续同侧天数取 MA20 这一条：表里只占一列，说明写在表头与提示里。 */
function streakText(item) {
  const value = maRow(item, DEFAULT_WINDOW)?.streakDays
  return value === null || value === undefined ? '—' : `${value} 天`
}

function streakTitle(item) {
  const value = maRow(item, DEFAULT_WINDOW)?.streakDays
  if (value === null || value === undefined) return `上市不足 ${DEFAULT_WINDOW} 个交易日`
  return `收盘连续 ${value} 个交易日位于 MA${DEFAULT_WINDOW} 同一侧`
}

function sortMark(window) {
  if (sortWindow.value === null) return window === DEFAULT_WINDOW ? '↓' : '↕'
  if (sortWindow.value !== window) return '↕'
  return sortDir.value === 'asc' ? '↑' : '↓'
}

function toggleSort(window) {
  if (sortWindow.value === window) {
    sortDir.value = sortDir.value === 'asc' ? 'desc' : 'asc'
    return
  }
  sortWindow.value = window
  sortDir.value = 'desc'
}

function resetSort() {
  sortWindow.value = null
  sortDir.value = 'desc'
}

function goDetail(code) {
  router.push(`/stocks/${code}`)
}

/** 一条股票三行明细（MA5 / MA20 / MA60）；数据不足的均线没有明细，整组不渲染。 */
function whyGroups(item) {
  return (item.mas || []).filter((row) => (row.why || []).length > 0)
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    snapshot.value = await fetchMaPositions()
    noMarketData.value = false
  } catch (err) {
    // 失败保留上一次结果：只在从没拿到过数据时才落到空态卡片
    noMarketData.value = err.status === 404
    error.value = err.message
  } finally {
    loading.value = false
  }
}

/** 自选只用于空态措辞，取不到不影响主表（snapshot 自己已经排除指数）。 */
async function loadStockCount() {
  try {
    const data = await fetchWatchlist()
    stockCount.value = (data.items || []).filter((item) => item.kind === 'stock').length
  } catch {
    stockCount.value = null
  }
}

/**
 * 说明元数据与术语表都与快照解耦：任一失败只影响说明区的文字/链接，
 * 表格照常渲染——这是票面「面板展开不影响快照请求与结果」的落点。
 */
async function loadExplain(force = false) {
  await loadScreeningPresets(force)
  loadGlossaryTerms()
}

onMounted(() => {
  load()
  loadStockCount()
  loadExplain()
})
</script>

<template>
  <AppShell>
    <div class="mb-6 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold tracking-tight">均线位置</h1>
        <p class="mt-1 text-sm text-muted-foreground">{{ subtitle }}</p>
      </div>
      <Button variant="outline" size="sm" :disabled="loading" @click="load">
        <RefreshCw :class="cn('h-3.5 w-3.5', loading && 'animate-spin')" /> 刷新
      </Button>
    </div>

    <!-- 与 /screen 同一句，只换主语与谓词；不可关闭 -->
    <ScopeNote :page="SCOPE_PAGE_MA" />
    <PresetExplainPanel
      v-model:open="explainOpen"
      :summary="touchPreset?.description"
      :explain="touchPreset?.explain"
      :terms="glossary"
      :loading="explainLoading"
      :failed="explainFailed"
      :show-filters="false"
      :show-ranking="false"
      @retry="loadExplain(true)"
    />

    <p
      v-if="showErrorBar"
      class="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
    >
      <span>{{ error }}</span>
      <span class="flex items-center gap-3">
        <router-link v-if="noMarketData" to="/pipeline" class="text-xs underline underline-offset-2">
          去运行记录
        </router-link>
        <button type="button" class="text-xs underline underline-offset-2" @click="load">重试</button>
      </span>
    </p>

    <Card v-if="skeleton">
      <CardContent class="space-y-3 p-5">
        <div v-for="index in 6" :key="index" class="h-9 animate-pulse rounded bg-secondary" />
      </CardContent>
    </Card>

    <Card v-else-if="hasRows">
      <div class="flex flex-wrap items-center justify-between gap-2 border-b px-5 py-2.5 text-xs text-muted-foreground">
        <span>{{ sortLabel }}</span>
        <button
          v-if="sortWindow !== null"
          type="button"
          class="underline underline-offset-2 hover:text-foreground"
          @click="resetSort"
        >
          恢复默认排序（MA20 偏离绝对值降序）
        </button>
      </div>

      <div class="max-h-[calc(100vh-18rem)] overflow-auto">
        <table class="w-full min-w-[1080px] text-sm">
          <thead class="sticky top-0 z-10 border-b bg-secondary text-xs text-muted-foreground">
            <tr>
              <th v-if="showRank" class="w-10 px-3 py-2.5 text-right font-medium" title="按 MA20 偏离绝对值排序的名次">#</th>
              <th class="px-4 py-2.5 text-left font-medium">代码 / 名称</th>
              <th class="px-4 py-2.5 text-right font-medium">收盘</th>
              <th v-for="window in WINDOWS" :key="window" class="px-3 py-2.5 text-right font-medium">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 hover:text-foreground"
                  :title="`按 MA${window} 偏离绝对值排序`"
                  @click="toggleSort(window)"
                >
                  MA{{ window }} <span class="text-[10px]">{{ sortMark(window) }}</span>
                </button>
              </th>
              <th class="px-4 py-2.5 text-left font-medium">排列状态</th>
              <th class="px-4 py-2.5 text-right font-medium" title="收盘位于 MA20 同一侧的连续交易日数">连续天数</th>
              <th class="px-2 py-2.5 text-center font-medium" title="展开这一行的判定明细">为什么</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="(item, index) in sortedItems" :key="item.code">
              <tr
                class="cursor-pointer border-b align-top hover:bg-accent/40"
                @click="goDetail(item.code)"
              >
                <td v-if="showRank" class="px-3 py-3 text-right font-mono text-xs text-muted-foreground">
                  {{ index + 1 }}
                </td>
                <td class="px-4 py-3">
                  <div class="font-mono text-xs text-primary">{{ item.code }}</div>
                  <div class="mt-0.5">{{ item.name || '—' }}</div>
                </td>
                <td class="px-4 py-3 text-right font-mono">{{ formatPrice(item.close) }}</td>
                <td v-for="window in WINDOWS" :key="window" class="px-3 py-3 text-right">
                  <template v-if="isBlank(maRow(item, window))">
                    <span
                      class="text-muted-foreground"
                      :title="insufficientTitle(window)"
                      :aria-label="insufficientTitle(window)"
                    >—</span>
                  </template>
                  <template v-else>
                    <div class="font-mono text-xs" :class="deviationTone(maRow(item, window))">
                      {{ deviationText(maRow(item, window)) }}
                      <span class="ml-0.5 text-[10px] text-muted-foreground" :title="sideTitle(maRow(item, window))">
                        {{ sideArrow(maRow(item, window)) }}
                      </span>
                    </div>
                    <div class="mt-1 flex items-center justify-end gap-1 text-[10px]">
                      <span
                        v-if="touchMark(maRow(item, window).touchType)"
                        :class="cn('rounded px-1 text-[11px] font-medium leading-4', touchChip(maRow(item, window).touchType), touchTone(maRow(item, window).touchType))"
                        :title="touchLabel(maRow(item, window).touchType)"
                        :aria-label="touchLabel(maRow(item, window).touchType)"
                      >{{ touchMark(maRow(item, window).touchType) }}</span>
                      <span class="font-mono text-muted-foreground" title="较昨日偏离变化">{{ deltaText(maRow(item, window)) }}</span>
                    </div>
                  </template>
                </td>
                <td class="px-4 py-3">
                  <Badge v-if="item.alignment" variant="secondary" :class="cn('font-normal', alignmentTone(item))">{{ alignmentText(item) }}</Badge>
                  <span v-else class="text-muted-foreground" title="三条均线尚未全部可用">—</span>
                </td>
                <td class="px-4 py-3 text-right font-mono text-xs" :title="streakTitle(item)">
                  {{ streakText(item) }}
                </td>
                <td class="px-2 py-3 text-center">
                  <button
                    type="button"
                    class="inline-flex h-6 w-6 items-center justify-center rounded text-muted-foreground hover:bg-secondary hover:text-foreground"
                    :aria-expanded="isWhyOpen(item.code) ? 'true' : 'false'"
                    :aria-label="`${item.code} 的判定明细`"
                    :title="isWhyOpen(item.code) ? '收起为什么' : '展开为什么'"
                    @click.stop="toggleWhy(item.code)"
                  >
                    <ChevronDown :class="cn('h-4 w-4 transition-transform', isWhyOpen(item.code) && 'rotate-180')" />
                  </button>
                </td>
              </tr>
              <tr v-if="isWhyOpen(item.code)" class="border-b bg-secondary/30">
                <td :colspan="showRank ? 9 : 8" class="px-4 py-3">
                  <div v-if="whyGroups(item).length" class="space-y-3">
                    <WhyDetail
                      v-for="row in whyGroups(item)"
                      :key="row.window"
                      :heading="`MA${row.window}`"
                      :items="row.why"
                    />
                  </div>
                  <WhyDetail v-else :items="[]" />
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
    </Card>

    <Card v-else-if="noMarketData">
      <CardContent class="px-6 py-12 text-center">
        <p class="text-sm font-medium">当日行情尚未入库</p>
        <p class="mt-1 text-sm text-muted-foreground">请先在运行记录里完成收盘数据更新，再回来看读数。</p>
        <router-link to="/pipeline" class="mt-4 inline-block text-sm text-primary hover:underline">
          去运行记录 →
        </router-link>
      </CardContent>
    </Card>

    <Card v-else-if="emptyKind === 'no-watchlist'">
      <CardContent class="px-6 py-12 text-center">
        <Star class="mx-auto h-8 w-8 text-muted-foreground" />
        <p class="mt-3 text-sm font-medium">自选里还没有股票</p>
        <p class="mt-1 text-sm text-muted-foreground">先在自选里添加股票，这里才有可看的读数；指数不进这张表。</p>
        <router-link to="/dashboard#watchlist" class="mt-4 inline-block text-sm text-primary hover:underline">
          去添加自选 →
        </router-link>
      </CardContent>
    </Card>

    <Card v-else-if="snapshot">
      <CardContent class="px-6 py-12 text-center">
        <p class="text-sm font-medium">自选里的股票当日没有读数</p>
        <p class="mt-1 text-sm text-muted-foreground">
          它们今日停牌，或收盘数据还没入库。停牌的票不会出现在表里，也不会报错。
        </p>
        <router-link to="/pipeline" class="mt-4 inline-block text-sm text-primary hover:underline">
          去运行记录 →
        </router-link>
      </CardContent>
    </Card>

    <Card v-else-if="error">
      <CardContent class="px-6 py-12 text-center">
        <p class="text-sm font-medium">读数没有加载出来</p>
        <p class="mt-1 text-sm text-muted-foreground">后端暂时没返回数据，稍后再试。</p>
        <Button variant="outline" size="sm" class="mt-4" @click="load">重试</Button>
      </CardContent>
    </Card>

    <p v-if="loading && snapshot" class="mt-3 flex items-center gap-1.5 text-xs text-muted-foreground">
      <Loader2 class="h-3.5 w-3.5 animate-spin" /> 刷新中
    </p>

    <p class="mt-4 rounded-lg bg-secondary/50 px-3 py-2 text-xs text-muted-foreground">
      后复权口径、收盘数据，次日才可执行 · 日线只有 OHLC，无法还原盘中先后顺序 · 不构成投资建议
    </p>
  </AppShell>
</template>
