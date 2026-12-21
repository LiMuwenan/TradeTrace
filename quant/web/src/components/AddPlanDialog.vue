<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Loader2, X } from 'lucide-vue-next'
import { createPlan, previewPlan } from '../api/client'
import {
  calibrationText,
  calibrationVariant,
  formatGridPrice,
  formatParamValue,
  gridLevelStatusLabel,
  isEnumNumeric,
  loadPlanTemplates,
  planTemplates,
  planTemplatesError,
  planTemplatesLoading,
} from '../lib/plans'
import Badge from './ui/Badge.vue'
import Button from './ui/Button.vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  code: { type: String, default: '' },
  name: { type: String, default: '' },
  initialTemplate: { type: String, default: '' },
})

const emit = defineEmits(['close', 'created'])

const selectedId = ref('')
const formValues = ref({})
const previewResult = ref(null)
const previewing = ref(false)
const previewError = ref('')
const submitting = ref(false)
const submitError = ref('')
const planCapital = ref('')
let autoPreviewTimer = null

const currentTemplate = computed(
  () => planTemplates.value.find((item) => item.id === selectedId.value) || null
)

const isGrid = computed(() => currentTemplate.value?.type === 'grid')
const gridPreview = computed(() => (isGrid.value ? previewResult.value?.grid || null : null))

const resolvedPreviewRows = computed(() => {
  const template = currentTemplate.value
  const values = previewResult.value?.params
  if (!template || !values) return []
  return template.params.map((spec) => ({
    label: spec.label,
    value: formatParamValue(spec, values[spec.name]),
  }))
})

const gridSummaryRows = computed(() => {
  const grid = gridPreview.value
  if (!grid) return []
  return [
    { label: '上沿（触顶线）', value: formatGridPrice(grid.upper) },
    { label: '下沿', value: formatGridPrice(grid.lower) },
    { label: '格距', value: formatGridPrice(grid.step) },
    { label: '格数', value: grid.levelCount ?? '—' },
    { label: 'ATR(14)', value: formatGridPrice(grid.atr) },
    { label: '建计划现价', value: formatGridPrice(grid.currentPrice) },
    {
      label: '首个买入档',
      value: grid.firstBuyLevel
        ? `第 ${grid.firstBuyLevel} 档（${formatGridPrice(grid.firstBuyPrice)}）`
        : '—',
    },
    {
      label: '计划资金',
      value:
        grid.totalBudget !== null && grid.totalBudget !== undefined
          ? `${grid.totalBudget} 元`
          : '—',
    },
    {
      label: '每格预算',
      value:
        grid.perLevelBudget !== null && grid.perLevelBudget !== undefined
          ? `${grid.perLevelBudget} 元`
          : '—',
    },
    {
      label: '单格占比',
      value:
        grid.perLevelPct !== null && grid.perLevelPct !== undefined
          ? `${grid.perLevelPct}%`
          : '—',
    },
  ]
})

function templateDefaults(template) {
  const values = {}
  for (const spec of template?.params || []) {
    values[spec.name] = template.defaults?.[spec.name] ?? spec.default
  }
  return values
}

function clearAutoPreview() {
  if (autoPreviewTimer !== null) {
    clearTimeout(autoPreviewTimer)
    autoPreviewTimer = null
  }
}

function selectTemplate(template) {
  if (!template || template.id === selectedId.value) return
  clearAutoPreview()
  selectedId.value = template.id
  formValues.value = templateDefaults(template)
  if (template.type !== 'grid') planCapital.value = ''
  previewResult.value = null
  previewError.value = ''
  submitError.value = ''
  if (template.type === 'grid') scheduleAutoPreview()
}

function preferTemplate() {
  if (!planTemplates.value.length) return
  const preferred = planTemplates.value.find((item) => item.id === props.initialTemplate)
  selectTemplate(preferred || planTemplates.value[0])
}

async function loadTemplates() {
  const loaded = await loadPlanTemplates(true)
  if (loaded || planTemplates.value.length) preferTemplate()
}

function optionValue(spec, option) {
  return isEnumNumeric(spec) ? Number(option) : option
}

function scheduleAutoPreview() {
  clearAutoPreview()
  if (!isGrid.value) return
  autoPreviewTimer = setTimeout(() => {
    autoPreviewTimer = null
    runPreview(true)
  }, 400)
}

function onParamChange() {
  previewResult.value = null
  previewError.value = ''
  if (isGrid.value) scheduleAutoPreview()
}

function onPlanCapitalChange() {
  previewResult.value = null
  previewError.value = ''
  if (isGrid.value) scheduleAutoPreview()
}

function collectParams() {
  const template = currentTemplate.value
  if (!template) return { error: '请先选择交易计划模板' }
  const params = {}
  for (const spec of template.params) {
    const raw = formValues.value[spec.name]
    if (spec.type === 'enum') {
      if (raw === '' || raw === null || raw === undefined) {
        return { error: `${spec.label}不能为空` }
      }
      params[spec.name] = raw
      continue
    }
    const numeric = Number(raw)
    if (raw === '' || raw === null || raw === undefined || !Number.isFinite(numeric)) {
      return { error: `${spec.label}必须填写数字` }
    }
    if (spec.type === 'int' && !Number.isInteger(numeric)) {
      return { error: `${spec.label}必须是整数` }
    }
    if (spec.min !== null && spec.min !== undefined && numeric < spec.min) {
      return { error: `${spec.label}不得小于 ${spec.min}` }
    }
    if (spec.max !== null && spec.max !== undefined && numeric > spec.max) {
      return { error: `${spec.label}不得大于 ${spec.max}` }
    }
    params[spec.name] = numeric
  }
  return { params }
}

function collectPlanCapital() {
  if (!isGrid.value) return { capital: null }
  const raw = planCapital.value
  if (raw === '' || raw === null || raw === undefined) {
    return { error: '计划资金必填（元）' }
  }
  const numeric = Number(raw)
  if (!Number.isFinite(numeric)) {
    return { error: '计划资金必须是数字（元）' }
  }
  if (numeric <= 0) {
    return { error: '计划资金必须大于 0（元）' }
  }
  return { capital: numeric }
}

async function runPreview(auto = false) {
  if (!currentTemplate.value) return
  const { params, error } = collectParams()
  if (error) {
    previewError.value = error
    previewResult.value = null
    return
  }
  const payload = {
    code: props.code,
    template: currentTemplate.value.id,
    params,
  }
  if (isGrid.value) {
    const capital = collectPlanCapital()
    if (capital.error) {
      if (auto) {
        previewError.value = ''
        previewResult.value = null
        return
      }
      previewError.value = capital.error
      previewResult.value = null
      return
    }
    payload.planCapital = capital.capital
  }
  if (previewing.value && auto) {
    scheduleAutoPreview()
    return
  }
  previewing.value = true
  previewError.value = ''
  submitError.value = ''
  try {
    previewResult.value = await previewPlan(payload)
  } catch (err) {
    previewResult.value = null
    previewError.value = err.message
  } finally {
    previewing.value = false
  }
}

async function submit() {
  if (!currentTemplate.value || submitting.value) return
  const { params, error } = collectParams()
  if (error) {
    submitError.value = error
    return
  }
  const payload = {
    code: props.code,
    template: currentTemplate.value.id,
    params,
  }
  if (isGrid.value) {
    const capital = collectPlanCapital()
    if (capital.error) {
      submitError.value = capital.error
      return
    }
    payload.planCapital = capital.capital
  }
  submitting.value = true
  submitError.value = ''
  let created = null
  try {
    created = await createPlan(payload)
  } catch (err) {
    submitError.value = err.message
  } finally {
    submitting.value = false
  }
  if (created) {
    emit('created', created)
    close()
  }
}

function close() {
  if (submitting.value) return
  clearAutoPreview()
  emit('close')
}

onBeforeUnmount(clearAutoPreview)

watch(
  () => props.open,
  (open) => {
    if (!open) return
    clearAutoPreview()
    selectedId.value = ''
    formValues.value = {}
    planCapital.value = ''
    previewResult.value = null
    previewError.value = ''
    submitError.value = ''
    loadTemplates()
  }
)
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-overlay/40 p-4"
      @click.self="close"
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="加入交易计划"
        class="my-4 w-full max-w-2xl rounded-xl border bg-card text-card-foreground shadow-lg"
      >
        <div class="flex items-start justify-between gap-3 border-b px-5 py-4">
          <div>
            <h2 class="text-base font-semibold">加入交易计划</h2>
            <p class="mt-1 text-sm text-muted-foreground">
              <span class="font-mono text-xs">{{ code }}</span>
              <span v-if="name" class="ml-1.5">{{ name }}</span>
            </p>
          </div>
          <button
            type="button"
            class="rounded-md p-1 text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
            aria-label="关闭"
            :disabled="submitting"
            @click="close"
          >
            <X class="h-4 w-4" />
          </button>
        </div>

        <div class="space-y-5 px-5 py-4">
          <div>
            <div class="mb-2 flex items-center justify-between">
              <p class="text-sm font-medium">选择模板</p>
              <span class="text-xs text-muted-foreground">计划标的不会自动加入自选</span>
            </div>

            <p v-if="planTemplatesLoading && !planTemplates.length" class="text-sm text-muted-foreground">
              模板加载中…
            </p>
            <div
              v-else-if="planTemplatesError && !planTemplates.length"
              class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
            >
              <span>{{ planTemplatesError }}</span>
              <button type="button" class="text-xs underline underline-offset-2" @click="loadTemplates">重试</button>
            </div>
            <p v-else-if="!planTemplates.length" class="text-sm text-muted-foreground">
              当前没有可用的交易计划模板。
            </p>

            <div v-else class="space-y-2">
              <button
                v-for="template in planTemplates"
                :key="template.id"
                type="button"
                class="w-full rounded-lg border p-3 text-left transition-colors"
                :class="
                  template.id === selectedId
                    ? 'border-primary bg-accent/60'
                    : 'border-border hover:bg-secondary/60'
                "
                :disabled="submitting"
                @click="selectTemplate(template)"
              >
                <div class="flex flex-wrap items-center gap-2">
                  <span class="text-sm font-medium">{{ template.label }}</span>
                  <Badge variant="outline">{{ template.typeLabel }}</Badge>
                  <Badge :variant="calibrationVariant(template.calibration)" class="ml-auto">
                    {{ calibrationText(template.calibration, { template: true }) }}
                  </Badge>
                </div>
                <p class="mt-1 text-xs leading-relaxed text-muted-foreground">{{ template.description }}</p>
              </button>
            </div>
          </div>

          <div v-if="currentTemplate">
            <div v-if="isGrid" class="mb-4">
              <label for="plan-capital" class="mb-1 block text-xs font-medium">
                计划资金
                <span class="font-normal text-muted-foreground">（元）</span>
                <span class="ml-0.5 text-destructive">*</span>
              </label>
              <input
                id="plan-capital"
                v-model="planCapital"
                type="number"
                min="0.01"
                step="100"
                placeholder="例如 20000"
                class="h-10 w-full rounded-lg border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1"
                :disabled="submitting"
                @input="onPlanCapitalChange"
              />
              <p class="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                必填。计划资金按格数等分每格预算，每档股数按 100 股向下取整；quant 不读取、不推算账户现金，不出现「占总资产比例」。
              </p>
            </div>
            <div class="mb-2 flex items-center justify-between">
              <p class="text-sm font-medium">参数</p>
              <span class="text-xs text-muted-foreground">默认取模板默认值，可按标的调整</span>
            </div>
            <div class="grid gap-x-4 gap-y-3 sm:grid-cols-2">
              <div v-for="spec in currentTemplate.params" :key="spec.name">
                <label :for="`plan-param-${spec.name}`" class="mb-1 block text-xs font-medium">
                  {{ spec.label }}
                  <span v-if="spec.unit" class="font-normal text-muted-foreground">（{{ spec.unit }}）</span>
                </label>
                <select
                  v-if="spec.type === 'enum'"
                  :id="`plan-param-${spec.name}`"
                  v-model="formValues[spec.name]"
                  class="h-10 w-full rounded-lg border border-input bg-background px-2 text-sm"
                  :disabled="submitting"
                  @change="onParamChange"
                >
                  <option
                    v-for="option in spec.options || []"
                    :key="String(option)"
                    :value="optionValue(spec, option)"
                  >
                    {{ formatParamValue(spec, option) }}
                  </option>
                </select>
                <input
                  v-else
                  :id="`plan-param-${spec.name}`"
                  v-model.number="formValues[spec.name]"
                  type="number"
                  :min="spec.min ?? undefined"
                  :max="spec.max ?? undefined"
                  :step="spec.step ?? (spec.type === 'int' ? 1 : 0.1)"
                  class="h-10 w-full rounded-lg border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1"
                  :disabled="submitting"
                  @input="onParamChange"
                />
                <p class="mt-1 text-[11px] leading-relaxed text-muted-foreground">{{ spec.help }}</p>
              </div>
            </div>
          </div>

          <div
            v-if="previewResult && !isGrid"
            class="rounded-lg border border-success bg-success-soft px-3 py-2.5 text-sm text-success"
          >
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-medium">参数预检通过</span>
              <Badge :variant="calibrationVariant(previewResult.calibration)">
                {{ calibrationText(previewResult.calibration, { template: true }) }}
              </Badge>
              <span class="text-xs">{{ previewResult.templateLabel }}</span>
            </div>
            <dl class="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-3">
              <div v-for="row in resolvedPreviewRows" :key="row.label">
                <dt class="inline text-success/80">{{ row.label }}：</dt>
                <dd class="inline font-mono">{{ row.value }}</dd>
              </div>
            </dl>
          </div>

          <div
            v-if="gridPreview"
            class="rounded-lg border px-3 py-2.5 text-sm"
            :class="
              gridPreview.ok
                ? 'border-success bg-success-soft text-success'
                : 'border-destructive bg-background text-destructive'
            "
          >
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-medium">{{ gridPreview.ok ? '网格预览通过' : '网格预览未通过' }}</span>
              <Badge :variant="calibrationVariant(previewResult.calibration)">
                {{ calibrationText(previewResult.calibration, { template: true }) }}
              </Badge>
              <span class="text-xs">{{ previewResult.templateLabel }}</span>
            </div>
            <dl class="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-3">
              <div v-for="row in gridSummaryRows" :key="row.label">
                <dt class="inline opacity-80">{{ row.label }}：</dt>
                <dd class="inline font-mono">{{ row.value }}</dd>
              </div>
            </dl>
            <p v-if="gridPreview.asOfDate" class="mt-1.5 text-[11px] opacity-80">
              价格口径：{{ gridPreview.priceBasis || '后复权' }} · 数据截至 {{ gridPreview.asOfDate }}；上沿同时是触顶线，突破按收盘价判定。
            </p>
            <ul v-if="gridPreview.errors?.length" class="mt-2 space-y-1 text-xs">
              <li v-for="(message, index) in gridPreview.errors" :key="index">· {{ message }}</li>
            </ul>
            <div v-if="gridPreview.levels?.length" class="mt-3 overflow-x-auto rounded-lg border border-border">
              <table class="w-full text-left text-xs">
                <thead>
                  <tr class="border-b border-border">
                    <th class="px-2 py-1.5 font-medium">档位</th>
                    <th class="px-2 py-1.5 font-medium">价位（{{ gridPreview.priceBasis || '后复权' }}）</th>
                    <th class="px-2 py-1.5 font-medium">每档股数</th>
                    <th class="px-2 py-1.5 font-medium">格位状态</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="level in gridPreview.levels"
                    :key="level.level"
                    class="border-b border-border last:border-b-0"
                    :class="level.level === gridPreview.firstBuyLevel ? 'font-medium' : ''"
                  >
                    <td class="px-2 py-1.5">
                      第 {{ level.level }} 档
                      <span v-if="level.level === gridPreview.firstBuyLevel">（首个买入档）</span>
                    </td>
                    <td class="px-2 py-1.5 font-mono">{{ formatGridPrice(level.price) }}</td>
                    <td class="px-2 py-1.5">{{ level.shares }} 股</td>
                    <td class="px-2 py-1.5">{{ gridLevelStatusLabel(level.status) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-if="gridPreview.ok" class="mt-2 text-[11px] opacity-80">
              空仓起步、无初始底仓；首个买入档为现价下方最近的一档（现价恰落档位时取该档）。
            </p>
          </div>

          <p
            v-if="previewError"
            class="rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
          >
            {{ previewError }}
          </p>
          <p
            v-if="submitError"
            class="rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
          >
            {{ submitError }}
          </p>
        </div>

        <div class="flex flex-wrap items-center justify-between gap-2 border-t px-5 py-3.5">
          <p class="text-[11px] text-muted-foreground">仅记录规则与计划状态，不构成投资建议，不提供下单入口。</p>
          <div class="flex items-center gap-2">
            <Button variant="ghost" size="sm" :disabled="submitting" @click="close">取消</Button>
            <Button
              variant="outline"
              size="sm"
              :disabled="!currentTemplate || previewing || submitting"
              @click="runPreview(false)"
            >
              <Loader2 v-if="previewing" class="h-3.5 w-3.5 animate-spin" />
              {{ previewing ? '预检中…' : isGrid ? '刷新网格预览' : '预检参数' }}
            </Button>
            <Button size="sm" :disabled="!currentTemplate || submitting || previewing" @click="submit">
              <Loader2 v-if="submitting" class="h-3.5 w-3.5 animate-spin" />
              {{ submitting ? '创建中…' : '创建计划' }}
            </Button>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>
