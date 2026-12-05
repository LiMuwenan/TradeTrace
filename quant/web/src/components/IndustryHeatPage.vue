<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ChevronRight, Flame, Loader2, RefreshCw } from 'lucide-vue-next'
import { fetchIndustries, fetchIndustryDetail } from '../api/client'
import { formatPercent, quoteInkTone } from '../lib/format'
import { cn } from '../lib/utils'
import AppShell from './AppShell.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'
import CardContent from './ui/CardContent.vue'

/**
 * 「行业温度」页：一张表看完一级 / 二级行业的当日、5 日、20 日冷热。
 *
 * 三个时间窗并排而不是分段控件：这一页最有价值的读法是窗口之间的分歧
 * （电子当日 −1.2% 而 20 日 +4.9%），分段会把它拆成两次点击加一次记忆。
 *
 * **一张表管两层**（决策票 04）：`/industry` 是 31 个一级行业，`/industry/:code` 是
 * 该一级下的二级清单。列、排序、空态、样本不足判定完全共用，只换行与面包屑——
 * 二级页不是第二个界面，因此也不会出现两套口径。
 *
 * 数据只有一条来源：`GET /api/v1/industries[/:code]`（`industry_heat` 的产出）。
 * 排序一律在前端做，且写进 URL——刷新与分享后顺序还在；默认（当日降序）不写进地址，
 * 地址保持干净。样本不足的行恒在末尾，不随升降序翻面。
 *
 * 颜色：涨幅格整格染色、数字用深一档的墨色保证对比度；上涨占比条按 50% 分界偏红/偏绿
 * （表达行业内部分歧，决策票 04 定的）；成交额占比刻意用中性灰条——它表达权重，不表达涨跌，
 * 染红会把「银行占比高」读成「银行在涨」。
 */
const COLUMNS = [
  { key: '1d', api: 'd1', label: '当日' },
  { key: '5d', api: 'd5', label: '5 日' },
  { key: '20d', api: 'd20', label: '20 日' },
]
const DEFAULT_SORT = '1d'
const DEFAULT_DIR = 'desc'
// |涨跌| 到 3.5% 封顶：再深的底色会把数字压到 AA 以下
const HEAT_FULL = 3.5

const route = useRoute()
const router = useRouter()
const data = ref(null)
const loading = ref(false)
const error = ref('')
const noMarketData = ref(false)
// 保留旧表时告诉用户「这是上次的数」，不把旧数当新数
const lastSuccess = ref('')

/** 地址里的二级代码；空串表示一级全景。 */
const code = computed(() => (route.params.code ? String(route.params.code) : ''))
const industry = computed(() => data.value?.industry ?? null)

const sort = computed(() =>
  COLUMNS.some((column) => column.key === route.query.sort) ? String(route.query.sort) : DEFAULT_SORT
)
const dir = computed(() => (route.query.dir === 'asc' ? 'asc' : 'desc'))
const isDefaultSort = computed(() => sort.value === DEFAULT_SORT && dir.value === DEFAULT_DIR)

const items = computed(() => data.value?.items ?? [])
const hasRows = computed(() => items.value.length > 0)
const classification = computed(() => data.value?.classification ?? null)
const notImported = computed(() => data.value !== null && classification.value === null)
const skeleton = computed(() => loading.value && !data.value && !noMarketData.value)
const showErrorBar = computed(() => Boolean(error.value) && (hasRows.value || !noMarketData.value))

const pageTitle = computed(() => (code.value && industry.value ? industry.value.name : '行业温度'))

const subtitle = computed(() => {
  if (notImported.value) return '行业分类尚未导入'
  if (!data.value) {
    return code.value ? '该一级行业下的二级行业' : '31 个一级行业 · 当日 / 5 日 / 20 日等权涨跌'
  }
  if (noMarketData.value && !hasRows.value) return '行业分类已就绪，当日行情未入库'
  const scope = code.value
    ? `${items.value.length} 个二级行业`
    : `${items.value.length} 个一级行业`
  return [
    scope,
    '当日 / 5 日 / 20 日',
    `数据日期 ${data.value.tradeDate}`,
    `分类导入于 ${dayOf(classification.value.importedAt)}`,
    `覆盖 ${classification.value.coverage} 只`,
  ].join(' · ')
})

const maxShare = computed(() =>
  Math.max(0, ...items.value.map((item) => (item.insufficient ? 0 : item.amountShare ?? 0)))
)

const sortedItems = computed(() => {
  const column = COLUMNS.find((item) => item.key === sort.value) ?? COLUMNS[0]
  const direction = dir.value === 'asc' ? 1 : -1
  return [...items.value].sort((left, right) => {
    const leftValue = left.insufficient ? null : left.pct[column.api]
    const rightValue = right.insufficient ? null : right.pct[column.api]
    // 没有数的行（样本不足，或该窗口端点缺失）恒在末尾，不随升/降序翻面
    if (leftValue === null && rightValue === null) return left.code.localeCompare(right.code)
    if (leftValue === null) return 1
    if (rightValue === null) return -1
    const compared = (leftValue - rightValue) * direction
    if (Math.abs(compared) > 1e-9) return compared
    // 同值按成交额降序、再按代码，顺序稳定不跳
    return (right.amountShare ?? 0) - (left.amountShare ?? 0) || left.code.localeCompare(right.code)
  })
})

function cellValue(item, column) {
  if (item.insufficient) return null
  return item.pct?.[column.api] ?? null
}

/** 格底染色：|涨跌| 越大越深，透明度 5% ~ 32%，保证格里的数字仍在 AA 之上。 */
function heatStyle(item, column) {
  const value = cellValue(item, column)
  if (value === null) return undefined
  const magnitude = Math.min(Math.abs(value) / HEAT_FULL, 1)
  const alpha = (0.05 + magnitude * 0.27).toFixed(3)
  const tone = value >= 0 ? '--up' : '--down'
  return { background: `hsl(var(${tone}) / ${alpha})` }
}

/** 上涨占比条：50% 以上偏红、以下偏绿（表达行业内部分歧，不是涨跌方向） */
function upBarStyle(item) {
  const tone = (item.upRatio ?? 0) >= 0.5 ? '--up' : '--down'
  return { width: upWidth(item), background: `hsl(var(${tone}) / 0.55)` }
}

function upWidth(item) {
  return `${Math.round((item.upRatio ?? 0) * 100)}%`
}

function shareWidth(item) {
  if (!maxShare.value) return '0%'
  return `${Math.min(100, Math.round(((item.amountShare ?? 0) / maxShare.value) * 100))}%`
}

/** 一级行点进二级：带上当前排序参数，下钻后顺序不变。 */
function detailTarget(item) {
  return { path: `/industry/${item.code}`, query: route.query }
}

/** 非法 sort/dir 回落默认并清参：地址里不留死链，也不报错（决策票 04 的 URL 规则）。 */
function sanitizeQuery() {
  const raw = route.query
  if (Object.keys(raw).length === 0) return
  const validSort = raw.sort === undefined || COLUMNS.some((column) => column.key === raw.sort)
  const validDir = raw.dir === undefined || raw.dir === 'asc' || raw.dir === 'desc'
  // 默认排序不写进地址：`?sort=1d&dir=desc` 这类等价写法一并清掉
  const redundant =
    (raw.sort === undefined || raw.sort === DEFAULT_SORT) &&
    (raw.dir === undefined || raw.dir === DEFAULT_DIR)
  if (!validSort || !validDir || redundant) {
    router.replace({ path: route.path, query: {} })
  }
}

function sortMark(key) {
  if (sort.value !== key) return '↕'
  return dir.value === 'asc' ? '↑' : '↓'
}

function ariaSort(key) {
  if (sort.value !== key) return 'none'
  return dir.value === 'asc' ? 'ascending' : 'descending'
}

function setSort(key) {
  const nextSort = key
  const nextDir = sort.value === key ? (dir.value === 'asc' ? 'desc' : 'asc') : DEFAULT_DIR
  const query = {}
  if (nextSort !== DEFAULT_SORT) query.sort = nextSort
  if (nextDir !== DEFAULT_DIR) query.dir = nextDir
  // 路径带上当前层级：二级页排序后仍在二级页
  router.replace({ path: route.path, query })
}

function resetSort() {
  router.replace({ path: route.path, query: {} })
}

function chartLabel() {
  const column = COLUMNS.find((item) => item.key === sort.value) ?? COLUMNS[0]
  return `排序：${column.label}${dir.value === 'asc' ? '升序' : '降序'}`
}

function dayOf(iso) {
  return iso ? String(iso).slice(0, 10) : '—'
}

function stamp() {
  const now = new Date()
  const pad = (value) => String(value).padStart(2, '0')
  return `${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}`
}

async function load() {
  loading.value = true
  error.value = ''
  const target = code.value
  try {
    data.value = target ? await fetchIndustryDetail(target) : await fetchIndustries()
    noMarketData.value = false
    lastSuccess.value = stamp()
  } catch (err) {
    if (target && err.status === 404) {
      // 拼错的代码、三级代码、或当日行情未入库：回落到一级全景并改写地址，不留死链。
      // 全景页会把真正的原因说出来（分类没导 / 行情没入库），比停在一张空表上清楚。
      data.value = null
      router.replace({ path: '/industry', query: route.query })
      return
    }
    // 失败保留上一次结果：只在从没拿到过数据时才落到空态卡片
    noMarketData.value = err.status === 404
    error.value = err.message
  } finally {
    loading.value = false
  }
}

// 前进/后退可能带回一个非法或等价的地址，进来就清掉；清完 query 为空，不会再触发
watch(() => route.query, sanitizeQuery)
// 一级 ↔ 二级、二级 ↔ 二级：地址变了就按新层级取数
watch(code, load)
onMounted(() => {
  sanitizeQuery()
  load()
})
</script>

<template>
  <AppShell>
    <div class="mb-3 flex flex-wrap items-end justify-between gap-3">
      <div>
        <nav v-if="code" class="mb-1 flex items-center gap-1 text-xs text-muted-foreground" aria-label="面包屑">
          <router-link to="/industry" class="hover:text-foreground hover:underline underline-offset-2">行业温度</router-link>
          <ChevronRight class="h-3 w-3" />
          <span class="text-foreground">{{ industry?.name || code }}</span>
        </nav>
        <h1 class="text-xl font-semibold tracking-tight">{{ pageTitle }}</h1>
        <p class="mt-1 text-sm text-muted-foreground">
          {{ subtitle }}
          <span v-if="showErrorBar && lastSuccess" class="ml-1 text-destructive">· 上次成功 {{ lastSuccess }}</span>
        </p>
      </div>
      <div class="flex items-center gap-2">
        <Button v-if="code" variant="outline" size="sm" @click="router.push('/industry')">
          返回一级
        </Button>
        <Button variant="outline" size="sm" :disabled="loading" @click="load">
          <RefreshCw :class="cn('h-3.5 w-3.5', loading && 'animate-spin')" /> 刷新
        </Button>
      </div>
    </div>

    <p
      v-if="showErrorBar"
      class="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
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
      <CardContent class="space-y-2 p-5">
        <div v-for="index in 7" :key="index" class="h-5 animate-pulse rounded bg-secondary" />
      </CardContent>
    </Card>

    <Card v-else-if="hasRows">
      <div class="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-1.5 text-xs text-muted-foreground">
        <span>{{ chartLabel() }} · 点击列头切换</span>
        <button
          v-if="!isDefaultSort"
          type="button"
          class="underline underline-offset-2 hover:text-foreground"
          @click="resetSort"
        >
          恢复默认排序（当日降序）
        </button>
      </div>

      <table class="w-full text-xs">
        <thead class="border-b bg-secondary text-[11px] text-muted-foreground">
          <tr>
            <th v-if="isDefaultSort" class="w-9 px-2 py-1.5 text-right font-medium" title="按当日涨幅排序的名次">#</th>
            <th class="px-2.5 py-1.5 text-left font-medium">
              行业 <span v-if="code" class="ml-0.5 text-[10px] font-normal opacity-70">二级</span>
            </th>
            <th
              v-for="column in COLUMNS"
              :key="column.key"
              class="w-[96px] px-2 py-1.5 text-right font-medium"
              :aria-sort="ariaSort(column.key)"
            >
              <button
                type="button"
                class="inline-flex items-center gap-1 hover:text-foreground"
                :title="`按${column.label}排序`"
                @click="setSort(column.key)"
              >
                {{ column.label }} <span class="text-[10px] opacity-70">{{ sortMark(column.key) }}</span>
              </button>
            </th>
            <th class="w-[132px] px-2 py-1.5 text-right font-medium">上涨占比</th>
            <th class="w-[150px] px-2 py-1.5 text-right font-medium">成交额占比</th>
            <th class="w-[52px] px-2 py-1.5 text-right font-medium" title="有效样本：剔除 ST、停牌、成交额 0、库内 K 线不足 60 根">
              样本
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(item, index) in sortedItems" :key="item.code" class="h-[21px] border-b last:border-0 hover:bg-accent/40">
            <td v-if="isDefaultSort" class="px-2 py-0 text-right font-mono text-[11px] text-muted-foreground">
              {{ index + 1 }}
            </td>
            <td class="px-2.5 py-0">
              <span class="flex items-baseline gap-1.5">
                <router-link
                  v-if="!code"
                  :to="detailTarget(item)"
                  class="text-[13px] font-medium leading-[21px] hover:text-primary hover:underline underline-offset-2"
                  :title="`查看${item.name}下的二级行业`"
                >{{ item.name }}</router-link>
                <span v-else class="text-[13px] font-medium leading-[21px]">{{ item.name }}</span>
                <span class="font-mono text-[10px] text-muted-foreground">{{ item.code }}</span>
              </span>
            </td>
            <td
              v-for="column in COLUMNS"
              :key="column.key"
              class="px-2 py-0 text-right"
              :style="heatStyle(item, column)"
            >
              <span
                v-if="item.insufficient && column.key === '1d'"
                class="inline-flex items-center rounded border border-border px-1 text-[10px] leading-4 text-muted-foreground"
                :title="`有效样本仅 ${item.sampleCount} 只，不输出涨跌幅`"
              >样本不足</span>
              <span
                v-else
                class="font-mono text-[12px] font-medium"
                :class="quoteInkTone(cellValue(item, column))"
              >{{ formatPercent(cellValue(item, column)) }}</span>
            </td>
            <td class="px-2 py-0 text-right" :title="`上涨 ${item.upCount} / 有效样本 ${item.sampleCount}`">
              <span v-if="item.insufficient" class="text-muted-foreground">—</span>
              <span v-else class="flex items-center justify-end gap-1.5">
                <span class="relative h-1 w-12 overflow-hidden rounded-sm bg-secondary">
                  <i class="absolute inset-y-0 left-0 rounded-sm" :style="upBarStyle(item)" />
                </span>
                <span class="font-mono text-[11px] tabular-nums text-foreground/80">{{ Math.round((item.upRatio ?? 0) * 100) }}%</span>
              </span>
            </td>
            <td class="px-2 py-0 text-right">
              <span v-if="item.insufficient" class="text-muted-foreground">—</span>
              <span v-else class="flex items-center justify-end gap-1.5">
                <span class="relative h-1 w-14 overflow-hidden rounded-sm bg-secondary">
                  <i class="absolute inset-y-0 left-0 rounded-sm" :style="{ width: shareWidth(item), background: 'hsl(var(--weight))' }" />
                </span>
                <span class="w-10 font-mono text-[11px] tabular-nums text-foreground/80">
                  {{ (item.amountShare ?? 0).toFixed(2) }}%
                </span>
              </span>
            </td>
            <td class="px-2 py-0 text-right font-mono text-[11px] text-muted-foreground">{{ item.sampleCount }}</td>
          </tr>
        </tbody>
      </table>
    </Card>

    <Card v-else-if="noMarketData">
      <CardContent class="px-6 py-12 text-center">
        <p class="text-sm font-medium">当日行情尚未入库</p>
        <p class="mt-1 text-sm text-muted-foreground">行业分类已就绪，但库里还没有可用的交易日行情，先补行情再回来看。</p>
        <router-link to="/pipeline" class="mt-4 inline-block text-sm text-primary hover:underline">
          去运行记录 →
        </router-link>
      </CardContent>
    </Card>

    <Card v-else-if="notImported">
      <CardContent class="px-6 py-12 text-center">
        <Flame class="mx-auto h-8 w-8 text-muted-foreground" />
        <p class="mt-3 text-sm font-medium">行业分类尚未导入</p>
        <p class="mt-1 text-sm text-muted-foreground">
          分类是手动导入的：导入一次之后，温度页、筛选的行业内范围与日报的行业段都用同一份归属。
        </p>
        <router-link to="/dashboard#data-status" class="mt-4 inline-block text-sm text-primary hover:underline">
          去数据导入 →
        </router-link>
      </CardContent>
    </Card>

    <Card v-else-if="code && industry">
      <CardContent class="px-6 py-12 text-center">
        <p class="text-sm font-medium">该一级行业下没有二级行业</p>
        <p class="mt-1 text-sm text-muted-foreground">
          当前这份分类里「{{ industry.name }}」没有下级，可能是工作簿里这一层被裁掉了。
        </p>
        <router-link to="/industry" class="mt-4 inline-block text-sm text-primary hover:underline">
          返回一级全景 →
        </router-link>
      </CardContent>
    </Card>

    <Card v-else-if="error">
      <CardContent class="px-6 py-12 text-center">
        <p class="text-sm font-medium">行业温度没有加载出来</p>
        <p class="mt-1 text-sm text-muted-foreground">后端暂时没返回数据，稍后再试。</p>
        <Button variant="outline" size="sm" class="mt-4" @click="load">重试</Button>
      </CardContent>
    </Card>

    <p v-if="loading && data" class="mt-3 flex items-center gap-1.5 text-xs text-muted-foreground">
      <Loader2 class="h-3.5 w-3.5 animate-spin" /> 刷新中
    </p>

    <p class="mt-3 rounded-lg bg-secondary/50 px-3 py-2 text-[11px] leading-5 text-muted-foreground">
      等权平均 · 后复权自算 · 剔除 ST / 停牌 / 成交额 0 / 库内 K 线不足 60 根 · 有效样本少于 5 只的行业不出数字 ·
      区间两端各需一次有效交易 · 行业归属按当前快照回溯 · 不构成投资建议
    </p>
  </AppShell>
</template>
