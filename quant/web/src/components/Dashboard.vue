<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { AccordionContent, AccordionHeader, AccordionItem, AccordionRoot, AccordionTrigger } from 'reka-ui'
import {
  Activity, ChevronDown, ChevronRight, CircleHelp, Database, Home, LifeBuoy, Menu,
  RefreshCw, Search, Settings2, Star, Upload,
} from 'lucide-vue-next'
import {
  addToWatchlist, commitIndustryImport, fetchAlerts, fetchDataStatus, fetchHealth,
  fetchWatchlist, previewIndustryImport, removeFromWatchlist, searchStocks, startIndexHistory,
} from '../api/client'
import { useActivePlans } from '../lib/plans'
import { cn } from '../lib/utils'
import AddPlanDialog from './AddPlanDialog.vue'
import Badge from './ui/Badge.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'
import CardContent from './ui/CardContent.vue'
import CardDescription from './ui/CardDescription.vue'
import CardHeader from './ui/CardHeader.vue'
import CardTitle from './ui/CardTitle.vue'
import Input from './ui/Input.vue'
import SideNav from './SideNav.vue'

const router = useRouter()

const sidebarCollapsed = ref(false)
const unreadAlerts = ref(0)

const health = ref(null)
const status = ref(null)
const error = ref('')
const loading = ref(false)

const watchlist = ref([])
const watchlistLoading = ref(false)
const watchlistError = ref('')
const keyword = ref('')
const searchResults = ref([])
const searching = ref(false)
const searched = ref(false)
const namesAvailable = ref(true)
const addingCode = ref('')
const { activePlans, loadActivePlans } = useActivePlans()
const planDialogOpen = ref(false)
const planTarget = ref(null)

// 指数加入后数据在后台补，清单里先只有代码。轮询到没有 pending 就停，不常驻定时器
let historyTimer = null
function pollHistory() {
  if (historyTimer) return
  historyTimer = setInterval(async () => {
    await loadWatchlist()
    if (!watchlist.value.some((item) => item.historyPending)) {
      clearInterval(historyTimer)
      historyTimer = null
    }
  }, 2000)
}

onBeforeUnmount(() => {
  if (historyTimer) clearInterval(historyTimer)
})

const healthRows = computed(() => [
  { label: '后端版本', value: health.value?.version },
  { label: '数据目录', value: health.value?.parquetDir, mono: true },
  { label: '原始数据目录', value: health.value?.rawDir, mono: true },
  { label: '时区', value: health.value?.timezone },
  { label: '服务器时间', value: health.value?.serverTime, mono: true },
])

const dateRange = computed(() => {
  const range = status.value?.dateRange
  if (!range?.start || !range?.end) return '—'
  return `${range.start} ~ ${range.end}`
})

const lastImport = computed(() => {
  const run = status.value?.lastImport
  if (!run) return null
  return {
    time: run.ranAt,
    status: run.status === 'ok' ? '成功' : '失败',
    ok: run.status === 'ok',
    rows: run.rows,
    days: (run.tradeDates || []).length,
    message: (run.warnings || []).join('；'),
  }
})

const missingDates = computed(() => status.value?.missingDates || [])

// --- 行业分类上传（04 号票）-----------------------------------------------
// 上传 -> 预览 -> 确认三步都在这一个分区里完成：预览不写库，取消/关掉不留副作用
const MAX_UPLOAD_BYTES = 5 * 1024 * 1024
const fileInput = ref(null)
const importBusy = ref(false)
const importError = ref('')
const importNotice = ref('')
// 后端 ImportResult 原样保存：result=ok 时渲染 preview，result=failed 时渲染 errors
const importResult = ref(null)
const pickedFile = ref(null)

const industry = computed(() => status.value?.industry ?? null)
const preview = computed(() => (importResult.value?.result === 'ok' ? importResult.value.preview : null))
const importErrors = computed(() =>
  importResult.value?.result === 'failed' ? importResult.value.errors || [] : []
)
const coverageDelta = computed(() => {
  const delta = preview.value?.coverageDelta
  if (delta === null || delta === undefined) return ''
  if (delta === 0) return '（与上次相同）'
  return delta > 0 ? `（+${delta}）` : `（${delta}）`
})

function openFilePicker() {
  fileInput.value?.click()
}

async function onFilePicked(event) {
  const file = event.target.files?.[0]
  // 清掉 value，才能再选同一个文件（重新预览）
  event.target.value = ''
  if (!file) return

  importError.value = ''
  importNotice.value = ''
  importResult.value = null
  if (!file.name.toLowerCase().endsWith('.xlsx')) {
    importError.value = '只支持 .xlsx 工作簿；.xls 请先在 Excel 里另存为 .xlsx 再上传'
    return
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    importError.value = `文件 ${(file.size / 1024 / 1024).toFixed(1)} MB，超过 5 MB 上限，请确认没有选到别的表格`
    return
  }

  pickedFile.value = file
  importBusy.value = true
  try {
    importResult.value = await previewIndustryImport(file)
  } catch (err) {
    pickedFile.value = null
    importError.value = err.message
  } finally {
    importBusy.value = false
  }
}

async function confirmImport() {
  if (!pickedFile.value || importBusy.value) return
  importBusy.value = true
  importError.value = ''
  try {
    const result = await commitIndustryImport(pickedFile.value)
    if (result.result !== 'ok') {
      // 结构问题在确认时才暴露（文件在预览后被改过）：照旧逐条列出来，不假装成功
      importResult.value = result
      return
    }
    importResult.value = null
    pickedFile.value = null
    importNotice.value = result.duplicate
      ? '这份文件与库内快照相同，没有重复写入'
      : `已导入 ${result.preview?.writtenRows ?? 0} 只归属`
    await refreshStatus()
  } catch (err) {
    importError.value = err.message
  } finally {
    importBusy.value = false
  }
}

function cancelImport() {
  importResult.value = null
  pickedFile.value = null
  importError.value = ''
  importNotice.value = ''
}

/** 导入成功后只重取状态：分类导入时间与覆盖数就地更新，不刷新整页。 */
async function refreshStatus() {
  try {
    status.value = await fetchDataStatus()
  } catch (err) {
    importError.value = `状态刷新失败：${err.message}`
  }
}

function levelSummary(counts) {
  if (!counts) return ''
  return `一级 ${counts.sw1 ?? 0} · 二级 ${counts.sw2 ?? 0} · 三级 ${counts.sw3 ?? 0}`
}

const stats = computed(() => [
  { label: '已归档行数', value: status.value ? status.value.totalRows.toLocaleString() : '—', icon: Database },
  { label: '自选标的', value: String(watchlist.value.length), icon: Star },
  { label: '日期范围', value: dateRange.value, icon: Activity, wide: true },
])

async function load() {
  loading.value = true
  error.value = ''
  const [healthResult, statusResult] = await Promise.allSettled([fetchHealth(), fetchDataStatus()])

  if (healthResult.status === 'fulfilled') {
    health.value = healthResult.value
  } else {
    health.value = null
    error.value = healthResult.reason.message
  }

  if (statusResult.status === 'fulfilled') {
    status.value = statusResult.value
  } else {
    status.value = null
    if (!error.value) error.value = statusResult.reason.message
  }

  loading.value = false
}

async function loadWatchlist() {
  watchlistLoading.value = true
  watchlistError.value = ''
  try {
    const data = await fetchWatchlist()
    watchlist.value = data.items
  } catch (err) {
    watchlist.value = []
    watchlistError.value = err.message
  } finally {
    watchlistLoading.value = false
  }
}

async function runSearch() {
  const query = keyword.value.trim()
  if (!query) {
    searchResults.value = []
    searched.value = false
    return
  }
  searching.value = true
  searched.value = false
  watchlistError.value = ''
  try {
    const data = await searchStocks(query)
    searchResults.value = data.items
    namesAvailable.value = data.namesAvailable
    searched.value = true
  } catch (err) {
    searchResults.value = []
    watchlistError.value = err.message
  } finally {
    searching.value = false
  }
}

async function addStock(code) {
  // 一次只加一个：指数加入后会触发后台回补，同一时刻只该有一路在跟数据源说话
  if (addingCode.value) return
  addingCode.value = code
  watchlistError.value = ''
  try {
    const data = await addToWatchlist(code)
    searchResults.value = searchResults.value.filter((item) => item.code !== code)
    await loadWatchlist()
    if (data.item?.historyPending) pollHistory()
  } catch (err) {
    watchlistError.value = err.message
  } finally {
    addingCode.value = ''
  }
}

function openPlanDialog(item) {
  if (item.kind === 'index' || activePlans.value.has(item.code)) return
  planTarget.value = { code: item.code, name: item.name || '' }
  planDialogOpen.value = true
}

function onPlanCreated(plan) {
  router.push(`/plans/${plan.id}`)
}

async function resyncIndex(code) {
  watchlistError.value = ''
  try {
    await startIndexHistory(code)
    await loadWatchlist()
    pollHistory()
  } catch (err) {
    watchlistError.value = err.message
  }
}

async function removeStock(code) {
  watchlistError.value = ''
  try {
    await removeFromWatchlist(code)
    await loadWatchlist()
  } catch (err) {
    watchlistError.value = err.message
  }
}

function priceText(value) {
  return value == null ? '—' : value.toFixed(2)
}

function quoteText(item) {
  if (item.pctChg == null) return '—'
  return `${item.pctChg > 0 ? '+' : ''}${item.pctChg.toFixed(2)}%`
}

function quoteClass(item) {
  if (item.suspended || item.pctChg == null || item.pctChg === 0) return 'text-flat'
  return item.pctChg > 0 ? 'text-up' : 'text-down'
}

async function loadUnread() {
  try {
    const data = await fetchAlerts({ pageSize: 1, read: false })
    unreadAlerts.value = data.unreadCount
  } catch {
    unreadAlerts.value = 0
  }
}

onMounted(() => {
  load()
  loadWatchlist()
  loadUnread()
  loadActivePlans()
})
</script>

<template>
  <div class="min-h-screen bg-secondary/40">
    <SideNav v-model:collapsed="sidebarCollapsed" :unread="unreadAlerts" />

    <div :class="cn('transition-all duration-200', sidebarCollapsed ? 'pl-[68px]' : 'pl-[228px]')">
      <header class="sticky top-0 z-20 flex h-14 items-center justify-between border-b bg-background/90 px-6 backdrop-blur">
        <div class="flex items-center gap-2 text-sm">
          <Menu class="h-4 w-4 text-muted-foreground md:hidden" />
          <span class="text-muted-foreground">工作区</span>
          <ChevronRight class="h-3.5 w-3.5 text-muted-foreground" />
          <span class="font-medium">控制台</span>
        </div>
        <div class="flex items-center gap-3">
          <div class="hidden items-center gap-2 rounded-lg border bg-background px-3 py-1.5 text-xs text-muted-foreground shadow-sm sm:flex">
            <Search class="h-3.5 w-3.5" />
            <span>搜索</span>
            <kbd class="rounded border bg-secondary px-1.5 py-0.5 font-mono text-[10px]">⌘ K</kbd>
          </div>
          <button class="hidden items-center gap-1 text-xs text-muted-foreground transition-colors hover:text-foreground sm:flex">
            简体中文 <ChevronDown class="h-3 w-3" />
          </button>
          <button class="grid h-8 w-8 place-items-center rounded-lg border text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground" title="帮助">
            <CircleHelp class="h-4 w-4" />
          </button>
          <span class="grid h-8 w-8 place-items-center rounded-full bg-accent text-xs font-semibold text-accent-foreground">Q</span>
        </div>
      </header>

      <main class="mx-auto max-w-[1100px] px-6 py-8">
        <div class="mb-7 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 class="text-2xl font-semibold tracking-tight">我的工作台</h1>
            <p class="mt-1 text-sm text-muted-foreground">只读行情，不接交易 · 数据更新后即可查看</p>
          </div>
          <Button variant="outline" size="sm" :disabled="loading" @click="load">
            <RefreshCw class="h-3.5 w-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
          </Button>
        </div>

        <div class="mb-8 grid gap-3 sm:grid-cols-3">
          <Card v-for="stat in stats" :key="stat.label" :class="stat.wide ? 'sm:col-span-1' : ''">
            <CardContent class="flex items-center gap-4 p-5">
              <div class="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-accent text-accent-foreground">
                <component :is="stat.icon" class="h-4 w-4" />
              </div>
              <div class="min-w-0">
                <p class="text-xs text-muted-foreground">{{ stat.label }}</p>
                <p class="mt-0.5 truncate font-mono text-lg font-semibold">{{ stat.value }}</p>
              </div>
            </CardContent>
          </Card>
        </div>

        <p v-if="error" class="mb-5 rounded-lg border border-destructive bg-background px-4 py-3 text-sm text-destructive">{{ error }}</p>

        <section id="health" class="mb-6 scroll-mt-20">
          <div class="mb-3 flex items-center justify-between">
            <h2 class="text-base font-semibold">服务状态</h2>
            <Badge :variant="health ? 'success' : 'outline'">
              <span class="mr-1.5 h-1.5 w-1.5 rounded-full" :class="health ? 'bg-down' : 'bg-flat'" />
              {{ loading ? '检测中…' : health ? '在线' : '离线' }}
            </Badge>
          </div>
          <Card>
            <CardContent class="divide-y p-0">
              <div v-for="row in healthRows" :key="row.label" class="flex flex-wrap gap-4 px-5 py-3">
                <span class="w-28 shrink-0 text-sm text-muted-foreground">{{ row.label }}</span>
                <span class="flex-1 break-all text-sm" :class="row.mono ? 'font-mono text-xs' : ''">{{ row.value ?? '—' }}</span>
              </div>
            </CardContent>
          </Card>
        </section>

        <section id="watchlist" class="mb-6 scroll-mt-20">
          <div class="mb-3 flex items-center justify-between">
            <h2 class="text-base font-semibold">自选</h2>
            <span class="text-xs text-muted-foreground">{{ watchlist.length }} 个标的</span>
          </div>
          <Card>
            <CardContent class="p-5">
              <form class="flex gap-2" @submit.prevent="runSearch">
                <Input v-model="keyword" type="search" placeholder="输入代码或名称，如 600519 / 茅台 / 沪深300" aria-label="搜索标的" />
                <Button type="submit" :disabled="searching || !keyword.trim()">{{ searching ? '搜索中…' : '搜索' }}</Button>
              </form>

              <p v-if="!namesAvailable" class="mt-3 text-xs text-warning">名称字典暂不可用，只能按代码搜索。</p>

              <ul v-if="searchResults.length" class="mt-3 divide-y overflow-hidden rounded-lg border">
                <li v-for="item in searchResults" :key="item.code" class="flex items-center gap-3 px-3 py-2.5">
                  <span class="w-24 font-mono text-xs text-muted-foreground">{{ item.code }}</span>
                  <span class="flex-1 text-sm">
                    {{ item.name || '—' }}
                    <Badge v-if="item.kind === 'index'" variant="secondary" class="ml-1.5 align-middle">指数</Badge>
                  </span>
                  <Button variant="outline" size="sm" :disabled="!!addingCode" @click="addStock(item.code)">
                    {{ addingCode === item.code ? '加入中…' : '加入' }}
                  </Button>
                </li>
              </ul>
              <p v-else-if="searched && !searching" class="mt-3 text-sm text-muted-foreground">没有匹配的标的。</p>

              <div v-if="watchlist.length" class="mt-5 overflow-x-auto rounded-lg border">
                <div class="grid min-w-[760px] grid-cols-[110px_1fr_110px_100px_100px_100px_64px] gap-2 border-b bg-secondary/50 px-3 py-2.5 text-xs text-muted-foreground">
                  <span>代码</span><span>名称</span><span>最新交易日</span>
                  <span class="text-right">收盘价</span><span class="text-right">涨跌幅</span><span></span><span></span>
                </div>
                <div
                  v-for="item in watchlist"
                  :key="item.code"
                  class="grid min-w-[760px] grid-cols-[110px_1fr_110px_100px_100px_100px_64px] items-center gap-2 border-b px-3 py-2.5 text-sm last:border-b-0"
                >
                  <button class="text-left font-mono text-xs text-primary hover:underline" @click="router.push(`/stocks/${item.code}`)">{{ item.code }}</button>
                  <button class="flex items-center gap-1.5 truncate text-left hover:underline" @click="router.push(`/stocks/${item.code}`)">
                    <span class="truncate">{{ item.name || '—' }}</span>
                    <Badge v-if="item.kind === 'index'" variant="secondary" class="shrink-0">指数</Badge>
                  </button>
                  <span class="font-mono text-xs text-muted-foreground" :title="item.historyError || ''">
                    <template v-if="item.historyPending">回补中…</template>
                    <template v-else-if="!item.date && item.kind === 'index'">
                      <button class="text-primary hover:underline" @click="resyncIndex(item.code)">补数据</button>
                    </template>
                    <template v-else>{{ item.date || '—' }}</template>
                  </span>
                  <span class="text-right font-mono">{{ priceText(item.close) }}</span>
                  <span class="text-right font-mono font-medium" :class="quoteClass(item)">
                    {{ item.suspended ? '停牌' : quoteText(item) }}
                  </span>
                  <Button
                    variant="outline"
                    size="sm"
                    class="h-7 px-2 text-xs"
                    :disabled="item.kind === 'index' || activePlans.has(item.code)"
                    :title="item.kind === 'index' ? '指数不支持交易计划' : activePlans.has(item.code) ? '该标的已有未结束计划' : ''"
                    @click="openPlanDialog(item)"
                  >
                    {{ activePlans.has(item.code) ? '已有计划' : '加入计划' }}
                  </Button>
                  <Button variant="ghost" size="sm" class="h-7 px-2 text-xs text-muted-foreground hover:text-destructive" @click="removeStock(item.code)">移除</Button>
                </div>
              </div>
              <p v-else-if="!watchlistLoading" class="mt-4 rounded-lg bg-secondary/50 px-4 py-3 text-sm text-muted-foreground">
                还没有自选标的。用上方搜索按代码或名称添加，例如 <code class="font-mono">600519</code> 或 <code class="font-mono">茅台</code>。
              </p>

              <p v-if="watchlistError" class="mt-3 rounded-lg border border-destructive bg-background px-4 py-3 text-sm text-destructive">{{ watchlistError }}</p>
            </CardContent>
          </Card>
        </section>

        <section id="data-status" class="mb-6 scroll-mt-20">
          <div class="mb-3 flex items-center justify-between">
            <h2 class="text-base font-semibold">数据状态</h2>
            <span class="text-xs text-muted-foreground">最近导入：{{ lastImport?.time || '—' }}</span>
          </div>
          <Card>
            <CardContent class="divide-y p-0">
              <div class="flex flex-wrap gap-4 px-5 py-3">
                <span class="w-28 shrink-0 text-sm text-muted-foreground">总行数</span>
                <span class="flex-1 font-mono text-sm">{{ status ? status.totalRows.toLocaleString() : '—' }}</span>
              </div>
              <div class="flex flex-wrap gap-4 px-5 py-3">
                <span class="w-28 shrink-0 text-sm text-muted-foreground">日期范围</span>
                <span class="flex-1 font-mono text-sm">{{ dateRange }}</span>
              </div>
              <div class="flex flex-wrap gap-4 px-5 py-3">
                <span class="w-28 shrink-0 text-sm text-muted-foreground">最近导入</span>
                <span class="flex-1 text-sm">
                  <template v-if="lastImport">
                    <span :class="lastImport.ok ? 'text-down' : 'text-up'">{{ lastImport.status }}</span>
                    · {{ lastImport.rows }} 行 · {{ lastImport.days }} 个交易日
                    <span class="ml-1 font-mono text-xs text-muted-foreground">{{ lastImport.time }}</span>
                  </template>
                  <span v-else class="text-muted-foreground">尚无导入记录</span>
                </span>
              </div>
              <div v-if="lastImport?.message" class="px-5 py-3 text-sm text-muted-foreground">{{ lastImport.message }}</div>
              <div class="flex flex-wrap gap-4 px-5 py-3">
                <span class="w-28 shrink-0 text-sm text-muted-foreground">缺失交易日</span>
                <span class="flex flex-1 flex-wrap items-center gap-1.5">
                  <template v-if="missingDates.length === 0"><span class="text-sm text-muted-foreground">无</span></template>
                  <template v-else>
                    <Badge v-for="day in missingDates.slice(0, 12)" :key="day" variant="secondary" class="font-mono">{{ day }}</Badge>
                    <span v-if="missingDates.length > 12" class="text-xs text-muted-foreground">还有 {{ missingDates.length - 12 }} 个</span>
                  </template>
                </span>
              </div>

              <div class="flex flex-wrap gap-4 px-5 py-3">
                <span class="w-28 shrink-0 text-sm text-muted-foreground">行业分类</span>
                <div class="flex-1 space-y-2">
                  <p class="text-sm">
                    <template v-if="industry">
                      导入于 <span class="font-mono">{{ String(industry.importedAt || '').slice(0, 10) }}</span>
                      · 覆盖 <span class="font-mono">{{ industry.coverage }}</span> 只
                    </template>
                    <span v-else class="text-muted-foreground">
                      尚未导入——温度页、筛选的「行业内」范围与日报的行业段都读这一份归属
                    </span>
                  </p>

                  <div class="flex flex-wrap items-center gap-2">
                    <input ref="fileInput" type="file" accept=".xlsx" class="hidden" @change="onFilePicked" />
                    <Button variant="outline" size="sm" :disabled="importBusy" @click="openFilePicker">
                      <Upload class="h-3.5 w-3.5" />
                      {{ importBusy ? '处理中…' : importResult ? '换一份文件' : '上传行业分类' }}
                    </Button>
                    <span class="text-xs text-muted-foreground">.xlsx，≤ 5 MB；先预览，确认后才写库</span>
                  </div>

                  <p v-if="importError" class="text-sm text-destructive">{{ importError }}</p>
                  <p v-if="importNotice" class="text-sm text-success">{{ importNotice }}</p>

                  <div v-if="preview" class="rounded-lg border p-3 text-sm">
                    <div class="flex flex-wrap items-baseline justify-between gap-2">
                      <span class="font-medium">{{ preview.fileName }}</span>
                      <span class="text-xs text-muted-foreground">
                        文件 {{ preview.fileRows }} 行 · 写入 {{ preview.writtenRows }} 只
                      </span>
                    </div>

                    <dl class="mt-2 grid grid-cols-2 gap-x-6 gap-y-1 text-xs sm:grid-cols-4">
                      <div>
                        <dt class="text-muted-foreground">新增</dt>
                        <dd class="font-mono">{{ preview.added }}</dd>
                      </div>
                      <div>
                        <dt class="text-muted-foreground">变更</dt>
                        <dd class="font-mono">{{ preview.changed }}</dd>
                      </div>
                      <div>
                        <dt class="text-muted-foreground">消失</dt>
                        <dd class="font-mono">{{ preview.removed }}</dd>
                      </div>
                      <div>
                        <dt class="text-muted-foreground">覆盖数</dt>
                        <dd class="font-mono">
                          {{ preview.coverage }}<span class="text-muted-foreground">{{ coverageDelta }}</span>
                        </dd>
                      </div>
                    </dl>

                    <p class="mt-2 text-xs text-muted-foreground">{{ levelSummary(preview.levelCounts) }}</p>

                    <ul v-if="preview.warnings.length" class="mt-2 space-y-1 text-xs text-warning">
                      <li v-for="(warning, index) in preview.warnings" :key="`w-${index}`">
                        [{{ warning.code }}] {{ warning.message }}
                        <span v-if="warning.location" class="text-muted-foreground">（{{ warning.location }}）</span>
                      </li>
                      <li v-if="preview.warningCount > preview.warnings.length" class="text-muted-foreground">
                        另有 {{ preview.warningCount - preview.warnings.length }} 条，见审计记录
                      </li>
                    </ul>

                    <div class="mt-3 flex items-center gap-2">
                      <Button size="sm" :disabled="importBusy" @click="confirmImport">
                        {{ importBusy ? '写入中…' : '确认导入' }}
                      </Button>
                      <Button variant="ghost" size="sm" :disabled="importBusy" @click="cancelImport">取消</Button>
                    </div>
                  </div>

                  <div v-if="importErrors.length" class="rounded-lg border border-destructive p-3 text-sm">
                    <p class="font-medium text-destructive">
                      这份工作簿有 {{ importResult.errorCount }} 处结构问题，整批未导入（旧快照仍在）
                    </p>
                    <ul class="mt-2 space-y-1 text-xs">
                      <li v-for="(issue, index) in importErrors" :key="`e-${index}`">
                        <span class="font-mono text-destructive">[{{ issue.code }}]</span> {{ issue.message }}
                        <span v-if="issue.location" class="text-muted-foreground">（{{ issue.location }}）</span>
                      </li>
                      <li v-if="importResult.errorCount > importErrors.length" class="text-muted-foreground">
                        另有 {{ importResult.errorCount - importErrors.length }} 条
                      </li>
                    </ul>
                    <Button variant="ghost" size="sm" class="mt-2" @click="cancelImport">关闭</Button>
                  </div>
                </div>
              </div>
            </CardContent>
          </Card>
          <p v-if="status && status.totalRows === 0" class="mt-3 rounded-lg bg-secondary/50 px-4 py-3 text-sm text-muted-foreground">
            尚无行情数据。把历史 CSV 按 <code class="font-mono">daily/YYYY-MM-DD.csv</code>、
            <code class="font-mono">factors/YYYY-MM-DD.csv</code> 放进原始数据目录后，运行
            <code class="font-mono">python -m app.import_history</code>。
          </p>
        </section>

        <Card class="mb-6">
          <CardHeader class="pb-3">
            <CardTitle>说明与帮助</CardTitle>
            <CardDescription>关于数据口径与平台边界</CardDescription>
          </CardHeader>
          <CardContent class="pt-0">
            <AccordionRoot type="single" collapsible>
              <AccordionItem value="scope" class="border-t">
                <AccordionHeader>
                  <AccordionTrigger class="flex w-full items-center justify-between py-4 text-left text-sm font-medium hover:no-underline">
                    平台边界 <ChevronDown class="h-4 w-4 shrink-0 text-muted-foreground transition-transform" />
                  </AccordionTrigger>
                </AccordionHeader>
                <AccordionContent class="pb-4 text-sm leading-6 text-muted-foreground">
                  本平台只读行情，不接交易，不输出投资建议。交易记录、持仓与收益统计属于另一个项目。
                </AccordionContent>
              </AccordionItem>
              <AccordionItem value="price" class="border-t">
                <AccordionHeader>
                  <AccordionTrigger class="flex w-full items-center justify-between py-4 text-left text-sm font-medium hover:no-underline">
                    复权口径 <ChevronDown class="h-4 w-4 shrink-0 text-muted-foreground transition-transform" />
                  </AccordionTrigger>
                </AccordionHeader>
                <AccordionContent class="pb-4 text-sm leading-6 text-muted-foreground">
                  存储只存不复权价与后复权因子；跨日比较一律用后复权价，避免除权当日跳空造成虚假信号。
                </AccordionContent>
              </AccordionItem>
              <AccordionItem value="alert" class="border-t">
                <AccordionHeader>
                  <AccordionTrigger class="flex w-full items-center justify-between py-4 text-left text-sm font-medium hover:no-underline">
                    预警与日报 <ChevronDown class="h-4 w-4 shrink-0 text-muted-foreground transition-transform" />
                  </AccordionTrigger>
                </AccordionHeader>
                <AccordionContent class="pb-4 text-sm leading-6 text-muted-foreground">
                  触发是从「不满足」变为「满足」的那一刻；连续满足只算一次触发。日报另外收录接近阈值的条目。
                </AccordionContent>
              </AccordionItem>
            </AccordionRoot>
          </CardContent>
        </Card>

        <footer class="flex flex-wrap items-center justify-between gap-3 border-t pt-6 text-xs text-muted-foreground">
          <span>Quant Platform · 本平台仅提供数据分析，不构成投资建议</span>
          <div class="flex items-center gap-4">
            <button class="flex items-center gap-1 hover:text-foreground" @click="router.push('/')"><Home class="h-3.5 w-3.5" /> 首页</button>
            <button class="flex items-center gap-1 hover:text-foreground"><LifeBuoy class="h-3.5 w-3.5" /> 帮助</button>
            <button class="flex items-center gap-1 hover:text-foreground" @click="router.push('/settings/notification')"><Settings2 class="h-3.5 w-3.5" /> 设置</button>
          </div>
        </footer>
      </main>
    </div>

    <AddPlanDialog
      :open="planDialogOpen"
      :code="planTarget?.code || ''"
      :name="planTarget?.name || ''"
      @close="planDialogOpen = false"
      @created="onPlanCreated"
    />
  </div>
</template>
