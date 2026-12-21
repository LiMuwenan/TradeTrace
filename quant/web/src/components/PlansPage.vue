<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ChevronLeft, ChevronRight, ClipboardList, RefreshCw } from 'lucide-vue-next'
import { fetchPlans } from '../api/client'
import {
  STATUS_FILTERS,
  STATUS_LABELS,
  STATUS_VARIANTS,
  calibrationText,
  calibrationVariant,
  entrySourceText,
  findTemplate,
  loadPlanTemplates,
  planKeyHint,
} from '../lib/plans'
import AppShell from './AppShell.vue'
import Badge from './ui/Badge.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'

const route = useRoute()
const router = useRouter()

const PAGE_SIZE = 20

const items = ref([])
const total = ref(0)
const page = ref(1)
const status = ref('')
const loading = ref(false)
const error = ref('')

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))
const activeFilterLabel = computed(
  () => STATUS_FILTERS.find((item) => item.value === status.value)?.label || '全部'
)

function queryStatus() {
  const raw = Array.isArray(route.query.status) ? route.query.status[0] : route.query.status
  return STATUS_FILTERS.some((item) => item.value === String(raw || '')) ? String(raw || '') : ''
}

function queryPage() {
  const raw = Array.isArray(route.query.page) ? route.query.page[0] : route.query.page
  const parsed = Number(raw)
  return Number.isInteger(parsed) && parsed >= 1 ? parsed : 1
}

function syncUrl() {
  const query = {}
  if (status.value) query.status = status.value
  if (page.value > 1) query.page = String(page.value)
  const current = {
    status: route.query.status ? String(route.query.status) : '',
    page: route.query.page ? String(route.query.page) : '',
  }
  if (current.status === (query.status || '') && current.page === (query.page || '')) return
  router.replace({ path: '/plans', query })
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await fetchPlans({
      status: status.value || undefined,
      page: page.value,
      pageSize: PAGE_SIZE,
    })
    items.value = data.items || []
    total.value = data.total || 0
  } catch (err) {
    items.value = []
    total.value = 0
    error.value = err.message
  } finally {
    loading.value = false
  }
}

function selectStatus(value) {
  if (status.value === value) return
  status.value = value
  page.value = 1
  syncUrl()
  load()
}

function goPage(delta) {
  const next = page.value + delta
  if (next < 1 || next > totalPages.value) return
  page.value = next
  syncUrl()
  load()
}

function refresh() {
  loadPlanTemplates(true)
  load()
}

function templateCalibration(plan) {
  return findTemplate(plan.template)?.calibration || null
}

function createdAt(plan) {
  return String(plan.createdAt || '').slice(0, 10) || plan.createdDate || '—'
}

watch(
  () => route.query,
  () => {
    const nextStatus = queryStatus()
    const nextPage = queryPage()
    if (nextStatus === status.value && nextPage === page.value) return
    status.value = nextStatus
    page.value = nextPage
    load()
  }
)

onMounted(() => {
  status.value = queryStatus()
  page.value = queryPage()
  loadPlanTemplates()
  load()
})
</script>

<template>
  <AppShell>
    <div class="mb-6 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold tracking-tight">交易计划</h1>
        <p class="mt-1 text-sm text-muted-foreground">
          共 {{ total }} 张计划 · 当前筛选：{{ activeFilterLabel }}
        </p>
      </div>
      <Button variant="outline" size="sm" :disabled="loading" @click="refresh">
        <RefreshCw class="h-3.5 w-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
      </Button>
    </div>

    <div class="mb-4 flex flex-wrap gap-2 border-b pb-3">
      <button
        v-for="filter in STATUS_FILTERS"
        :key="filter.value"
        type="button"
        class="rounded-lg px-3 py-1.5 text-sm transition-colors"
        :class="
          filter.value === status
            ? 'bg-accent font-medium text-accent-foreground'
            : 'text-muted-foreground hover:bg-secondary hover:text-foreground'
        "
        @click="selectStatus(filter.value)"
      >
        {{ filter.label }}
      </button>
    </div>

    <p
      v-if="error"
      class="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
    >
      <span>{{ error }}</span>
      <button type="button" class="text-xs underline underline-offset-2" @click="load">重试</button>
    </p>

    <Card>
      <div v-if="loading && items.length === 0" class="space-y-3 p-5">
        <div v-for="index in 6" :key="index" class="h-9 animate-pulse rounded bg-secondary" />
      </div>

      <div v-else-if="!loading && items.length === 0 && !error" class="flex flex-col items-center gap-2 p-12 text-center">
        <ClipboardList class="h-7 w-7 text-muted-foreground" />
        <p class="text-sm font-medium">
          {{ status ? `没有${activeFilterLabel}的计划` : '还没有交易计划' }}
        </p>
        <p class="text-xs text-muted-foreground">
          {{ status ? '试试切换到其他状态或查看全部。' : '可在股票筛选命中行、自选条目或个股详情页点「加入计划」。' }}
        </p>
      </div>

      <div v-else-if="items.length" class="overflow-x-auto">
        <table class="w-full min-w-[900px] text-sm">
          <thead class="border-b bg-secondary text-xs text-muted-foreground">
            <tr>
              <th class="px-4 py-2.5 text-left font-medium">代码 / 名称</th>
              <th class="px-4 py-2.5 text-left font-medium">模板</th>
              <th class="px-4 py-2.5 text-left font-medium">状态</th>
              <th class="px-4 py-2.5 text-left font-medium">入场日</th>
              <th class="px-4 py-2.5 text-left font-medium">建档日</th>
              <th class="px-4 py-2.5 text-left font-medium">关键提示</th>
              <th class="px-4 py-2.5 text-right font-medium"></th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in items"
              :key="item.id"
              class="cursor-pointer border-b transition-colors last:border-b-0 hover:bg-accent/40"
              @click="router.push(`/plans/${item.id}`)"
            >
              <td class="whitespace-nowrap px-4 py-3">
                <span class="font-mono text-xs text-primary">{{ item.code }}</span>
                <span class="ml-2">{{ item.name || '—' }}</span>
              </td>
              <td class="whitespace-nowrap px-4 py-3">
                <span>{{ item.templateLabel || item.template }}</span>
                <Badge
                  v-if="templateCalibration(item)"
                  :variant="calibrationVariant(templateCalibration(item))"
                  class="ml-1.5"
                >
                  {{ calibrationText(templateCalibration(item), { template: true }) }}
                </Badge>
              </td>
              <td class="whitespace-nowrap px-4 py-3">
                <Badge :variant="STATUS_VARIANTS[item.status] || 'secondary'">
                  {{ item.statusLabel || STATUS_LABELS[item.status] || item.status }}
                </Badge>
              </td>
              <td class="whitespace-nowrap px-4 py-3 font-mono text-xs">
                <template v-if="item.entryDate">
                  {{ item.entryDate }}
                  <span class="ml-1 font-sans text-muted-foreground">{{ entrySourceText(item.entrySource) }}</span>
                </template>
                <span v-else class="text-muted-foreground">—</span>
              </td>
              <td class="whitespace-nowrap px-4 py-3 font-mono text-xs text-muted-foreground">
                {{ createdAt(item) }}
              </td>
              <td class="px-4 py-3 text-xs text-muted-foreground">{{ planKeyHint(item) }}</td>
              <td class="whitespace-nowrap px-4 py-3 text-right text-xs text-muted-foreground">
                <ChevronRight class="ml-auto h-4 w-4" />
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div
        v-if="total > PAGE_SIZE"
        class="flex items-center justify-between border-t px-4 py-3 text-xs text-muted-foreground"
      >
        <span>第 {{ page }} / {{ totalPages }} 页</span>
        <div class="flex gap-2">
          <Button variant="outline" size="sm" :disabled="page <= 1 || loading" @click="goPage(-1)">
            <ChevronLeft class="h-3.5 w-3.5" /> 上一页
          </Button>
          <Button variant="outline" size="sm" :disabled="page >= totalPages || loading" @click="goPage(1)">
            下一页 <ChevronRight class="h-3.5 w-3.5" />
          </Button>
        </div>
      </div>
    </Card>

    <p class="mt-4 rounded-lg bg-secondary/50 px-3 py-2 text-xs text-muted-foreground">
      交易计划用于按纪律跟踪候选与持仓，仅基于收盘数据，不构成投资建议；quant 只读行情，不提供下单或委托入口。
    </p>
  </AppShell>
</template>
