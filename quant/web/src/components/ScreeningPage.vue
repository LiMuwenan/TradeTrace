<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Loader2, RefreshCw, Search } from 'lucide-vue-next'
import { fetchScreenings, fetchWatchlist, addToWatchlist, runScreening } from '../api/client'
import { formatAmount, formatPercent, formatPrice, formatTurn, quoteClass } from '../lib/format'
import AppShell from './AppShell.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'
import CardContent from './ui/CardContent.vue'

const route = useRoute()
const router = useRouter()
const presets = ref([])
const presetId = ref('trend')
const n = ref(60)
const threshold = ref(15)
const k = ref(2.5)
const pct = ref(20)
const loading = ref(false)
const loadingPresets = ref(false)
const error = ref('')
const paramError = ref('')
const noData = ref(false)
const result = ref(null)
const sortKey = ref('')
const sortDir = ref('asc')
const watchlistStatus = ref(new Map())
const addingCode = ref('')
const addNotice = ref('')
const addError = ref('')
const watchlistError = ref('')
let urlReady = false
let applyingQuery = false

const SORT_LABELS = {
  code: '代码',
  name: '名称',
  close: '最新价',
  pctChg: '涨跌幅',
  amount: '成交额',
  turn: '换手率',
}

const currentPreset = computed(
  () => presets.value.find((item) => item.id === presetId.value) || { label: '', description: '' }
)
const nParam = computed(() => currentPreset.value?.params?.find((param) => param.name === 'n'))
const nOptions = computed(() => nParam.value?.options || [20, 60])
const thresholdParam = computed(() =>
  currentPreset.value?.params?.find((param) => param.name === 'threshold')
)
const thresholdOptions = computed(() => {
  const param = thresholdParam.value
  if (!param) return []
  if (param.options) return param.options
  const min = param.min ?? 10
  const max = param.max ?? 30
  const step = param.step ?? 5
  const values = []
  for (let value = min; value <= max; value += step) values.push(value)
  return values
})
const kParam = computed(() => currentPreset.value?.params?.find((param) => param.name === 'k'))
const kOptions = computed(() => kParam.value?.options || [2, 2.5, 3, 5])
const pctParam = computed(() => currentPreset.value?.params?.find((param) => param.name === 'pct'))
const pctOptions = computed(() => pctParam.value?.options || [20, 30])

const emptyHint = computed(() => {
  if (presetId.value === 'volume') return '可以试着降低量比下限。'
  if (presetId.value === 'oversold') return '可以试着降低回撤阈值。'
  if (presetId.value === 'value') return '可以试试放宽到 30% 分位。'
  return '可以试着缩短时间窗。'
})
const subtitle = computed(() => {
  if (!result.value) return '按当日收盘数据筛选'
  return `共 ${result.value.total} 只 · 数据日期 ${result.value.tradeDate}`
})
const orderText = computed(() => (sortKey.value ? '当前排序' : '按推荐顺序'))
const footerText = computed(() => {
  if (!result.value) return ''
  const { total, truncated } = result.value
  return truncated
    ? `共 ${total} 只，展示前 100（${orderText.value}）；可缩小参数范围查看更少结果`
    : `共 ${total} 只`
})
const universeText = computed(() =>
  result.value ? `从 ${result.value.universeCount} 只中筛出` : ''
)
const rankingText = computed(() => {
  const ranking = result.value?.ranking
  if (!ranking) {
    if (presetId.value === 'volume') return '按量比降序'
    if (presetId.value === 'oversold') return '按回撤幅度降序'
    if (presetId.value === 'value') return '按 E/P 降序'
    return '按突破幅度升序'
  }
  return `按${ranking.label}${ranking.direction === 'desc' ? '降序' : '升序'}`
})
const sortSummary = computed(() =>
  sortKey.value
    ? `已按${SORT_LABELS[sortKey.value]}${sortDir.value === 'asc' ? '升序' : '降序'}`
    : '按方案推荐顺序'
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
      const leftValue = Number(left[key])
      const rightValue = Number(right[key])
      const leftMissing = !Number.isFinite(leftValue)
      const rightMissing = !Number.isFinite(rightValue)
      if (leftMissing && rightMissing) compared = 0
      else if (leftMissing) compared = 1
      else if (rightMissing) compared = -1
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
  const problems = []
  if (nParam.value && !nOptions.value.includes(Number(n.value))) {
    problems.push(`时间窗应为 ${nOptions.value.join(' 或 ')}`)
  }
  if (thresholdParam.value) {
    const value = Number(threshold.value)
    const min = thresholdParam.value.min ?? 10
    const max = thresholdParam.value.max ?? 30
    if (!Number.isFinite(value) || value < min || value > max) {
      problems.push(`回撤阈值应为 ${min}–${max}%`)
    }
  }
  if (kParam.value && !kOptions.value.includes(Number(k.value))) {
    problems.push(`量比下限应为 ${kOptions.value.join('、')}`)
  }
  if (pctParam.value && !pctOptions.value.includes(Number(pct.value))) {
    problems.push(`分位应为 ${pctOptions.value.join(' 或 ')}%`)
  }
  return problems.join('；')
}

function _applyQueryState() {
  const requested = queryValue(route.query.preset)
  const separator = '；'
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

  const rawN = queryValue(route.query.n)
  if (nParam.value && rawN !== undefined) {
    const value = Number(rawN)
    if (Number.isInteger(value) && nOptions.value.includes(value)) n.value = value
    else problems.push(`时间窗应为 ${nOptions.value.join(' 或 ')}`)
  }

  const rawThreshold = queryValue(route.query.threshold)
  if (thresholdParam.value && rawThreshold !== undefined) {
    const value = Number(rawThreshold)
    const min = thresholdParam.value.min ?? 10
    const max = thresholdParam.value.max ?? 30
    if (Number.isFinite(value) && value >= min && value <= max) threshold.value = value
    else problems.push(`回撤阈值应为 ${min}–${max}%`)
  }

  const rawK = queryValue(route.query.k)
  if (kParam.value && rawK !== undefined) {
    const value = Number(rawK)
    if (kOptions.value.includes(value)) k.value = value
    else problems.push(`量比下限应为 ${kOptions.value.join('、')}`)
  }

  const rawPct = queryValue(route.query.pct)
  if (pctParam.value && rawPct !== undefined) {
    const value = Number(rawPct)
    if (pctOptions.value.includes(value)) pct.value = value
    else problems.push(`分位应为 ${pctOptions.value.join(' 或 ')}%`)
  }

  if (problems.length) {
    paramError.value = problems.join(separator)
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
  }
}

function stateQuery() {
  const query = { preset: presetId.value }
  if (nParam.value) query.n = String(n.value)
  if (thresholdParam.value) query.threshold = String(threshold.value)
  if (kParam.value) query.k = String(k.value)
  if (pctParam.value) query.pct = String(pct.value)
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

async function loadPresets() {
  loadingPresets.value = true
  try {
    const data = await fetchScreenings()
    if (!data.items?.length) throw new Error('筛选方案为空')
    presets.value = data.items
    if (!data.items.some((item) => item.id === presetId.value)) {
      const fallback = data.items.find((item) => item.id === 'trend') || data.items[0]
      presetId.value = fallback.id
      applyPresetDefaults(fallback)
    }
    return true
  } catch (err) {
    error.value = err.message
    presets.value = []
    return false
  } finally {
    loadingPresets.value = false
  }
}

function applyPresetDefaults(preset) {
  n.value = preset.defaults?.n ?? preset.params?.find((param) => param.name === 'n')?.default ?? 60
  threshold.value =
    preset.defaults?.threshold ??
    preset.params?.find((param) => param.name === 'threshold')?.default ??
    15
  k.value = preset.defaults?.k ?? preset.params?.find((param) => param.name === 'k')?.default ?? 2.5
  pct.value = preset.defaults?.pct ?? preset.params?.find((param) => param.name === 'pct')?.default ?? 20
}

async function refresh() {
  if (await loadPresets()) await run()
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
  if (nParam.value) params.n = n.value
  if (thresholdParam.value) params.threshold = threshold.value
  if (kParam.value) params.k = k.value
  if (pctParam.value) params.pct = pct.value
  try {
    result.value = await runScreening(presetId.value, params)
    resetSort()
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
  addNotice.value = ''
  addError.value = ''
  applyPresetDefaults(preset)
  await run()
}

async function useShortWindow() {
  n.value = 20
  await run()
}

async function useLooseThreshold() {
  threshold.value = thresholdOptions.value[0] ?? 10
  await run()
}

async function useLooseK() {
  k.value = kOptions.value[0] ?? 2
  await run()
}

async function useLoosePct() {
  pct.value = pctOptions.value.at(-1) ?? 30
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

async function initialize() {
  const [, presetsLoaded] = await Promise.all([loadWatchlist(), loadPresets()])
  if (!presetsLoaded) return
  const valid = applyQueryState()
  urlReady = true
  if (!valid) return
  syncUrl()
  await run()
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

    <div class="mb-2 flex flex-wrap gap-2 border-b pb-3">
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
    </div>
    <p class="mb-4 text-sm text-muted-foreground">{{ currentPreset.description }}</p>
    <p
      v-if="presetId === 'volume'"
      class="mb-4 rounded-lg border border-warning/40 bg-warning-soft px-3 py-2 text-xs text-warning"
    >
      这是关注度雷达，不代表看多。
    </p>
    <p
      v-else-if="presetId === 'value'"
      class="mb-4 rounded-lg border border-warning/40 bg-warning-soft px-3 py-2 text-xs text-warning"
    >
      无行业分类，结果可能偏向金融/地产/建筑。
    </p>

    <Card class="mb-4">
      <CardContent class="flex flex-wrap items-end gap-4 p-5">
        <div v-if="nParam">
          <label for="screen-n" class="mb-1 block text-xs text-muted-foreground">时间窗（交易日）</label>
          <select
            id="screen-n"
            v-model.number="n"
            :disabled="loading"
            class="h-10 min-w-[120px] rounded-lg border border-input bg-background px-2 text-sm disabled:opacity-60"
          >
            <option v-for="option in nOptions" :key="option" :value="option">{{ option }} 日</option>
          </select>
        </div>
        <div v-if="thresholdParam">
          <label for="screen-threshold" class="mb-1 block text-xs text-muted-foreground">
            {{ thresholdParam.label || '回撤阈值' }}
          </label>
          <select
            id="screen-threshold"
            v-model.number="threshold"
            :disabled="loading"
            class="h-10 min-w-[120px] rounded-lg border border-input bg-background px-2 text-sm disabled:opacity-60"
          >
            <option v-for="option in thresholdOptions" :key="option" :value="option">{{ option }}%</option>
          </select>
        </div>
        <div v-if="kParam">
          <label for="screen-k" class="mb-1 block text-xs text-muted-foreground">
            {{ kParam.label || '量比下限' }}
          </label>
          <select
            id="screen-k"
            v-model.number="k"
            :disabled="loading"
            class="h-10 min-w-[120px] rounded-lg border border-input bg-background px-2 text-sm disabled:opacity-60"
          >
            <option v-for="option in kOptions" :key="option" :value="option">{{ option }} 倍</option>
          </select>
        </div>
        <div v-if="pctParam">
          <label for="screen-pct" class="mb-1 block text-xs text-muted-foreground">
            {{ pctParam.label || '分位' }}
          </label>
          <select
            id="screen-pct"
            v-model.number="pct"
            :disabled="loading"
            class="h-10 min-w-[120px] rounded-lg border border-input bg-background px-2 text-sm disabled:opacity-60"
          >
            <option v-for="option in pctOptions" :key="option" :value="option">前 {{ option }}%</option>
          </select>
        </div>
        <Button :disabled="!canRun" @click="run">
          <Loader2 v-if="loading" class="h-4 w-4 animate-spin" />
          {{ loading ? '筛选中…' : '开始筛选' }}
        </Button>
        <p class="text-xs text-muted-foreground">{{ rankingText }}；最多展示 100 只</p>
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
          v-if="presetId === 'volume' && k > (kOptions[0] ?? 2)"
          variant="outline"
          size="sm"
          class="mt-4"
          @click="useLooseK"
        >
          改用 {{ kOptions[0] }} 倍量比
        </Button>
        <Button
          v-else-if="presetId === 'oversold' && threshold > (thresholdOptions[0] ?? 10)"
          variant="outline"
          size="sm"
          class="mt-4"
          @click="useLooseThreshold"
        >
          改用 {{ thresholdOptions[0] }}% 回撤阈值
        </Button>
        <Button
          v-else-if="presetId === 'value' && pct < (pctOptions.at(-1) ?? 30)"
          variant="outline"
          size="sm"
          class="mt-4"
          @click="useLoosePct"
        >
          改用 {{ pctOptions.at(-1) }}% 分位
        </Button>
        <Button
          v-else-if="presetId === 'trend' && n !== 20"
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
        <table class="w-full min-w-[980px] text-sm">
          <thead class="sticky top-0 z-10 border-b bg-secondary text-xs text-muted-foreground">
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
              <th class="hidden px-4 py-2.5 text-right font-medium lg:table-cell">
                <button type="button" class="inline-flex items-center gap-1 hover:text-foreground" @click="toggleSort('amount')">
                  成交额 <span class="text-[10px]">{{ sortMark('amount') }}</span>
                </button>
              </th>
              <th class="hidden px-4 py-2.5 text-right font-medium lg:table-cell">
                <button type="button" class="inline-flex items-center gap-1 hover:text-foreground" @click="toggleSort('turn')">
                  换手率 <span class="text-[10px]">{{ sortMark('turn') }}</span>
                </button>
              </th>
              <th class="px-4 py-2.5 text-left font-medium">命中依据</th>
              <th class="hidden px-4 py-2.5 text-right font-medium lg:table-cell">数据日期</th>
              <th class="px-4 py-2.5 text-right font-medium">加入自选</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in sortedItems"
              :key="item.code"
              class="cursor-pointer border-b last:border-b-0 hover:bg-accent/40"
              @click="goDetail(item.code)"
            >
              <td class="px-4 py-3 font-mono text-xs text-primary">{{ item.code }}</td>
              <td class="px-4 py-3">{{ item.name || '—' }}</td>
              <td class="px-4 py-3 text-right font-mono">{{ formatPrice(item.close) }}</td>
              <td class="px-4 py-3 text-right font-mono" :class="quoteClass(item.pctChg)">
                {{ formatPercent(item.pctChg) }}
              </td>
              <td class="hidden px-4 py-3 text-right font-mono lg:table-cell">{{ formatAmount(item.amount) }}</td>
              <td class="hidden px-4 py-3 text-right font-mono lg:table-cell">{{ formatTurn(item.turn) }}</td>
              <td class="px-4 py-3 text-xs text-muted-foreground">{{ item.evidence }}</td>
              <td class="hidden px-4 py-3 text-right font-mono text-xs text-muted-foreground lg:table-cell">
                {{ result.tradeDate }}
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
  </AppShell>
</template>
