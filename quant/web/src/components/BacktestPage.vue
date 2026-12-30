<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  History,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
} from 'lucide-vue-next'
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import {
  fetchBacktest,
  fetchBacktestOrders,
  fetchBacktests,
  fetchIndices,
  fetchStrategies,
  fetchStrategyVersion,
  submitBacktest,
} from '../api/client'
import {
  BACKTEST_DISCLAIMER,
  DEFAULT_PARAM_FORM,
  EQUAL_WEIGHT_BENCHMARK,
  ORDER_STATUS_TABS,
  PARAM_FIELDS,
  SEGMENTS,
  benchmarkLabel,
  buildParamsPayload,
  dateRangeProblem,
  describeConfig,
  formatDateTime,
  formatDays,
  formatDrawdown,
  formatElapsed,
  formatInteger,
  formatMoney,
  formatPct,
  formatRatio,
  formatShares,
  formatSignedPct,
  formatWeight,
  formValuesFromDetail,
  orderStatusOf,
  paramFieldProblem,
  reasonLabel,
  runStatusOf,
} from '../lib/backtest'
import { formatPrice, quoteClass } from '../lib/format'
import { cn } from '../lib/utils'
import AppShell from './AppShell.vue'
import Badge from './ui/Badge.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'
import CardContent from './ui/CardContent.vue'
import CardHeader from './ui/CardHeader.vue'
import CardTitle from './ui/CardTitle.vue'
import Input from './ui/Input.vue'

echarts.use([LineChart, GridComponent, TooltipComponent, LegendComponent, CanvasRenderer])

const LIST_PAGE_SIZE = 10
const ORDER_PAGE_SIZE = 20
const POLL_INTERVAL_MS = 1500
const CHART_HEIGHT = 360
const BENCHMARK_DEFAULT = 'sh.000300'

// ---------------------------------------------------------------------------
// 表单状态
// ---------------------------------------------------------------------------

const form = reactive({
  versionId: null,
  startDate: '2016-01-01',
  endDate: '',
  benchmark: BENCHMARK_DEFAULT,
  includeGross: false,
  ...DEFAULT_PARAM_FORM,
})
const advancedOpen = ref(false)
const attempted = ref(false)
const submitting = ref(false)
const formError = ref('')
const refillNotice = ref('')

const strategies = ref([])
const strategyError = ref('')
const versionDetail = ref(null)
const versionLoading = ref(false)
const versionDetailError = ref('')

const indices = ref([])
const benchmarkCatalogError = ref(false)

let disposed = false

const versionOptions = computed(() =>
  strategies.value.flatMap((strategy) =>
    (strategy.versions || []).map((version) => ({
      value: version.id,
      label: `${strategy.name} · v${version.versionNo}`,
    }))
  )
)

const versionLabelMap = computed(() => {
  const map = new Map()
  for (const strategy of strategies.value) {
    for (const version of strategy.versions || []) {
      map.set(version.id, `${strategy.name} · v${version.versionNo}`)
    }
  }
  return map
})

const indexOptions = computed(() => {
  const items = indices.value.length ? indices.value : [{ code: BENCHMARK_DEFAULT, name: '沪深300' }]
  const ordered = [...items].sort((left, right) => {
    if (left.code === BENCHMARK_DEFAULT) return -1
    if (right.code === BENCHMARK_DEFAULT) return 1
    return 0
  })
  return [
    ...ordered.map((item) => ({ value: item.code, label: item.name || item.code })),
    { value: EQUAL_WEIGHT_BENCHMARK, label: '全市场等权（自算）' },
  ]
})

const benchmarkNameByCode = computed(
  () => new Map(indices.value.map((item) => [item.code, item.name]))
)

function benchmarkText(code) {
  return benchmarkLabel(code, benchmarkNameByCode.value)
}

const configRows = computed(() => describeConfig(versionDetail.value?.config))

const dateProblem = computed(() => dateRangeProblem(form.startDate, form.endDate))

const paramProblems = computed(() => {
  const problems = {}
  for (const field of PARAM_FIELDS) {
    const problem = paramFieldProblem(field, form[field.key])
    if (problem) problems[field.key] = problem
  }
  return problems
})
const hasParamProblems = computed(() => Object.keys(paramProblems.value).length > 0)

function showParamProblem(key) {
  if (!(key in paramProblems.value)) return false
  const raw = String(form[key] ?? '').trim()
  return attempted.value || raw !== ''
}

// ---------------------------------------------------------------------------
// 取数：策略版本、指数目录
// ---------------------------------------------------------------------------

let versionToken = 0

async function loadVersionDetail(id) {
  if (!id) {
    versionDetail.value = null
    return
  }
  const token = ++versionToken
  versionLoading.value = true
  versionDetailError.value = ''
  try {
    const data = await fetchStrategyVersion(id)
    if (disposed || token !== versionToken) return
    versionDetail.value = data
  } catch (err) {
    if (disposed || token !== versionToken) return
    versionDetail.value = null
    versionDetailError.value = `策略配置加载失败：${err.message}`
  } finally {
    if (!disposed && token === versionToken) versionLoading.value = false
  }
}

watch(
  () => form.versionId,
  (id) => {
    loadVersionDetail(id)
  }
)

async function loadStrategies() {
  strategyError.value = ''
  try {
    const data = await fetchStrategies()
    if (disposed) return
    strategies.value = data.items || []
    if (form.versionId === null) {
      const builtin = strategies.value.find((item) => item.builtin)
      const pool = builtin || strategies.value[0]
      const versions = pool?.versions || []
      // S1 默认选中内置基准 v1；没有 v1 时退回该策略最新版本
      const preferred = versions.find((version) => version.versionNo === 1) || versions[0]
      if (preferred) form.versionId = preferred.id
    }
  } catch (err) {
    strategyError.value = `策略列表加载失败：${err.message}`
  }
}

async function loadIndices() {
  try {
    const data = await fetchIndices()
    if (disposed) return
    indices.value = data.items || []
    benchmarkCatalogError.value = false
  } catch {
    if (disposed) return
    benchmarkCatalogError.value = true
  }
}

// ---------------------------------------------------------------------------
// 回测记录列表、轮询
// ---------------------------------------------------------------------------

const listItems = ref([])
const listTotal = ref(0)
const listPage = ref(1)
const listLoading = ref(true)
const listError = ref('')
const listTotalPages = computed(() => Math.max(1, Math.ceil(listTotal.value / LIST_PAGE_SIZE)))

const selectedId = ref(null)
const detail = ref(null)
const detailLoading = ref(false)
const detailError = ref('')

const runningIds = new Set()
let pollTimer = null
let polling = false

function ensureTimer() {
  if (disposed) return
  if (runningIds.size === 0) {
    if (pollTimer) {
      clearInterval(pollTimer)
      pollTimer = null
    }
    return
  }
  if (!pollTimer) pollTimer = setInterval(pollTick, POLL_INTERVAL_MS)
}

function syncRunningFromItems(items) {
  for (const item of items) {
    if (item.status === 'running') runningIds.add(item.id)
    else runningIds.delete(item.id)
  }
  ensureTimer()
}

const listRows = computed(() =>
  listItems.value.map((item) => {
    const seg = item.status === 'done' ? item.summary?.full : null
    return {
      ...item,
      versionText:
        versionLabelMap.value.get(item.strategyVersionId) ||
        item.strategyName ||
        `策略版本 #${item.strategyVersionId}`,
      benchmarkText: benchmarkText(item.benchmark),
      statusMeta: runStatusOf(item.status),
      cagrText: seg ? formatSignedPct(seg.cagr) : '—',
      cagrTone: seg ? quoteClass(seg.cagr) : 'text-muted-foreground',
      drawdownText: seg ? formatDrawdown(seg.maxDrawdown) : '—',
      drawdownTone: seg && seg.maxDrawdown > 0 ? 'text-down' : 'text-muted-foreground',
      excessText: seg ? formatSignedPct(seg.excessReturn) : '—',
      excessTone: seg ? quoteClass(seg.excessReturn) : 'text-muted-foreground',
      elapsedText: formatElapsed(item.elapsedMs),
    }
  })
)

async function loadList({ resetPage = false } = {}) {
  if (resetPage) listPage.value = 1
  listLoading.value = true
  listError.value = ''
  try {
    const data = await fetchBacktests({ page: listPage.value, pageSize: LIST_PAGE_SIZE })
    if (disposed) return
    const maxPage = Math.max(1, Math.ceil(data.total / LIST_PAGE_SIZE))
    if (listPage.value > maxPage) {
      listPage.value = maxPage
      await loadList()
      return
    }
    listItems.value = data.items
    listTotal.value = data.total
    syncRunningFromItems(data.items)
  } catch (err) {
    if (!disposed) listError.value = err.message
  } finally {
    if (!disposed) listLoading.value = false
  }
}

function goListPage(delta) {
  const next = listPage.value + delta
  if (next < 1 || next > listTotalPages.value) return
  listPage.value = next
  loadList()
}

function applyDetail(data) {
  detail.value = data
  detailError.value = ''
  detailLoading.value = false
  if (data.status === 'done') {
    loadOrders({ resetPage: true })
      .then(() => nextTick())
      .then(() => renderChart())
  } else {
    disposeChart()
  }
}

async function pollTick() {
  if (disposed || polling || document.hidden) return
  const ids = [...runningIds]
  if (!ids.length) {
    ensureTimer()
    return
  }
  polling = true
  let finishedAny = false
  try {
    for (const id of ids) {
      if (disposed) return
      let data
      try {
        data = await fetchBacktest(id)
      } catch (err) {
        // 记录已不存在（404）时停止跟踪，其余失败留给下一拍重试
        if (err?.status === 404) {
          runningIds.delete(id)
          finishedAny = true
        }
        continue
      }
      if (disposed) return
      if (data.status === 'running') continue
      finishedAny = true
      runningIds.delete(id)
      if (id === selectedId.value) applyDetail(data)
    }
    if (finishedAny && !disposed) await loadList()
  } finally {
    polling = false
    ensureTimer()
  }
}

function onVisibilityChange() {
  if (!document.hidden && !disposed && runningIds.size > 0) pollTick()
}

// ---------------------------------------------------------------------------
// 提交与选中结果
// ---------------------------------------------------------------------------

async function startBacktest() {
  if (submitting.value) return
  attempted.value = true
  formError.value = ''
  refillNotice.value = ''
  if (dateProblem.value) return
  if (hasParamProblems.value) {
    advancedOpen.value = true
    return
  }
  if (form.versionId === null) {
    formError.value = '策略版本尚未加载完成，请稍候重试'
    return
  }
  submitting.value = true
  try {
    const result = await submitBacktest({
      strategyVersionId: form.versionId,
      startDate: form.startDate,
      endDate: form.endDate || undefined,
      benchmark: form.benchmark,
      includeGross: form.includeGross,
      params: buildParamsPayload(form),
    })
    runningIds.add(result.runId)
    ensureTimer()
    await loadList({ resetPage: true })
    await selectRun(result.runId)
  } catch (err) {
    formError.value = err.message
  } finally {
    submitting.value = false
  }
}

async function selectRun(id) {
  selectedId.value = id
  detail.value = null
  detailError.value = ''
  detailLoading.value = true
  segmentKey.value = 'full'
  boundariesOpen.value = true
  resetOrders()
  disposeChart()
  try {
    const data = await fetchBacktest(id)
    if (disposed || selectedId.value !== id) return
    detail.value = data
    if (data.status === 'done') {
      await loadOrders({ resetPage: true })
      if (disposed || selectedId.value !== id) return
      await nextTick()
      renderChart()
    } else if (data.status === 'running') {
      runningIds.add(id)
      ensureTimer()
    }
  } catch (err) {
    if (!disposed && selectedId.value === id) detailError.value = err.message
  } finally {
    if (selectedId.value === id) detailLoading.value = false
  }
}

function refillFromDetail() {
  if (!detail.value) return
  const values = formValuesFromDetail(detail.value)
  if (values.versionId !== undefined && values.versionId !== null) form.versionId = values.versionId
  if (values.startDate) form.startDate = values.startDate
  form.endDate = values.endDate
  if (values.benchmark) form.benchmark = values.benchmark
  for (const field of PARAM_FIELDS) {
    if (values[field.key] !== undefined) form[field.key] = values[field.key]
  }
  attempted.value = false
  formError.value = ''
  refillNotice.value = `已把 #${detail.value.id} 的原参数填回上方表单，可核对后重新运行`
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

// ---------------------------------------------------------------------------
// 结果：分段指标
// ---------------------------------------------------------------------------

const segmentKey = ref('full')
const summary = computed(() => (detail.value?.status === 'done' ? detail.value.summary : null))
const segment = computed(() => summary.value?.[segmentKey.value] ?? null)
const grossSegment = computed(() => summary.value?.gross?.[segmentKey.value] ?? null)
const currentSegmentLabel = computed(
  () => SEGMENTS.find((item) => item.key === segmentKey.value)?.label || ''
)
const benchmarkMissing = computed(
  () =>
    detail.value?.boundaries?.benchmarkMissing === true ||
    (summary.value !== null && summary.value.benchmarkNav === null)
)

const metricCards = computed(() => {
  const seg = segment.value
  if (!seg) return []
  const missing = benchmarkMissing.value
  const missingTone = 'text-xs font-medium text-muted-foreground'
  const peakTrough = seg.maxDrawdownPeakDate || seg.maxDrawdownTroughDate
  return [
    { label: '总收益', value: formatSignedPct(seg.totalReturn), tone: quoteClass(seg.totalReturn) },
    { label: '年化收益', value: formatSignedPct(seg.cagr), tone: quoteClass(seg.cagr) },
    {
      label: '基准收益',
      value: missing ? '基准数据缺失' : formatSignedPct(seg.benchmarkReturn),
      tone: missing ? missingTone : quoteClass(seg.benchmarkReturn),
    },
    {
      label: '超额收益',
      value: missing ? '基准数据缺失' : formatSignedPct(seg.excessReturn),
      tone: missing ? missingTone : quoteClass(seg.excessReturn),
    },
    {
      label: '最大回撤',
      value: formatDrawdown(seg.maxDrawdown),
      tone: seg.maxDrawdown > 0 ? 'text-down' : 'text-flat',
      sub: peakTrough
        ? `峰值 ${seg.maxDrawdownPeakDate || '—'} · 谷底 ${seg.maxDrawdownTroughDate || '—'}`
        : '',
    },
    { label: '年化波动率', value: formatPct(seg.annualizedVolatility), tone: '' },
    { label: '夏普比率', value: formatRatio(seg.sharpeRatio), tone: '' },
    { label: '卡玛比率', value: formatRatio(seg.calmarRatio), tone: '' },
    { label: '年换手率', value: formatPct(seg.annualTurnover), tone: '' },
    { label: '胜率', value: formatPct(seg.winRate), tone: '' },
    { label: '盈亏比', value: formatRatio(seg.profitLossRatio), tone: '' },
    { label: '平均持有天数', value: formatDays(seg.avgHoldingDays), tone: '' },
    { label: '平均现金占比', value: formatPct(seg.avgCashRatio), tone: '' },
    { label: '交易日数', value: formatInteger(seg.tradingDays), tone: '' },
    { label: '调仓次数', value: formatInteger(seg.rebalanceExecutions), tone: '' },
    {
      label: '订单（成交 / 部分 / 拒单）',
      value: `${formatInteger(seg.filledOrders)} / ${formatInteger(seg.partialOrders)} / ${formatInteger(seg.rejectedOrders)}`,
      tone: '',
    },
  ]
})

// ---------------------------------------------------------------------------
// 净值曲线（ECharts，仅在本懒加载页内按需引入）
// ---------------------------------------------------------------------------

const chartEl = ref(null)
let chart = null

/** 图表是 canvas 绘制，不认 CSS 变量，只能把 token 的值读出来再拼成颜色。 */
function cssColor(name, fallback) {
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return raw ? `hsl(${raw.replace(/\s+/g, ', ')})` : fallback
}

function renderChart() {
  if (!detail.value || detail.value.status !== 'done') return
  const series = detail.value.navSeries
  if (!series || !series.length || !chartEl.value) return
  if (chart && chart.getDom() !== chartEl.value) {
    chart.dispose()
    chart = null
  }
  if (!chart) chart = echarts.init(chartEl.value)

  const colors = {
    strategy: cssColor('--brand', '#5b5bd6'),
    benchmark: cssColor('--warning', '#c77a10'),
    gross: cssColor('--muted-foreground', '#6b7280'),
    muted: cssColor('--muted-foreground', '#6b7280'),
    border: cssColor('--border', '#e5e7eb'),
    card: cssColor('--card', '#ffffff'),
    foreground: cssColor('--foreground', '#1a1a1a'),
  }
  const hasBenchmark = series.some(
    (row) => row.benchmarkNav !== null && row.benchmarkNav !== undefined
  )
  const hasGross = series.some((row) => row.grossNav !== null && row.grossNav !== undefined)

  const legend = ['策略净值']
  const chartSeries = [
    {
      name: '策略净值',
      type: 'line',
      data: series.map((row) => row.nav),
      showSymbol: false,
      connectNulls: false,
      lineStyle: { width: 1.8, color: colors.strategy },
      itemStyle: { color: colors.strategy },
      emphasis: { disabled: true },
    },
  ]
  if (hasBenchmark) {
    legend.push('基准净值')
    chartSeries.push({
      name: '基准净值',
      type: 'line',
      data: series.map((row) => row.benchmarkNav),
      showSymbol: false,
      connectNulls: false,
      lineStyle: { width: 1.4, color: colors.benchmark },
      itemStyle: { color: colors.benchmark },
      emphasis: { disabled: true },
    })
  }
  if (hasGross) {
    legend.push('无成本净值')
    chartSeries.push({
      name: '无成本净值',
      type: 'line',
      data: series.map((row) => row.grossNav),
      showSymbol: false,
      connectNulls: false,
      lineStyle: { width: 1.2, type: 'dashed', color: colors.gross },
      itemStyle: { color: colors.gross },
      emphasis: { disabled: true },
    })
  }

  chart.setOption(
    {
      animation: false,
      grid: { left: 8, right: 16, top: 36, bottom: 24, containLabel: true },
      legend: {
        data: legend,
        top: 0,
        right: 0,
        itemWidth: 14,
        itemHeight: 8,
        textStyle: { fontSize: 11, color: colors.muted },
      },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'line', lineStyle: { color: colors.muted, width: 0.8 } },
        backgroundColor: colors.card,
        borderColor: colors.border,
        borderWidth: 1,
        padding: [8, 10],
        textStyle: { color: colors.foreground, fontSize: 11 },
        formatter: (params) => {
          const list = Array.isArray(params) ? params : [params]
          if (!list.length) return ''
          const row = series[list[0].dataIndex]
          if (!row) return ''
          const lines = [row.date]
          for (const item of list) {
            if (item.value === null || item.value === undefined) continue
            const nav = Number(item.value)
            const pct = (nav - 1) * 100
            lines.push(
              `${item.marker}${item.seriesName}：${nav.toFixed(4)}（${pct > 0 ? '+' : ''}${pct.toFixed(2)}%）`
            )
          }
          return lines.join('<br/>')
        },
      },
      xAxis: {
        type: 'category',
        data: series.map((row) => row.date),
        boundaryGap: false,
        axisLine: { lineStyle: { color: colors.border } },
        axisTick: { show: false },
        axisLabel: { fontSize: 10, hideOverlap: true, color: colors.muted },
      },
      yAxis: {
        type: 'value',
        scale: true,
        splitLine: { lineStyle: { color: colors.border, type: 'dashed' } },
        axisLabel: {
          fontSize: 10,
          color: colors.muted,
          formatter: (value) => Number(value).toFixed(2),
        },
      },
      series: chartSeries,
    },
    true
  )
}

function disposeChart() {
  chart?.dispose()
  chart = null
}

function onResize() {
  chart?.resize()
}

// ---------------------------------------------------------------------------
// 成交与拒单明细
// ---------------------------------------------------------------------------

const orderStatus = ref('all')
const orderPage = ref(1)
const orderItems = ref([])
const orderTotal = ref(0)
const orderLoading = ref(false)
const orderError = ref('')
const orderTotalPages = computed(() => Math.max(1, Math.ceil(orderTotal.value / ORDER_PAGE_SIZE)))

function resetOrders() {
  orderStatus.value = 'all'
  orderPage.value = 1
  orderItems.value = []
  orderTotal.value = 0
  orderError.value = ''
}

async function loadOrders({ resetPage = false } = {}) {
  const runId = selectedId.value
  if (!runId) return
  if (resetPage) orderPage.value = 1
  orderLoading.value = true
  orderError.value = ''
  try {
    const data = await fetchBacktestOrders(runId, {
      status: orderStatus.value,
      page: orderPage.value,
      pageSize: ORDER_PAGE_SIZE,
    })
    if (disposed || selectedId.value !== runId) return
    orderItems.value = data.items || []
    orderTotal.value = data.total
  } catch (err) {
    if (!disposed && selectedId.value === runId) orderError.value = err.message
  } finally {
    if (selectedId.value === runId) orderLoading.value = false
  }
}

function selectOrderStatus(status) {
  if (orderStatus.value === status) return
  orderStatus.value = status
  loadOrders({ resetPage: true })
}

function goOrderPage(delta) {
  const next = orderPage.value + delta
  if (next < 1 || next > orderTotalPages.value) return
  orderPage.value = next
  loadOrders()
}

function orderFeeTotal(order) {
  return Number(order.commission || 0) + Number(order.stampDuty || 0) + Number(order.transferFee || 0)
}

// ---------------------------------------------------------------------------
// 数据边界声明
// ---------------------------------------------------------------------------

const boundariesOpen = ref(true)
const boundaries = computed(() => (detail.value?.status === 'done' ? detail.value.boundaries : null))

const boundaryWarnings = computed(() => {
  const data = boundaries.value
  if (!data) return []
  const warnings = []
  if (data.benchmarkMissing) {
    warnings.push(
      `基准数据缺失${data.benchmarkMissingReason ? `：${data.benchmarkMissingReason}` : ''}`
    )
  }
  const gaps = data.rangeAndGaps?.suspectedGaps || []
  if (gaps.length) {
    warnings.push(`疑似行情断档：${gaps.map((gap) => `${gap.fromDate} ~ ${gap.toDate}`).join('、')}`)
  }
  return warnings
})

const boundaryRows = computed(() => {
  const data = boundaries.value
  if (!data) return []
  const range = data.rangeAndGaps || {}
  const aliases = data.mergedAliases || []
  const aliasText = aliases.length
    ? aliases.map((pair) => `${pair.aliasCode} → ${pair.masterCode}`).join('、')
    : '区间内未涉及换码合并'
  return [
    { label: '标的范围', value: data.universeScope },
    { label: '退市股口径', value: data.delistedCoverage },
    {
      label: '换码合并',
      value: `本次回测生效合并 ${data.mergedClusterCount ?? 0} 个换码簇：${aliasText}`,
    },
    { label: '行业字段', value: data.industryPitNote },
    { label: '复权与费用', value: data.adjustmentNote },
    {
      label: '基准口径',
      value: `${data.benchmarkNote || ''}${data.benchmarkMissing ? '（本次基准数据缺失）' : ''}`,
    },
    {
      label: '区间与断档',
      value: `回测区间 ${range.startDate || '—'} ~ ${range.endDate || '—'}，共 ${range.tradingDays ?? '—'} 个交易日；期末未执行信号 ${range.unexecutedSignalsCount ?? 0} 个。${range.note || ''}`,
    },
    { label: '免责声明', value: data.disclaimer },
  ]
})

// ---------------------------------------------------------------------------
// 生命周期
// ---------------------------------------------------------------------------

onMounted(async () => {
  window.addEventListener('resize', onResize)
  document.addEventListener('visibilitychange', onVisibilityChange)
  await Promise.all([loadStrategies(), loadIndices(), loadList()])
  if (disposed) return
  if (!selectedId.value && listItems.value.length) {
    await selectRun(listItems.value[0].id)
  }
})

onBeforeUnmount(() => {
  disposed = true
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  window.removeEventListener('resize', onResize)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  disposeChart()
})
</script>

<template>
  <AppShell>
    <div class="mb-4 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold tracking-tight">策略回测</h1>
        <p class="mt-1 text-sm text-muted-foreground">
          选择策略版本、区间与交易参数，后台按交易模拟口径运行，完成后查看分段指标、净值曲线与逐笔订单。
        </p>
      </div>
      <Button variant="outline" size="sm" :disabled="listLoading" @click="loadList()">
        <RefreshCw class="h-3.5 w-3.5" :class="listLoading ? 'animate-spin' : ''" /> 刷新列表
      </Button>
    </div>

    <p
      class="mb-5 rounded-lg border bg-secondary/60 px-3 py-2 text-xs font-medium text-secondary-foreground"
    >
      {{ BACKTEST_DISCLAIMER }}
    </p>

    <!-- 参数卡片 -->
    <Card class="mb-4">
      <CardHeader class="pb-3">
        <CardTitle>回测参数</CardTitle>
      </CardHeader>
      <CardContent class="space-y-4">
        <p
          v-if="formError"
          class="rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
        >
          {{ formError }}
        </p>

        <div class="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
          <div class="xl:col-span-2">
            <label for="bt-version" class="mb-1 block text-xs text-muted-foreground">策略版本</label>
            <select
              id="bt-version"
              v-model.number="form.versionId"
              :disabled="submitting"
              class="h-10 w-full rounded-lg border border-input bg-background px-2 text-sm disabled:opacity-60"
            >
              <option v-if="!versionOptions.length" :value="null" disabled>加载中…</option>
              <option v-for="option in versionOptions" :key="option.value" :value="option.value">
                {{ option.label }}
              </option>
            </select>
            <p v-if="strategyError" class="mt-1 flex items-center gap-2 text-xs text-destructive">
              <span>{{ strategyError }}</span>
              <button type="button" class="underline underline-offset-2" @click="loadStrategies">
                重试
              </button>
            </p>
          </div>

          <div>
            <label for="bt-start" class="mb-1 block text-xs text-muted-foreground">起始日期</label>
            <Input id="bt-start" v-model="form.startDate" type="date" :disabled="submitting" />
          </div>
          <div>
            <label for="bt-end" class="mb-1 block text-xs text-muted-foreground">
              结束日期（留空 = 库内最新）
            </label>
            <Input id="bt-end" v-model="form.endDate" type="date" :disabled="submitting" />
          </div>

          <div>
            <label for="bt-benchmark" class="mb-1 block text-xs text-muted-foreground">基准</label>
            <select
              id="bt-benchmark"
              v-model="form.benchmark"
              :disabled="submitting"
              class="h-10 w-full rounded-lg border border-input bg-background px-2 text-sm disabled:opacity-60"
            >
              <option v-for="option in indexOptions" :key="option.value" :value="option.value">
                {{ option.label }}
              </option>
            </select>
            <p v-if="benchmarkCatalogError" class="mt-1 text-xs text-warning">
              指数目录加载失败，仅提供沪深300
            </p>
          </div>

          <div class="flex items-end pb-1 md:col-span-1 xl:col-span-1">
            <label class="inline-flex items-center gap-2 text-sm">
              <input
                v-model="form.includeGross"
                type="checkbox"
                class="h-4 w-4 rounded border-input accent-primary"
                :disabled="submitting"
              />
              无成本对照（叠加零费率毛收益曲线）
            </label>
          </div>
        </div>

        <p
          v-if="dateProblem && (attempted || form.startDate || form.endDate)"
          class="text-sm text-destructive"
        >
          {{ dateProblem }}
        </p>

        <!-- 策略配置只读摘要 -->
        <div class="rounded-lg border bg-secondary/40 px-4 py-3 text-sm">
          <div class="mb-1.5 flex items-center gap-2">
            <span class="text-xs font-medium text-muted-foreground">策略配置摘要（只读）</span>
            <Loader2 v-if="versionLoading" class="h-3 w-3 animate-spin text-muted-foreground" />
          </div>
          <p v-if="versionDetailError" class="text-xs text-destructive">{{ versionDetailError }}</p>
          <dl v-else-if="configRows" class="grid gap-x-6 gap-y-1.5 md:grid-cols-2">
            <div v-for="row in configRows" :key="row.label" class="flex gap-2">
              <dt class="shrink-0 text-muted-foreground">{{ row.label }}</dt>
              <dd class="min-w-0">{{ row.value }}</dd>
            </div>
          </dl>
          <p v-else class="text-xs text-muted-foreground">
            {{ versionLoading ? '正在读取策略配置…' : '选择策略版本后展示配置摘要' }}
          </p>
        </div>

        <!-- 交易与成本参数（高级） -->
        <div class="rounded-lg border">
          <button
            type="button"
            class="flex w-full items-center justify-between px-4 py-2.5 text-left text-sm"
            :aria-expanded="advancedOpen ? 'true' : 'false'"
            @click="advancedOpen = !advancedOpen"
          >
            <span class="font-medium">交易与成本参数（高级）</span>
            <ChevronDown
              :class="cn('h-4 w-4 text-muted-foreground transition-transform', advancedOpen && 'rotate-180')"
            />
          </button>
          <div v-show="advancedOpen" class="border-t px-4 py-4">
            <div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <div v-for="field in PARAM_FIELDS" :key="field.key">
                <label :for="`bt-${field.key}`" class="mb-1 block text-xs text-muted-foreground">
                  {{ field.label }}
                </label>
                <Input
                  :id="`bt-${field.key}`"
                  v-model="form[field.key]"
                  type="number"
                  :step="field.step"
                  :min="field.min"
                  :max="field.max"
                  :disabled="submitting"
                />
                <p v-if="showParamProblem(field.key)" class="mt-1 text-xs text-destructive">
                  {{ paramProblems[field.key] }}
                </p>
                <p v-else class="mt-1 text-xs text-muted-foreground">{{ field.hint }}</p>
              </div>
            </div>
            <p class="mt-3 text-xs text-muted-foreground">
              参与率与样本内占比按百分数填写（10 表示 10%），提交时换算为小数。参数越界不会发起请求。
            </p>
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-3">
          <Button :disabled="submitting || form.versionId === null" @click="startBacktest">
            <Loader2 v-if="submitting" class="h-4 w-4 animate-spin" />
            {{ submitting ? '提交中…' : '开始回测' }}
          </Button>
          <span v-if="refillNotice" class="text-sm text-success">{{ refillNotice }}</span>
          <span
            v-else-if="attempted && (dateProblem || hasParamProblems)"
            class="text-sm text-destructive"
          >
            请先修正标红的参数或日期
          </span>
        </div>
      </CardContent>
    </Card>

    <!-- 回测记录列表 -->
    <Card class="mb-4">
      <CardHeader class="flex-row items-center justify-between space-y-0 pb-2">
        <CardTitle>回测记录</CardTitle>
        <span class="text-xs text-muted-foreground">共 {{ listTotal }} 条 · 最新在前</span>
      </CardHeader>
      <CardContent class="pt-2">
        <p
          v-if="listError"
          class="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
        >
          <span>{{ listError }}</span>
          <button type="button" class="text-xs underline underline-offset-2" @click="loadList()">
            重试
          </button>
        </p>

        <div v-if="listLoading && !listItems.length" class="space-y-2 py-2">
          <div v-for="index in 3" :key="index" class="h-10 animate-pulse rounded bg-secondary" />
        </div>

        <div
          v-else-if="!listItems.length && !listTotal && !listError"
          class="rounded-lg border border-dashed px-6 py-10 text-center"
        >
          <History class="mx-auto h-8 w-8 text-muted-foreground" />
          <p class="mt-3 text-sm font-medium">
            还没有回测记录，点『开始回测』运行内置基准策略
          </p>
          <Button
            size="sm"
            class="mt-4"
            :disabled="submitting || form.versionId === null"
            @click="startBacktest"
          >
            <Play class="h-3.5 w-3.5" /> 一键开始回测
          </Button>
        </div>

        <div v-else class="overflow-x-auto">
          <table class="w-full min-w-[980px] text-sm">
            <thead class="border-b bg-secondary/60 text-xs text-muted-foreground">
              <tr>
                <th class="px-3 py-2 text-left font-medium">创建时间</th>
                <th class="px-3 py-2 text-left font-medium">策略版本</th>
                <th class="px-3 py-2 text-left font-medium">区间</th>
                <th class="px-3 py-2 text-left font-medium">基准</th>
                <th class="px-3 py-2 text-left font-medium">状态</th>
                <th class="px-3 py-2 text-right font-medium">年化</th>
                <th class="px-3 py-2 text-right font-medium">最大回撤</th>
                <th class="px-3 py-2 text-right font-medium">超额</th>
                <th class="px-3 py-2 text-right font-medium">耗时</th>
                <th class="px-3 py-2 text-right font-medium">操作</th>
              </tr>
            </thead>
            <tbody class="whitespace-nowrap">
              <tr
                v-for="item in listRows"
                :key="item.id"
                class="border-b last:border-0"
                :class="item.id === selectedId ? 'bg-accent/50' : ''"
              >
                <td class="px-3 py-2.5 font-mono text-xs text-muted-foreground">
                  {{ formatDateTime(item.createdAt) }}
                </td>
                <td class="px-3 py-2.5">{{ item.versionText }}</td>
                <td class="px-3 py-2.5 font-mono text-xs">{{ item.startDate }} ~ {{ item.endDate }}</td>
                <td class="px-3 py-2.5">{{ item.benchmarkText }}</td>
                <td class="px-3 py-2.5">
                  <Badge :variant="item.statusMeta.variant">{{ item.statusMeta.label }}</Badge>
                </td>
                <td class="px-3 py-2.5 text-right font-mono" :class="item.cagrTone">
                  {{ item.cagrText }}
                </td>
                <td class="px-3 py-2.5 text-right font-mono" :class="item.drawdownTone">
                  {{ item.drawdownText }}
                </td>
                <td class="px-3 py-2.5 text-right font-mono" :class="item.excessTone">
                  {{ item.excessText }}
                </td>
                <td class="px-3 py-2.5 text-right font-mono text-xs text-muted-foreground">
                  {{ item.elapsedText }}
                </td>
                <td class="px-3 py-2.5 text-right">
                  <Button
                    variant="outline"
                    size="sm"
                    :disabled="detailLoading && selectedId === item.id"
                    @click="selectRun(item.id)"
                  >
                    {{ detailLoading && selectedId === item.id ? '加载中…' : '查看' }}
                  </Button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div
          v-if="listTotalPages > 1"
          class="mt-3 flex items-center justify-end gap-2 text-sm"
        >
          <Button
            variant="outline"
            size="sm"
            :disabled="listPage <= 1 || listLoading"
            @click="goListPage(-1)"
          >
            <ChevronLeft class="h-3.5 w-3.5" /> 上一页
          </Button>
          <span class="text-xs text-muted-foreground">{{ listPage }} / {{ listTotalPages }}</span>
          <Button
            variant="outline"
            size="sm"
            :disabled="listPage >= listTotalPages || listLoading"
            @click="goListPage(1)"
          >
            下一页 <ChevronRight class="h-3.5 w-3.5" />
          </Button>
        </div>
      </CardContent>
    </Card>

    <!-- 结果区 -->
    <p
      v-if="detailError"
      class="mb-4 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
    >
      {{ detailError }}
    </p>

    <Card v-if="selectedId && detailLoading && !detail" class="mb-4">
      <CardContent class="space-y-3 p-6">
        <p class="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 class="h-4 w-4 animate-spin" /> 正在加载回测结果…
        </p>
        <div v-for="index in 4" :key="index" class="h-8 animate-pulse rounded bg-secondary" />
      </CardContent>
    </Card>

    <template v-else-if="detail">
      <!-- 运行中 -->
      <Card v-if="detail.status === 'running'" class="mb-4">
        <CardContent class="flex flex-col items-center gap-3 px-6 py-12 text-center">
          <Loader2 class="h-6 w-6 animate-spin text-muted-foreground" />
          <p class="text-sm font-medium">回测正在后台运行</p>
          <p class="text-xs text-muted-foreground">
            #{{ detail.id }} · {{ detail.startDate }} ~ {{ detail.endDate }} ·
            {{ benchmarkText(detail.benchmark) }}；完成后自动刷新，离开页面即停止轮询。
          </p>
          <div class="mt-2 w-full max-w-md space-y-2">
            <div v-for="index in 3" :key="index" class="h-3 animate-pulse rounded bg-secondary" />
          </div>
        </CardContent>
      </Card>

      <!-- 失败 -->
      <Card v-else-if="detail.status === 'failed'" class="mb-4">
        <CardContent class="p-6">
          <p class="text-sm font-medium text-destructive">回测失败</p>
          <p
            class="mt-2 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
          >
            {{ detail.error || '未返回错误原因' }}
          </p>
          <p class="mt-2 text-xs text-muted-foreground">
            #{{ detail.id }} · {{ detail.startDate }} ~ {{ detail.endDate }} ·
            {{ benchmarkText(detail.benchmark) }}；可把该次运行的原参数填回表单后重新提交。
          </p>
          <Button variant="outline" size="sm" class="mt-3" @click="refillFromDetail">
            <RotateCcw class="h-3.5 w-3.5" /> 重新运行
          </Button>
        </CardContent>
      </Card>

      <!-- 已完成 -->
      <template v-else-if="detail.status === 'done' && summary">
        <Card class="mb-4">
          <CardContent class="p-5">
            <div class="flex flex-wrap items-start justify-between gap-3">
              <div>
                <div class="flex flex-wrap items-center gap-2">
                  <h2 class="text-base font-semibold">#{{ detail.id }} 回测结果</h2>
                  <Badge variant="success">已完成</Badge>
                </div>
                <p class="mt-1 text-xs text-muted-foreground">
                  {{ detail.startDate }} ~ {{ detail.endDate }} ·
                  {{ benchmarkText(detail.benchmark) }} · 耗时 {{ formatElapsed(detail.elapsedMs) }}
                </p>
              </div>
              <div class="flex items-center gap-1 rounded-lg border p-0.5">
                <button
                  v-for="item in SEGMENTS"
                  :key="item.key"
                  type="button"
                  class="rounded-md px-3 py-1.5 text-sm transition-colors"
                  :class="
                    segmentKey === item.key
                      ? 'bg-accent font-medium text-accent-foreground'
                      : 'text-muted-foreground hover:text-foreground'
                  "
                  @click="segmentKey = item.key"
                >
                  {{ item.label }}
                </button>
              </div>
            </div>

            <div
              v-if="summary.gross && grossSegment"
              class="mt-3 flex flex-wrap items-center gap-2 rounded-lg border bg-secondary/40 px-3 py-2 text-xs"
            >
              <span class="font-medium">无成本年化 vs 含成本年化</span>
              <span class="font-mono" :class="quoteClass(grossSegment.cagr)">
                无成本年化 {{ formatSignedPct(grossSegment.cagr) }}
              </span>
              <span class="text-muted-foreground">vs</span>
              <span class="font-mono" :class="quoteClass(segment.cagr)">
                含成本年化 {{ formatSignedPct(segment.cagr) }}
              </span>
              <span class="text-muted-foreground">（{{ currentSegmentLabel }}）</span>
            </div>

            <p
              v-if="segment.lowSampleWarning"
              class="mt-3 rounded-lg border border-warning/40 bg-warning-soft px-3 py-2 text-xs font-medium text-warning"
            >
              样本过短，统计意义有限
            </p>

            <div class="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
              <div
                v-for="card in metricCards"
                :key="card.label"
                class="rounded-lg border bg-background px-3 py-2.5"
              >
                <p class="text-xs text-muted-foreground">{{ card.label }}</p>
                <p :class="cn('mt-1 font-mono text-base font-semibold', card.tone)">
                  {{ card.value }}
                </p>
                <p v-if="card.sub" class="mt-0.5 text-[11px] text-muted-foreground">
                  {{ card.sub }}
                </p>
              </div>
            </div>
          </CardContent>
        </Card>

        <!-- 净值曲线 -->
        <Card class="mb-4">
          <CardHeader class="pb-2">
            <CardTitle>净值曲线</CardTitle>
          </CardHeader>
          <CardContent class="pt-2">
            <div ref="chartEl" class="w-full" :style="{ height: `${CHART_HEIGHT}px` }" />
            <p class="mt-2 text-xs text-muted-foreground">
              净值按初始本金归一为 1；{{
                benchmarkMissing
                  ? '基准数据缺失，图中仅展示策略净值。'
                  : '基准曲线按区间首日归一为 1。'
              }}<span v-if="summary.gross">虚线为无成本对照（佣金、印花税、过户费、滑点均为 0）。</span>
            </p>
          </CardContent>
        </Card>

        <!-- 成交与拒单明细 -->
        <Card class="mb-4">
          <CardHeader class="flex-row flex-wrap items-center justify-between gap-2 space-y-0 pb-2">
            <CardTitle>成交与拒单明细</CardTitle>
            <span class="text-xs text-muted-foreground">共 {{ orderTotal }} 笔</span>
          </CardHeader>
          <CardContent class="pt-2">
            <div class="mb-3 flex flex-wrap gap-2 border-b pb-3">
              <button
                v-for="tab in ORDER_STATUS_TABS"
                :key="tab.value"
                type="button"
                class="rounded-lg px-3 py-1.5 text-sm transition-colors"
                :class="
                  orderStatus === tab.value
                    ? 'bg-accent font-medium text-accent-foreground'
                    : 'text-muted-foreground hover:bg-secondary hover:text-foreground'
                "
                @click="selectOrderStatus(tab.value)"
              >
                {{ tab.label }}
              </button>
            </div>

            <p
              v-if="orderError"
              class="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
            >
              <span>{{ orderError }}</span>
              <button type="button" class="text-xs underline underline-offset-2" @click="loadOrders()">
                重试
              </button>
            </p>

            <div class="overflow-x-auto">
              <table class="w-full min-w-[1180px] text-sm">
                <thead class="whitespace-nowrap border-b bg-secondary/60 text-xs text-muted-foreground">
                  <tr>
                    <th class="px-3 py-2 text-left font-medium">信号日</th>
                    <th class="px-3 py-2 text-left font-medium">执行日</th>
                    <th class="px-3 py-2 text-left font-medium">代码</th>
                    <th class="px-3 py-2 text-left font-medium">方向</th>
                    <th class="px-3 py-2 text-right font-medium">委托股数</th>
                    <th class="px-3 py-2 text-right font-medium">成交股数</th>
                    <th class="px-3 py-2 text-right font-medium">成交价</th>
                    <th class="px-3 py-2 text-right font-medium">费用合计</th>
                    <th class="px-3 py-2 text-right font-medium">目标权重</th>
                    <th class="px-3 py-2 text-left font-medium">状态 / 原因</th>
                  </tr>
                </thead>
                <tbody class="whitespace-nowrap">
                  <tr v-if="orderLoading && !orderItems.length">
                    <td colspan="10" class="px-3 py-8 text-center text-sm text-muted-foreground">
                      加载中…
                    </td>
                  </tr>
                  <tr v-else-if="!orderItems.length">
                    <td colspan="10" class="px-3 py-8 text-center text-sm text-muted-foreground">
                      当前筛选条件下没有订单
                    </td>
                  </tr>
                  <template v-else>
                    <tr
                      v-for="order in orderItems"
                      :key="order.id"
                      class="border-b last:border-0"
                    >
                      <td class="px-3 py-2 font-mono text-xs">{{ order.createdDate }}</td>
                      <td class="px-3 py-2 font-mono text-xs">{{ order.executedDate }}</td>
                      <td class="px-3 py-2 font-mono text-xs text-primary">
                        {{ order.code }}
                        <Badge v-if="order.forceSell" variant="warning" class="ml-1">ST 强平</Badge>
                      </td>
                      <td class="px-3 py-2">
                        <span
                          class="inline-flex rounded-full border px-2 py-0.5 text-xs font-medium"
                          :class="
                            order.side === 'buy'
                              ? 'border-up text-up'
                              : 'border-down text-down'
                          "
                        >
                          {{ order.side === 'buy' ? '买入' : '卖出' }}
                        </span>
                      </td>
                      <td class="px-3 py-2 text-right font-mono">
                        {{ formatShares(order.requestedShares) }}
                      </td>
                      <td class="px-3 py-2 text-right font-mono">
                        {{ formatShares(order.filledShares) }}
                      </td>
                      <td class="px-3 py-2 text-right font-mono">
                        {{ formatPrice(order.price) }}
                      </td>
                      <td class="px-3 py-2 text-right font-mono">
                        {{ formatMoney(orderFeeTotal(order)) }}
                      </td>
                      <td class="px-3 py-2 text-right font-mono">
                        {{ formatWeight(order.targetWeight) }}
                      </td>
                      <td class="px-3 py-2">
                        <Badge :variant="orderStatusOf(order.status).variant">
                          {{ orderStatusOf(order.status).label }}
                        </Badge>
                        <span v-if="order.reason" class="ml-1.5 text-xs text-muted-foreground">
                          {{ reasonLabel(order.reason) }}
                        </span>
                      </td>
                    </tr>
                  </template>
                </tbody>
              </table>
            </div>

            <div v-if="orderTotalPages > 1" class="mt-3 flex items-center justify-end gap-2 text-sm">
              <Button
                variant="outline"
                size="sm"
                :disabled="orderPage <= 1 || orderLoading"
                @click="goOrderPage(-1)"
              >
                <ChevronLeft class="h-3.5 w-3.5" /> 上一页
              </Button>
              <span class="text-xs text-muted-foreground">
                {{ orderPage }} / {{ orderTotalPages }}
              </span>
              <Button
                variant="outline"
                size="sm"
                :disabled="orderPage >= orderTotalPages || orderLoading"
                @click="goOrderPage(1)"
              >
                下一页 <ChevronRight class="h-3.5 w-3.5" />
              </Button>
            </div>
          </CardContent>
        </Card>

        <!-- 数据边界声明 -->
        <Card>
          <button
            type="button"
            class="flex w-full items-center justify-between px-5 py-3.5 text-left"
            :aria-expanded="boundariesOpen ? 'true' : 'false'"
            @click="boundariesOpen = !boundariesOpen"
          >
            <span class="text-base font-semibold leading-none tracking-tight">数据边界声明</span>
            <ChevronDown
              :class="cn('h-4 w-4 text-muted-foreground transition-transform', boundariesOpen && 'rotate-180')"
            />
          </button>
          <div v-show="boundariesOpen" class="border-t px-5 py-4 text-sm">
            <div
              v-if="boundaryWarnings.length"
              class="mb-4 rounded-lg border border-warning/40 bg-warning-soft px-3 py-2 text-sm text-warning"
            >
              <p v-for="(warning, index) in boundaryWarnings" :key="index">{{ warning }}</p>
            </div>
            <dl class="space-y-3">
              <div
                v-for="row in boundaryRows"
                :key="row.label"
                class="grid gap-1 md:grid-cols-[120px_1fr] md:gap-4"
              >
                <dt class="text-xs font-medium text-muted-foreground md:pt-0.5">
                  {{ row.label }}
                </dt>
                <dd class="leading-relaxed">{{ row.value }}</dd>
              </div>
            </dl>
          </div>
        </Card>
      </template>
    </template>
  </AppShell>
</template>
