<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Loader2 } from 'lucide-vue-next'
import * as echarts from 'echarts/core'
import { BarChart, CandlestickChart, LineChart } from 'echarts/charts'
import { DataZoomComponent, GridComponent, MarkLineComponent, TitleComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { fetchMaPositions, fetchStockDetail } from '../api/client'
import { PANEL_DEFS, buildLayout, tooltipHtml, twoDecimals } from '../lib/indicators'
import { ALIGN_LABELS, TOUCH_LABELS, TOUCH_TONE } from '../lib/ma'
import { useActivePlans } from '../lib/plans'
import AddPlanDialog from './AddPlanDialog.vue'
import AppShell from './AppShell.vue'
import Badge from './ui/Badge.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'
import CardContent from './ui/CardContent.vue'
import CardHeader from './ui/CardHeader.vue'
import CardTitle from './ui/CardTitle.vue'

echarts.use([
  CandlestickChart,
  LineChart,
  BarChart,
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  MarkLineComponent,
  TitleComponent,
  CanvasRenderer,
])

const MA_WINDOWS = [5, 10, 20, 60]
const RANGES = [
  { key: '3m', label: '3 个月' },
  { key: '1y', label: '1 年' },
  { key: 'all', label: '全部' },
]
// 默认后复权：与规则求值同口径；不复权用于和行情软件对价
const ADJUSTS = [
  { key: 'back', label: '后复权' },
  { key: 'raw', label: '不复权' },
]

// 三块 grid 共用的版面常量：主图比例与副图权重在 lib/indicators.js 里声明
const CHART_HEIGHT = 620
const GRID_TOP = 30
const GRID_BOTTOM = 58
const GRID_GAP = 16
// 副图标题的高度：必须比标题行本身高，否则标题会和纵轴最上面的刻度挤在同一行
const PANEL_HEADER = 22

const route = useRoute()
const router = useRouter()

const code = computed(() => String(route.params.code || ''))
const range = ref('1y')
const adjust = ref('back')
const activeMa = ref([...MA_WINDOWS])
const data = ref(null)
const loading = ref(false)
const error = ref('')
const chartEl = ref(null)

// 均线位置读数（01 号票）：与 /ma 页共用同一份快照接口，卡片里只是多带了 code
// 方向词与配色在 `lib/ma.js`：与 /ma 表、日报详情页共用一份，四态不会各写一套
const maSnapshot = ref(null)
const maLoading = ref(false)
const maError = ref('')

// 「加入计划」入口：已有未结束计划的标的置为不可用并提示「已有计划」
const { activePlans, loadActivePlans } = useActivePlans()
const planDialogOpen = ref(false)
const hasActivePlan = computed(() => activePlans.value.has(code.value))

let chart = null

/** 图表是 canvas 绘制，不认 CSS 变量，只能把 token 的值读出来再拼成颜色。 */
function cssColor(name, fallback) {
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return raw ? `hsl(${raw.replace(/\s+/g, ', ')})` : fallback
}

function render() {
  if (!chartEl.value || !data.value) return
  if (!chart) chart = echarts.init(chartEl.value)

  const detail = data.value
  const dates = detail.items.map((item) => item.date)
  const colors = {
    up: cssColor('--up', '#d64545'),
    down: cssColor('--down', '#22a06b'),
    primary: cssColor('--primary', '#3b5bdb'),
    warning: cssColor('--warning', '#c77a10'),
    muted: cssColor('--muted-foreground', '#6b7280'),
    border: cssColor('--border', '#e5e7eb'),
    card: cssColor('--card', '#ffffff'),
    foreground: cssColor('--foreground', '#1a1a1a'),
  }
  const maColors = {
    5: colors.primary,
    10: colors.warning,
    20: cssColor('--success', '#1f8a5b'),
    60: colors.muted,
  }

  // 副图由注册表声明：权重决定高度，build() 决定 series，加指标不改这里
  const blocks = buildLayout(CHART_HEIGHT, {
    top: GRID_TOP,
    bottom: GRID_BOTTOM,
    gap: GRID_GAP,
    header: PANEL_HEADER,
  })
  const panels = PANEL_DEFS.map((def, index) =>
    def.build({
      payload: detail.indicators[def.key],
      items: detail.items,
      axisIndex: index + 1,
      colors,
    })
  )
  // 轴下标由 blocks 长度推出：加第三块副图时不用再回来补 [0,1,2]
  const axisIndexes = blocks.map((_, index) => index)

  const series = [
    {
      name: 'K 线',
      type: 'candlestick',
      data: detail.items.map((item) => [item.open, item.close, item.low, item.high]),
      itemStyle: { color: colors.up, color0: colors.down, borderColor: colors.up, borderColor0: colors.down },
    },
    ...activeMa.value.map((window) => ({
      name: `MA${window}`,
      type: 'line',
      // 均线数组与 K 线等长，前 window-1 个点是 null（不足窗口），不能连成一条线
      data: detail.ma[String(window)],
      showSymbol: false,
      connectNulls: false,
      lineStyle: { width: 1.2 },
      itemStyle: { color: maColors[window] },
      emphasis: { disabled: true },
    })),
    ...panels.flatMap((panel) => panel.series),
  ]

  chart.setOption(
    {
      animation: false,
      grid: blocks.map((block) => ({
        left: 8,
        right: 12,
        // height 是绘图区高度，标题不占它——标题的高度已经在 buildLayout 里扣过了
        top: block.top + block.header,
        height: block.height,
        containLabel: true,
      })),
      title: blocks.slice(1).map((block, index) => ({
        text: panels[index].title,
        left: 4,
        // 贴块顶，纵轴最上面的刻度在 grid 顶，两者相差一个 header 的高度
        top: block.top + 1,
        textStyle: { fontSize: 11, fontWeight: 400, color: colors.muted },
      })),
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross', crossStyle: { color: colors.muted, width: 0.8 } },
        backgroundColor: colors.card,
        borderColor: colors.border,
        borderWidth: 1,
        padding: [8, 10],
        textStyle: { color: colors.foreground, fontSize: 11 },
        // 三块 grid 共用一个 tooltip：内容只由数据下标决定，不随悬停在哪块而变
        formatter: (params) => {
          const target = Array.isArray(params) ? params[0] : params
          return tooltipHtml(detail, target?.dataIndex ?? 0, activeMa.value)
        },
      },
      // 十字光标与提示框贯穿三块图，否则悬停在副图上主图不动
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      legend: {
        data: ['K 线', ...activeMa.value.map((window) => `MA${window}`)],
        top: 0,
        right: 0,
        itemWidth: 12,
        itemHeight: 8,
        textStyle: { fontSize: 11 },
      },
      xAxis: blocks.map((_, index) => ({
        type: 'category',
        data: dates,
        gridIndex: index,
        boundaryGap: true,
        axisLine: { lineStyle: { color: colors.border } },
        axisTick: { show: false },
        // 日期只在最下面一块画：三处重复既挤又对不齐
        axisLabel: { show: index === blocks.length - 1, fontSize: 10, hideOverlap: true },
        axisPointer: { label: { show: index === blocks.length - 1 } },
      })),
      yAxis: blocks.map((_, index) => {
        if (index === 0) {
          return {
            gridIndex: 0,
            scale: true,
            splitLine: { lineStyle: { color: colors.border, type: 'dashed' } },
            axisLabel: { fontSize: 10, formatter: twoDecimals },
          }
        }
        return {
          gridIndex: index,
          // 副图必须含 0：成交量柱从轴底起画，`scale: true` 会让柱底浮动，
          // 缩量日看起来和放量日差不多；MACD 柱的正负也需要一条可见的零轴
          scale: false,
          splitNumber: 2,
          // 副图不画横向网格：主图的网格已经够密，再加会把曲线压没
          splitLine: { show: false },
          // 刻度写法由注册表声明（成交量是「万手」，MACD 是两位小数），页面不认指标名
          axisLabel: { fontSize: 10, formatter: PANEL_DEFS[index - 1].axisLabel },
        }
      }),
      dataZoom: [
        { type: 'inside', xAxisIndex: axisIndexes, start: 0, end: 100 },
        { type: 'slider', xAxisIndex: axisIndexes, height: 16, bottom: 8, borderColor: 'transparent' },
      ],
      series,
    },
    true
  )
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    data.value = await fetchStockDetail(code.value, range.value, adjust.value)
    await nextTick()
    render()
  } catch (err) {
    error.value = err.message
    data.value = null
  } finally {
    loading.value = false
  }
}

/** 均线位置读数单独取数：快照失败不该让 K 线也看不见，反之亦然。 */
async function loadMaPositions() {
  maLoading.value = true
  maError.value = ''
  try {
    maSnapshot.value = await fetchMaPositions({ code: code.value })
  } catch (err) {
    maError.value = err.message
    maSnapshot.value = null
  } finally {
    maLoading.value = false
  }
}

function openPlanDialog() {
  if (isIndex.value || hasActivePlan.value) return
  planDialogOpen.value = true
}

function onPlanCreated(plan) {
  router.push(`/plans/${plan.id}`)
}

const maItem = computed(() => maSnapshot.value?.items?.[0] ?? null)
const alignLabel = computed(() => ALIGN_LABELS[maItem.value?.alignment] ?? '')

function maValue(row) {
  return row?.ma === null || row?.ma === undefined ? '—' : Number(row.ma).toFixed(2)
}

function deviationText(row) {
  const value = row?.deviationPct
  if (value === null || value === undefined) return '—'
  return `${value > 0 ? '+' : ''}${Number(value).toFixed(2)}%`
}

function deviationClass(row) {
  const value = row?.deviationPct
  if (value === null || value === undefined || value === 0) return 'text-flat'
  return value > 0 ? 'text-up' : 'text-down'
}

function touchText(row) {
  if (row?.ma === null || row?.ma === undefined) return '—'
  return TOUCH_LABELS[row?.touchType] ?? '未到线'
}

function streakText(row) {
  return row?.streakDays === null || row?.streakDays === undefined ? '—' : `${row.streakDays} 天`
}

function toggleMa(window) {
  const index = activeMa.value.indexOf(window)
  if (index >= 0) {
    // 至少留一条，全关掉图上看不出趋势
    if (activeMa.value.length === 1) return
    activeMa.value.splice(index, 1)
  } else {
    activeMa.value.push(window)
    activeMa.value.sort((a, b) => a - b)
  }
  render()
}

function price(value) {
  return value === null || value === undefined ? '—' : Number(value).toFixed(2)
}

const changeText = computed(() => {
  const value = data.value?.latest?.pctChg
  if (value === null || value === undefined) return '—'
  return `${value > 0 ? '+' : ''}${Number(value).toFixed(2)}%`
})

const changeClass = computed(() => {
  const value = data.value?.latest?.pctChg
  if (!value) return 'text-flat'
  return value > 0 ? 'text-up' : 'text-down'
})

/** 顶部主价跟随所选口径，另一个口径降为对照小字——两个数都摆出来，用户不会以为哪里算错了。 */
const isIndex = computed(() => data.value?.kind === 'index')
const adjustLabel = computed(() => (data.value?.adjust === 'raw' ? '不复权价' : '后复权价'))
const otherLabel = computed(() => (data.value?.adjust === 'raw' ? '后复权' : '不复权'))
const otherPrice = computed(() => {
  const latest = data.value?.latest
  if (!latest) return null
  return data.value.adjust === 'raw' ? latest.adjClose : latest.rawClose
})

function onResize() {
  chart?.resize()
}

watch([range, adjust, code], load)
watch(code, () => {
  loadMaPositions()
  loadActivePlans()
})

onMounted(() => {
  load()
  loadMaPositions()
  loadActivePlans()
  window.addEventListener('resize', onResize)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  chart?.dispose()
  chart = null
})
</script>

<template>
  <AppShell>
    <div class="mb-5">
      <Button variant="ghost" size="sm" class="-ml-2 mb-2 text-muted-foreground" @click="router.back()">
        <ArrowLeft class="h-3.5 w-3.5" /> 返回
      </Button>

      <div v-if="data" class="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div class="flex items-center gap-2">
            <h1 class="text-xl font-semibold tracking-tight">{{ data.name || data.code }}</h1>
            <span class="font-mono text-xs text-muted-foreground">{{ data.code }}</span>
            <Badge v-if="isIndex" variant="secondary">指数</Badge>
            <Badge v-if="data.inWatchlist" variant="secondary">自选</Badge>
          </div>
          <!-- 行业归属只露一二级；二级没有独立页，两级都落到所属一级的行业温度页（该页把二级列成清单） -->
          <div v-if="data.industry" class="mt-1.5 flex flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
            <span>一级</span>
            <router-link
              :to="`/industry/${data.industry.sw1Code}`"
              class="font-medium text-foreground underline-offset-2 hover:underline"
              :title="`在行业温度页查看「${data.industry.sw1}」`"
            >{{ data.industry.sw1 }}</router-link>
            <span class="px-0.5 opacity-40">·</span>
            <span>二级</span>
            <router-link
              :to="`/industry/${data.industry.sw1Code}`"
              class="font-medium text-foreground underline-offset-2 hover:underline"
              :title="`在行业温度页查看「${data.industry.sw1}」下的二级行业`"
            >{{ data.industry.sw2 }}</router-link>
          </div>
          <div class="mt-2 flex items-baseline gap-3">
            <span class="font-mono text-2xl font-semibold">{{ price(data.latest.close) }}</span>
            <span class="font-mono text-sm font-medium" :class="changeClass">{{ changeText }}</span>
            <span class="text-xs text-muted-foreground">最近交易日 {{ data.latest.date }}</span>
          </div>
          <p class="mt-1 text-xs text-muted-foreground">
            {{ isIndex ? '指数点位' : adjustLabel
            }}<span v-if="!isIndex && otherPrice !== null"> · {{ otherLabel }} {{ price(otherPrice) }}</span>
          </p>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <Button
            v-if="data && !isIndex"
            size="sm"
            :disabled="hasActivePlan"
            :title="hasActivePlan ? '该标的已有未结束计划' : ''"
            @click="openPlanDialog"
          >
            {{ hasActivePlan ? '已有计划' : '加入计划' }}
          </Button>
          <div v-if="!isIndex" class="flex items-center gap-1 rounded-lg border p-0.5">
            <button
              v-for="item in ADJUSTS"
              :key="item.key"
              class="rounded-md px-3 py-1.5 text-sm transition-colors"
              :class="adjust === item.key ? 'bg-accent font-medium text-accent-foreground' : 'text-muted-foreground hover:text-foreground'"
              @click="adjust = item.key"
            >
              {{ item.label }}
            </button>
          </div>

          <div class="flex items-center gap-1 rounded-lg border p-0.5">
            <button
              v-for="item in RANGES"
              :key="item.key"
              class="rounded-md px-3 py-1.5 text-sm transition-colors"
              :class="range === item.key ? 'bg-accent font-medium text-accent-foreground' : 'text-muted-foreground hover:text-foreground'"
              @click="range = item.key"
            >
              {{ item.label }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <p v-if="error" class="mb-4 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive">
      {{ error }}
    </p>

    <Card>
      <CardContent class="pt-6">
        <div class="mb-3 flex flex-wrap items-center gap-2">
          <span class="mr-1 text-xs text-muted-foreground">均线</span>
          <button
            v-for="window in MA_WINDOWS"
            :key="window"
            class="rounded-full border px-2.5 py-0.5 text-xs transition-colors"
            :class="activeMa.includes(window)
              ? 'border-transparent bg-accent font-medium text-accent-foreground'
              : 'border-border text-muted-foreground hover:text-foreground'"
            @click="toggleMa(window)"
          >
            MA{{ window }}
          </button>
          <span v-if="loading" class="ml-auto flex items-center gap-1.5 text-xs text-muted-foreground">
            <Loader2 class="h-3.5 w-3.5 animate-spin" /> 加载中
          </span>
        </div>

        <div
          v-show="data && data.items.length"
          ref="chartEl"
          class="w-full"
          :style="{ height: `${CHART_HEIGHT}px` }"
        />

        <p v-if="!loading && data && !data.items.length" class="py-16 text-center text-sm text-muted-foreground">
          该标的暂无行情数据。
        </p>
      </CardContent>
    </Card>

    <Card v-if="!isIndex" class="mt-4">
      <CardHeader class="flex-row flex-wrap items-center justify-between space-y-0 pb-2">
        <div class="flex items-center gap-2">
          <CardTitle>均线位置</CardTitle>
          <Badge v-if="alignLabel" variant="secondary">{{ alignLabel }}</Badge>
        </div>
        <span class="text-xs text-muted-foreground">
          {{ maSnapshot ? `最近交易日 ${maSnapshot.tradeDate}` : '后复权口径' }}
        </span>
      </CardHeader>

      <CardContent class="pt-2">
        <p v-if="maLoading" class="py-6 text-center text-sm text-muted-foreground">加载中</p>
        <p v-else-if="maError" class="py-6 text-center text-sm text-destructive">{{ maError }}</p>
        <p v-else-if="!maItem" class="py-6 text-center text-sm text-muted-foreground">
          该标的暂无均线位置数据（当日行情未入库或已停牌）。
        </p>

        <table v-else class="w-full text-sm">
          <thead class="border-b text-xs text-muted-foreground">
            <tr>
              <th class="py-2 text-left font-medium">均线</th>
              <th class="py-2 text-right font-medium">均线值</th>
              <th class="py-2 text-right font-medium">收盘偏离</th>
              <th class="py-2 pl-6 text-left font-medium">今日触及</th>
              <th class="py-2 text-right font-medium">连续同侧天数</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in maItem.mas" :key="row.window" class="border-b last:border-0">
              <td class="py-2 font-mono text-xs">MA{{ row.window }}</td>
              <td class="py-2 text-right font-mono">{{ maValue(row) }}</td>
              <td class="py-2 text-right font-mono" :class="deviationClass(row)">
                {{ deviationText(row) }}
              </td>
              <td class="py-2 pl-6">
                <span :class="TOUCH_TONE[row.touchType] ?? 'text-muted-foreground'">
                  {{ touchText(row) }}
                </span>
                <span v-if="row.ma === null" class="ml-2 text-xs text-muted-foreground">
                  上市不足 {{ row.window }} 个交易日
                </span>
              </td>
              <td class="py-2 text-right font-mono">{{ streakText(row) }}</td>
            </tr>
          </tbody>
        </table>

        <p class="mt-3 text-xs text-muted-foreground">
          后复权口径、收盘数据，次日才可执行 · 日线只有 OHLC，无法还原盘中先后顺序 · 不构成投资建议
        </p>
      </CardContent>
    </Card>

    <div v-if="data" class="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
      <span>{{ data.adjustNote }}</span>
      <span>副图为展示指标，不参与规则求值 · 仅为数据分析，不构成投资建议</span>
    </div>

    <AddPlanDialog
      :open="planDialogOpen"
      :code="code"
      :name="data?.name || ''"
      @close="planDialogOpen = false"
      @created="onPlanCreated"
    />
  </AppShell>
</template>
