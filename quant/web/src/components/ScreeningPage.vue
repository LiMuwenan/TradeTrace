<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ChevronDown, Loader2, RefreshCw, Search } from 'lucide-vue-next'
import {
  addToWatchlist,
  fetchWatchlist,
  runScreening,
} from '../api/client'
import { formatAmount, formatPercent, formatPrice, formatTurn, quoteClass } from '../lib/format'
import { glossaryTerms, loadGlossaryTerms } from '../lib/glossary'
import { SCREEN_PRESET_TEMPLATE, calibrationText, calibrationVariant, useActivePlans } from '../lib/plans'
import { useRowExpansion } from '../lib/rowExpansion'
import { SCOPE_PAGE_SCREEN } from '../lib/screeningScope'
import {
  loadScreeningPresets,
  presetsById,
  presetsLoading,
  screeningPresets,
  presetExplainState,
} from '../lib/screeningPresets'
import { cn } from '../lib/utils'
import AddPlanDialog from './AddPlanDialog.vue'
import AppShell from './AppShell.vue'
import Badge from './ui/Badge.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'
import CardContent from './ui/CardContent.vue'
import PresetExplainPanel from './PresetExplainPanel.vue'
import ScopeNote from './ScopeNote.vue'
import WhyDetail from './WhyDetail.vue'

const route = useRoute()
const router = useRouter()
// 方案元数据放模块级缓存：刷新失败时保留上一次结果，参数控件不会跟着消失
const presets = screeningPresets
const loadingPresets = presetsLoading
// 说明面板的展开态：纯展示状态，不进 URL，切换方案时收起
const explainOpen = ref(false)
// 说明里的术语链接走共享词表，与本页筛选逻辑无关
const glossary = glossaryTerms
const presetId = ref('trend')
// 参数值按 name 存放，控件由后端元数据的 params 驱动，加方案不必再加一套 ref/校验/URL 复原
const DEFAULT_PARAMS = { n: 60, threshold: 15, k: 2.5, pct: 20, window: 20, side: 'any', scope: 'market' }
const paramValues = ref({ ...DEFAULT_PARAMS })
const loading = ref(false)
const error = ref('')
const paramError = ref('')
const noData = ref(false)
const result = ref(null)
// 「为什么命中」的展开行：明细随列表一起下发，展开只是显隐，不触发任何请求
const { isOpen: isWhyOpen, toggle: toggleWhy, reset: resetWhy } = useRowExpansion()
const sortKey = ref('')
const sortDir = ref('asc')
const watchlistStatus = ref(new Map())
const addingCode = ref('')
const addNotice = ref('')
const addError = ref('')
const watchlistError = ref('')
// 已有未结束计划的标的：入口按钮置灰并提示「已有计划」
const { activePlans, loadActivePlans } = useActivePlans()
const planDialogOpen = ref(false)
const planTarget = ref(null)
const planDialogInitialTemplate = ref('')
let urlReady = false
let applyingQuery = false

const SORT_LABELS = {
  code: '代码',
  name: '名称',
  close: '最新价',
  pctChg: '涨跌幅',
  amount: '成交额',
  turn: '换手率',
  pePercentile: '行业 PE 百分位',
}

const currentPreset = computed(
  () => presets.value.find((item) => item.id === presetId.value) || null
)
const presetParams = computed(() => currentPreset.value?.params || [])
// 说明区的降级口径与 /ma 共用一处：只在确实没有可渲染的说明时才报失败/加载中
const { failed: explainFailed, loading: explainLoading } = presetExplainState(presetId)

// 各参数的展示单位：数字参数拼前后缀，字符串参数（方向、比较范围）给中文名
const PARAM_UNITS = {
  n: { suffix: ' 日' },
  threshold: { suffix: '%' },
  k: { suffix: ' 倍' },
  pct: { prefix: '前 ', suffix: '%' },
  window: { prefix: 'MA' },
  side: { options: { any: '任一', up: '上穿', down: '下穿' } },
  scope: { options: { market: '全市场', industry: '行业内' } },
}

// 非法值静默回落默认的参数：地址里的脏 scope 不该把整页卡在错误提示上（05 号票「回落全市场」）
const SILENT_FALLBACK = new Set(['scope'])

/** 说明面板按比较范围取文案：行业内与全市场的判定、排序都不是一回事。 */
const explain = computed(() => {
  const preset = currentPreset.value
  if (!preset) return null
  return preset.explainByScope?.[paramValues.value.scope] || preset.explain
})

function paramSpec(name) {
  return presetParams.value.find((param) => param.name === name)
}

/** 行业内模式下「分位」是百分位上限，不是「前 N%」的截断线（术语表：分位 ≠ 百分位）。 */
function isIndustryScope() {
  return paramValues.value.scope === 'industry'
}

function paramLabel(spec) {
  if (spec.name === 'pct' && isIndustryScope()) return '行业 PE 百分位上限'
  return spec.label
}

function paramOptions(spec) {
  if (!spec) return []
  if (spec.options) return spec.options
  const min = spec.min ?? 10
  const max = spec.max ?? 30
  const step = spec.step ?? 5
  const values = []
  for (let value = min; value <= max; value += step) values.push(value)
  return values
}

function optionText(spec, option) {
  if (spec.name === 'pct' && isIndustryScope()) return `≤ ${option}`
  const unit = PARAM_UNITS[spec.name] || {}
  if (unit.options) return unit.options[option] ?? String(option)
  return `${unit.prefix ?? ''}${option}${unit.suffix ?? ''}`
}

function paramProblem(spec) {
  const options = paramOptions(spec)
  const value = paramValues.value[spec.name]
  if (spec.type === 'number') {
    const numeric = Number(value)
    const min = spec.min ?? 10
    const max = spec.max ?? 30
    if (!Number.isFinite(numeric) || numeric < min || numeric > max) {
      return `${spec.label}应为 ${min}–${max}%`
    }
    return ''
  }
  const accepted = options.some((option) =>
    typeof option === 'number' ? Number(option) === Number(value) : option === value
  )
  if (accepted) return ''
  return `${paramLabel(spec)}应为 ${options.map((option) => optionText(spec, option)).join(' 或 ')}`
}

function parseParam(spec, raw) {
  const options = paramOptions(spec)
  if (spec.type === 'number') {
    const value = Number(raw)
    const min = spec.min ?? 10
    const max = spec.max ?? 30
    return Number.isFinite(value) && value >= min && value <= max ? value : undefined
  }
  if (typeof spec.default === 'number') {
    const value = Number(raw)
    return Number.isInteger(value) && options.includes(value) ? value : undefined
  }
  const value = String(raw)
  return options.includes(value) ? value : undefined
}

const thresholdOptions = computed(() => paramOptions(paramSpec('threshold')))
const kOptions = computed(() => paramOptions(paramSpec('k')))
const pctOptions = computed(() => paramOptions(paramSpec('pct')))
// 最宽的一档（30）：空态提示与「放宽一档」按钮都读它，不在页面里再写一遍 30
const widestPct = computed(() => pctOptions.value.at(-1) ?? 30)
// 空结果时的「放宽一档」按钮：全市场是「前 N% 分位」，行业内是「百分位上限」，措辞跟着范围走
const loosePctText = computed(() =>
  isIndustryScope() ? `把上限放宽到 ${widestPct.value}` : `改用 ${widestPct.value}% 分位`
)

const emptyHint = computed(() => {
  if (presetId.value === 'volume') return '可以试着降低量比下限。'
  if (presetId.value === 'oversold') return '可以试着降低回撤阈值。'
  if (presetId.value === 'value') {
    // 行业内模式下 `pct` 是百分位上限，不是「前 N%」的截断线（术语表：分位 ≠ 百分位）
    return isIndustryScope()
      ? `可以试试把行业 PE 百分位上限放宽到 ${widestPct.value}。`
      : `可以试试放宽到 ${widestPct.value}% 分位。`
  }
  if (presetId.value === 'ma_touch') return '可以切到「任一」方向，或换一条更短的均线。'
  return '可以试着缩短时间窗。'
})
const subtitle = computed(() => {
  if (!result.value) return '按当日收盘数据筛选'
  return `共 ${result.value.total} 只 · 数据日期 ${result.value.tradeDate}`
})
/** 「升序 / 降序」只写一次：推荐顺序与用户点列头的提示都用它。 */
function directionText(direction) {
  return direction === 'asc' ? '升序' : '降序'
}

/**
 * 推荐顺序由后端 `ranking` 说明：全市场是 E/P 降序、行业内是行业 PE 百分位升序。
 * 页面不自己按方案名猜排法——「最便宜的在最前」要能被读出来，而不只是结果恰好如此。
 */
const recommendedOrder = computed(() => {
  const ranking = result.value?.ranking
  if (!ranking) return '按方案推荐顺序'
  // 纯拉丁指标名（E/P）与中文之间留空格，`按E/P降序` 挤在一起读不通；
  // 「行业 PE 百分位」这种中英混排的标签自己带空格，不再额外加
  const label = /[\u4e00-\u9fff]/.test(ranking.label) ? ranking.label : ` ${ranking.label} `
  return `按${label}${directionText(ranking.direction)}`
})
const orderText = computed(() => (sortKey.value ? '当前排序' : recommendedOrder.value))
const footerText = computed(() => {
  if (!result.value) return ''
  // 截断条数取响应里的 returned，不在页面里再写一遍 100
  const { total, truncated, returned } = result.value
  return truncated
    ? `共 ${total} 只，展示前 ${returned}（${orderText.value}）；可缩小参数范围查看更少结果`
    : `共 ${total} 只`
})
const universeText = computed(() =>
  result.value ? `从 ${result.value.universeCount} 只中筛出` : ''
)

const sortSummary = computed(() =>
  sortKey.value
    ? `已按${SORT_LABELS[sortKey.value]}${directionText(sortDir.value)}`
    : recommendedOrder.value
)
const sortedItems = computed(() => {
  const items = result.value?.items || []
  if (!sortKey.value) return items
  const key = sortKey.value
  const direction = sortDir.value === 'asc' ? 1 : -1
  const stringKeys = ['code', 'name']
  return [...items].sort((left, right) => {
    let compared
    if (stringKeys.includes(key)) {
      compared = String(left[key] ?? '').localeCompare(String(right[key] ?? ''), 'zh')
    } else {
      // null 必须先变成 NaN 再判：`Number(null)` 是 0，会把「没有百分位的亏损股」
      // 排到最便宜的一端，升序时直接顶到第一行
      const leftValue = left[key] === null || left[key] === undefined ? NaN : Number(left[key])
      const rightValue = right[key] === null || right[key] === undefined ? NaN : Number(right[key])
      const leftMissing = !Number.isFinite(leftValue)
      const rightMissing = !Number.isFinite(rightValue)
      // 缺数恒在末尾，不随升/降序翻面（与行业温度页、/ma 同一套约定）
      if (leftMissing && rightMissing) compared = 0
      else if (leftMissing) return 1
      else if (rightMissing) return -1
      else compared = leftValue - rightValue
    }
    compared *= direction
    return compared || String(left.code).localeCompare(String(right.code))
  })
})
const canRun = computed(() => !loading.value && !loadingPresets.value)

function sortMark(key) {
  if (sortKey.value !== key) return '↕'
  return sortDir.value === 'asc' ? '↑' : '↓'
}

function toggleSort(key) {
  if (sortKey.value === key) {
    sortDir.value = sortDir.value === 'asc' ? 'desc' : 'asc'
    return
  }
  sortKey.value = key
  sortDir.value = key === 'code' || key === 'name' ? 'asc' : 'desc'
}

function resetSort() {
  sortKey.value = ''
  sortDir.value = 'asc'
}

function queryValue(value) {
  return Array.isArray(value) ? value[0] : value
}

function validateParams() {
  return presetParams.value
    .map((spec) => paramProblem(spec))
    .filter(Boolean)
    .join('；')
}

function _applyQueryState() {
  const requested = queryValue(route.query.preset)
  if (requested && !presets.value.some((item) => item.id === requested)) {
    paramError.value = `未知筛选方案：${requested}`
    return false
  }
  const preset =
    presets.value.find((item) => item.id === requested) ||
    presets.value.find((item) => item.id === 'trend') ||
    presets.value[0]
  if (!preset) return false

  presetId.value = preset.id
  applyPresetDefaults(preset)
  const problems = []

  for (const spec of presetParams.value) {
    const raw = queryValue(route.query[spec.name])
    if (raw === undefined) continue
    const parsed = parseParam(spec, raw)
    if (parsed === undefined) {
      // scope 脏值回落默认并继续，其余参数照旧报错（它们是真的填错了）
      if (SILENT_FALLBACK.has(spec.name)) paramValues.value[spec.name] = spec.default
      else problems.push(paramProblem(spec) || `${spec.label}取值无效`)
    } else {
      paramValues.value[spec.name] = parsed
    }
  }

  if (problems.length) {
    paramError.value = problems.join('；')
    return false
  }
  paramError.value = ''
  return true
}

function applyQueryState() {
  applyingQuery = true
  try {
    return _applyQueryState()
  } finally {
    applyingQuery = false
    // 从 URL 换到另一个方案时同样收起，与点击 Tab 的行为一致
    explainOpen.value = false
  }
}

function stateQuery() {
  const query = { preset: presetId.value }
  for (const spec of presetParams.value) {
    query[spec.name] = String(paramValues.value[spec.name])
  }
  return query
}

function queryMatchesState() {
  const query = stateQuery()
  return (
    Object.keys(query).length === Object.keys(route.query).length &&
    Object.entries(query).every(([key, value]) => String(route.query[key] ?? '') === value)
  )
}

function syncUrl() {
  if (!urlReady || applyingQuery || queryMatchesState()) return
  router.replace({ path: '/screen', query: stateQuery() })
}

async function loadPresets(force = false) {
  if (!(await loadScreeningPresets(force))) return false
  // 元数据可能换了默认方案：当前 id 不在列表里就退回 trend / 第一个
  if (!presetsById.value[presetId.value]) {
    const fallback = presetsById.value.trend || presets.value[0]
    if (!fallback) return false
    presetId.value = fallback.id
    applyPresetDefaults(fallback)
  }
  return true
}

/** 说明区失败后的重试：重新取元数据；首次进入时补上被失败的初始化。 */
async function retryPresets() {
  if (!(await loadPresets())) return
  if (!urlReady) {
    await startFromQuery()
    return
  }
  // 冷启动失败时页面还没跑过筛选，恢复后补一次，否则结果区是空的
  if (!result.value) await run()
}

function applyPresetDefaults(preset) {
  const next = { ...DEFAULT_PARAMS }
  for (const spec of preset.params || []) {
    next[spec.name] = preset.defaults?.[spec.name] ?? spec.default ?? next[spec.name]
  }
  paramValues.value = next
}

async function refresh() {
  // 手动刷新要连方案说明一起取新的，不吃缓存
  if (await loadPresets(true)) {
    loadActivePlans()
    await run()
  }
}

function openPlanDialog(item) {
  if (activePlans.value.has(item.code)) return
  planTarget.value = { code: item.code, name: item.name || '' }
  planDialogInitialTemplate.value = SCREEN_PRESET_TEMPLATE[presetId.value] || ''
  planDialogOpen.value = true
}

function onPlanCreated(plan) {
  router.push(`/plans/${plan.id}`)
}

async function run() {
  const invalid = validateParams()
  if (invalid) {
    paramError.value = invalid
    return
  }
  paramError.value = ''
  noData.value = false
  loading.value = true
  error.value = ''
  syncUrl()
  const params = {}
  for (const spec of presetParams.value) params[spec.name] = paramValues.value[spec.name]
  try {
    result.value = await runScreening(presetId.value, params)
    resetSort()
    resetWhy()
  } catch (err) {
    if (err.status === 404) {
      noData.value = true
      if (!result.value) error.value = ''
      else error.value = err.message
    } else {
      error.value = err.message
    }
  } finally {
    loading.value = false
  }
}

async function selectPreset(preset) {
  if (preset.id === presetId.value) return
  presetId.value = preset.id
  // 换成新方案就收起说明，避免展开着读到上一个方案的文案
  explainOpen.value = false
  addNotice.value = ''
  addError.value = ''
  applyPresetDefaults(preset)
  await run()
}

async function useShortWindow() {
  paramValues.value.n = 20
  await run()
}

async function useLooseThreshold() {
  paramValues.value.threshold = thresholdOptions.value[0] ?? 10
  await run()
}

async function useLooseK() {
  paramValues.value.k = kOptions.value[0] ?? 2
  await run()
}

async function useLoosePct() {
  paramValues.value.pct = widestPct.value
  await run()
}

async function useAnySide() {
  paramValues.value.side = 'any'
  await run()
}

async function loadWatchlist() {
  watchlistError.value = ''
  try {
    const data = await fetchWatchlist()
    watchlistStatus.value = new Map(
      (data.items || []).map((item) => [item.code, 'existing'])
    )
  } catch (err) {
    watchlistError.value = `自选清单加载失败：${err.message}`
  }
}

async function addStock(code) {
  if (addingCode.value || watchlistStatus.value.has(code)) return
  addingCode.value = code
  addError.value = ''
  addNotice.value = ''
  try {
    await addToWatchlist(code)
    watchlistStatus.value = new Map([...watchlistStatus.value, [code, 'added']])
    addNotice.value = '已加入自选；现有‘全部自选’规则会开始跟踪它'
  } catch (err) {
    addError.value = err.message
  } finally {
    addingCode.value = ''
  }
}

function watchlistButtonText(code) {
  if (addingCode.value === code) return '加入中…'
  if (watchlistStatus.value.has(code)) {
    return watchlistStatus.value.get(code) === 'added' ? '已自选' : '已在自选'
  }
  return '加入自选'
}

function goDetail(code) {
  router.push(`/stocks/${code}`)
}

/** 按 URL 复原方案与参数后跑一次；初始化与元数据重试共用同一条路径。 */
async function startFromQuery() {
  const valid = applyQueryState()
  urlReady = true
  if (!valid) return
  syncUrl()
  await run()
}

async function initialize() {
  const [, presetsLoaded] = await Promise.all([
    loadWatchlist(),
    loadPresets(),
    loadGlossaryTerms(),
    loadActivePlans(),
  ])
  if (!presetsLoaded) return
  await startFromQuery()
}

watch(
  () => route.query,
  () => {
    if (!urlReady || queryMatchesState()) return
    if (applyQueryState()) run()
  }
)
onMounted(initialize)
</script>

<template>
  <AppShell>
    <div class="mb-6 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold tracking-tight">股票筛选</h1>
        <p class="mt-1 text-sm text-muted-foreground">{{ subtitle }}</p>
      </div>
      <Button variant="outline" size="sm" :disabled="loading || loadingPresets" @click="refresh">
        <RefreshCw class="h-3.5 w-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
      </Button>
    </div>

    <p
      v-if="error"
      class="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
    >
      <span>{{ error }}</span>
      <span class="flex items-center gap-3">
        <router-link v-if="noData" to="/pipeline" class="text-xs underline underline-offset-2">
          去运行记录
        </router-link>
        <button type="button" class="text-xs underline underline-offset-2" @click="run">重试</button>
      </span>
    </p>

    <div class="mb-2 flex flex-wrap items-center gap-2 border-b pb-3">
      <button
        v-for="preset in presets"
        :key="preset.id"
        type="button"
        class="rounded-lg px-3 py-1.5 text-sm transition-colors"
        :class="
          preset.id === presetId
            ? 'bg-accent font-medium text-accent-foreground'
            : 'text-muted-foreground hover:bg-secondary hover:text-foreground'
        "
        @click="selectPreset(preset)"
      >
        {{ preset.label }}
      </button>
      <Badge
        v-if="currentPreset?.calibration"
        :variant="calibrationVariant(currentPreset.calibration)"
        class="ml-auto"
      >
        {{ calibrationText(currentPreset.calibration) }}
      </Badge>
    </div>
    <!-- 筛选与预警的区别只讲一次，措辞在 lib/screeningScope.js，/ma 复用同一句 -->
    <ScopeNote :page="SCOPE_PAGE_SCREEN" />
    <PresetExplainPanel
      v-model:open="explainOpen"
      :summary="currentPreset?.description"
      :explain="explain"
      :terms="glossary"
      :loading="explainLoading"
      :failed="explainFailed"
      @retry="retryPresets"
    />

    <Card class="mb-4">
      <CardContent class="flex flex-wrap items-end gap-4 p-5">
        <div v-for="spec in presetParams" :key="spec.name">
          <label :for="`screen-${spec.name}`" class="mb-1 block text-xs text-muted-foreground">
            {{ paramLabel(spec) }}
          </label>
          <select
            :id="`screen-${spec.name}`"
            v-model="paramValues[spec.name]"
            :disabled="loading"
            class="h-10 min-w-[120px] rounded-lg border border-input bg-background px-2 text-sm disabled:opacity-60"
          >
            <option v-for="option in paramOptions(spec)" :key="option" :value="option">
              {{ optionText(spec, option) }}
            </option>
          </select>
        </div>
        <Button :disabled="!canRun" @click="run">
          <Loader2 v-if="loading" class="h-4 w-4 animate-spin" />
          {{ loading ? '筛选中…' : '开始筛选' }}
        </Button>
        <p v-if="paramError" class="w-full text-sm text-destructive">{{ paramError }}</p>
      </CardContent>
    </Card>

    <p
      v-if="watchlistError"
      class="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-warning/40 bg-warning-soft px-3 py-2 text-sm text-warning"
    >
      <span>{{ watchlistError }}</span>
      <button type="button" class="text-xs underline underline-offset-2" @click="loadWatchlist">
        重试
      </button>
    </p>
    <p
      v-if="addNotice"
      class="mb-3 rounded-lg border border-success bg-success-soft px-3 py-2 text-sm text-success"
    >
      {{ addNotice }}
    </p>
    <p
      v-if="addError"
      class="mb-3 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
    >
      {{ addError }}
    </p>

    <Card v-if="(loading || loadingPresets) && !result">
      <CardContent class="space-y-3 p-5">
        <div v-for="index in 6" :key="index" class="h-9 animate-pulse rounded bg-secondary" />
      </CardContent>
    </Card>

    <Card v-else-if="noData && !result">
      <CardContent class="px-6 py-12 text-center">
        <p class="text-sm font-medium">当日行情尚未入库</p>
        <p class="mt-1 text-sm text-muted-foreground">请先在运行记录里完成收盘数据更新。</p>
        <router-link
          to="/pipeline"
          class="mt-4 inline-block text-sm text-primary hover:underline"
        >
          去运行记录 →
        </router-link>
      </CardContent>
    </Card>

    <Card v-else-if="result && result.items.length === 0">
      <CardContent class="px-6 py-12 text-center">
        <Search class="mx-auto h-8 w-8 text-muted-foreground" />
        <p class="mt-3 text-sm font-medium">今天没有股票满足这套条件</p>
        <p class="mt-1 text-sm text-muted-foreground">{{ emptyHint }}</p>
        <Button
          v-if="presetId === 'volume' && paramValues.k > (kOptions[0] ?? 2)"
          variant="outline"
          size="sm"
          class="mt-4"
          @click="useLooseK"
        >
          改用 {{ kOptions[0] }} 倍量比
        </Button>
        <Button
          v-else-if="presetId === 'oversold' && paramValues.threshold > (thresholdOptions[0] ?? 10)"
          variant="outline"
          size="sm"
          class="mt-4"
          @click="useLooseThreshold"
        >
          改用 {{ thresholdOptions[0] }}% 回撤阈值
        </Button>
        <Button
          v-else-if="presetId === 'value' && paramValues.pct < widestPct"
          variant="outline"
          size="sm"
          class="mt-4"
          @click="useLoosePct"
        >
          {{ loosePctText }}
        </Button>
        <Button
          v-else-if="presetId === 'ma_touch' && paramValues.side !== 'any'"
          variant="outline"
          size="sm"
          class="mt-4"
          @click="useAnySide"
        >
          改用任一方向
        </Button>
        <Button
          v-else-if="presetId === 'trend' && paramValues.n !== 20"
          variant="outline"
          size="sm"
          class="mt-4"
          @click="useShortWindow"
        >
          改用 20 日时间窗
        </Button>
      </CardContent>
    </Card>

    <Card v-else-if="result">
      <div class="flex flex-wrap items-center justify-between gap-2 border-b px-5 py-2.5 text-xs text-muted-foreground">
        <span>{{ sortSummary }}</span>
        <button
          v-if="sortKey"
          type="button"
          class="underline underline-offset-2 hover:text-foreground"
          @click="resetSort"
        >
          恢复推荐排序
        </button>
      </div>
      <div class="max-h-[calc(100vh-20rem)] overflow-auto">
        <table class="w-full min-w-[1240px] text-sm">
          <!-- 表头一律不换行：列一多，`最新价` / `行业 PE 百分位` 会被拆成两行，读起来像两个词 -->
          <thead class="sticky top-0 z-10 whitespace-nowrap border-b bg-secondary text-xs text-muted-foreground">
            <tr>
              <th class="px-4 py-2.5 text-left font-medium">
                <button type="button" class="inline-flex items-center gap-1 hover:text-foreground" @click="toggleSort('code')">
                  代码 <span class="text-[10px]">{{ sortMark('code') }}</span>
                </button>
              </th>
              <th class="px-4 py-2.5 text-left font-medium">
                <button type="button" class="inline-flex items-center gap-1 hover:text-foreground" @click="toggleSort('name')">
                  名称 <span class="text-[10px]">{{ sortMark('name') }}</span>
                </button>
              </th>
              <th class="px-4 py-2.5 text-right font-medium">
                <button type="button" class="inline-flex items-center gap-1 hover:text-foreground" @click="toggleSort('close')">
                  最新价 <span class="text-[10px]">{{ sortMark('close') }}</span>
                </button>
              </th>
              <th class="px-4 py-2.5 text-right font-medium">
                <button type="button" class="inline-flex items-center gap-1 hover:text-foreground" @click="toggleSort('pctChg')">
                  涨跌幅 <span class="text-[10px]">{{ sortMark('pctChg') }}</span>
                </button>
              </th>
              <th class="px-4 py-2.5 text-right font-medium">
                <button type="button" class="inline-flex items-center gap-1 hover:text-foreground" @click="toggleSort('amount')">
                  成交额 <span class="text-[10px]">{{ sortMark('amount') }}</span>
                </button>
              </th>
              <th class="px-4 py-2.5 text-right font-medium">
                <button type="button" class="inline-flex items-center gap-1 hover:text-foreground" @click="toggleSort('turn')">
                  换手率 <span class="text-[10px]">{{ sortMark('turn') }}</span>
                </button>
              </th>
              <th
                class="px-4 py-2.5 text-right font-medium"
                title="所属一级行业内 PE(TTM) 的百分位：0 最便宜、100 最贵；亏损股与样本不足为空"
              >
                <button type="button" class="inline-flex items-center gap-1 hover:text-foreground" @click="toggleSort('pePercentile')">
                  行业 PE 百分位 <span class="text-[10px]">{{ sortMark('pePercentile') }}</span>
                </button>
              </th>
              <th class="px-4 py-2.5 text-left font-medium">命中依据</th>
              <th class="hidden px-4 py-2.5 text-right font-medium lg:table-cell">数据日期</th>
              <th class="px-2 py-2.5 text-center font-medium" title="展开这一行的判定明细">为什么</th>
              <th class="px-4 py-2.5 text-right font-medium">加入计划</th>
              <th class="px-4 py-2.5 text-right font-medium">加入自选</th>
            </tr>
          </thead>
          <!-- 数据格默认不换行（列一多，`5.92 亿` 会在「亿」前断、`2026-12-07` 会折两行）；
               仅「命中依据」与整行明细是句子，单独放回换行 -->
          <tbody class="whitespace-nowrap">
            <template v-for="item in sortedItems" :key="item.code">
              <tr
                class="cursor-pointer border-b hover:bg-accent/40"
                @click="goDetail(item.code)"
              >
                <td class="px-4 py-3 font-mono text-xs text-primary">{{ item.code }}</td>
                <td class="px-4 py-3">
                  {{ item.name || '—' }}
                  <span v-if="item.industry" class="ml-1 text-xs text-muted-foreground">{{ item.industry.name }}</span>
                </td>
                <td class="px-4 py-3 text-right font-mono">{{ formatPrice(item.close) }}</td>
                <td class="px-4 py-3 text-right font-mono" :class="quoteClass(item.pctChg)">
                  {{ formatPercent(item.pctChg) }}
                </td>
                <td class="px-4 py-3 text-right font-mono">{{ formatAmount(item.amount) }}</td>
                <td class="px-4 py-3 text-right font-mono">{{ formatTurn(item.turn) }}</td>
                <td class="px-4 py-3 text-right font-mono">
                  {{ item.pePercentile ?? '—' }}
                </td>
                <td class="whitespace-normal px-4 py-3 text-xs text-muted-foreground">{{ item.evidence }}</td>
                <td class="hidden px-4 py-3 text-right font-mono text-xs text-muted-foreground lg:table-cell">
                  {{ result.tradeDate }}
                </td>
                <td class="px-2 py-3 text-center">
                  <button
                    type="button"
                    class="inline-flex h-6 w-6 items-center justify-center rounded text-muted-foreground hover:bg-secondary hover:text-foreground"
                    :aria-expanded="isWhyOpen(item.code) ? 'true' : 'false'"
                    :aria-label="`${item.code} 的命中明细`"
                    :title="isWhyOpen(item.code) ? '收起为什么' : '展开为什么'"
                    @click.stop="toggleWhy(item.code)"
                  >
                    <ChevronDown :class="cn('h-4 w-4 transition-transform', isWhyOpen(item.code) && 'rotate-180')" />
                  </button>
                </td>
                <td class="px-4 py-3 text-right">
                  <Button
                    variant="outline"
                    size="sm"
                    :disabled="activePlans.has(item.code)"
                    :title="activePlans.has(item.code) ? '该标的已有未结束计划' : ''"
                    @click.stop="openPlanDialog(item)"
                  >
                    {{ activePlans.has(item.code) ? '已有计划' : '加入计划' }}
                  </Button>
                </td>
                <td class="px-4 py-3 text-right">
                  <Button
                    variant="outline"
                    size="sm"
                    :disabled="watchlistStatus.has(item.code) || addingCode !== ''"
                    @click.stop="addStock(item.code)"
                  >
                    {{ watchlistButtonText(item.code) }}
                  </Button>
                </td>
              </tr>
              <tr v-if="isWhyOpen(item.code)" class="border-b bg-secondary/30">
                <td colspan="12" class="whitespace-normal px-4 py-3">
                  <WhyDetail :items="item.why" />
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-2 border-t px-5 py-3 text-xs text-muted-foreground">
        <span>{{ footerText }}</span>
        <span>{{ universeText }}</span>
      </div>
    </Card>

    <p class="mt-4 rounded-lg bg-secondary/50 px-3 py-2 text-xs text-muted-foreground">
      按条件筛出的结果，不构成投资建议；收盘数据，次日才可执行。
    </p>

    <AddPlanDialog
      :open="planDialogOpen"
      :code="planTarget?.code || ''"
      :name="planTarget?.name || ''"
      :initial-template="planDialogInitialTemplate"
      @close="planDialogOpen = false"
      @created="onPlanCreated"
    />
  </AppShell>
</template>
