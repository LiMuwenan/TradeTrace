<script>
// 说明里的术语会跳到 /glossary，用户填了一半的表单要在回来时还在。
// 放在普通 <script> 的模块作用域：<script setup> 顶层的变量每个组件实例都会重新初始化。
let formStash = null
</script>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { ChevronDown, Loader2, Pencil, Plus, Power, RefreshCw, X } from 'lucide-vue-next'
import { createRule, fetchGlossary, fetchRules, setRuleEnabled, updateRule } from '../api/client'
import { ruleTypes, ruleTypesError, ruleTypesLoading, loadRuleTypes, ruleTypeLabel } from '../lib/ruleTypes'
import { cn } from '../lib/utils'
import AppShell from './AppShell.vue'
import GlossaryText from './GlossaryText.vue'
import Badge from './ui/Badge.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'
import CardContent from './ui/CardContent.vue'
import CardDescription from './ui/CardDescription.vue'
import CardHeader from './ui/CardHeader.vue'
import CardTitle from './ui/CardTitle.vue'
import Input from './ui/Input.vue'

const items = ref([])
const loading = ref(false)
const error = ref('')

// 术语表只用于把说明里的「量比」「回撤」链到锚点；拿不到就按纯文本渲染，不影响建规则
const glossary = ref([])

const showForm = ref(false)
const editing = ref(null)
const saving = ref(false)
const formError = ref('')
const busyId = ref(null)
const busyText = ref('')

const form = reactive(blank())

function blank() {
  return { type: 'ma_cross', name: '', scope: 'watchlist', scopeCode: '', window: 20, threshold: null }
}

const isEditing = computed(() => editing.value !== null)
const metaByType = computed(() => Object.fromEntries(ruleTypes.value.map((item) => [item.type, item])))
const currentMeta = computed(() => metaByType.value[form.type] ?? null)
// 类型下拉：说明接口的类型在前，列表里已有的类型补在后；接口失败时至少还能选到现有规则的类型
const typeOptions = computed(() => {
  const options = ruleTypes.value.map((item) => ({ value: item.type, label: item.label }))
  const known = new Set(options.map((option) => option.value))
  for (const rule of items.value) {
    if (known.has(rule.type)) continue
    options.push({ value: rule.type, label: rule.typeLabel || rule.type })
    known.add(rule.type)
  }
  if (form.type && !known.has(form.type)) options.push({ value: form.type, label: form.type })
  return options
})
/**
 * 阈值输入是否显示：由 `thresholdRole === null` 决定，不再在前端写死类型名单。
 * 元数据没拿到时（加载中或失败）编辑已有规则看它本来有没有阈值；新建时先不显示，
 * 失败后显示为可选输入，留空即按「不需要阈值」提交，是否必填交给后端判定。
 */
const needsThreshold = computed(() => {
  if (currentMeta.value) return currentMeta.value.thresholdRole !== null
  if (isEditing.value) return form.threshold !== null
  return Boolean(ruleTypesError.value)
})
const windowParam = computed(() => paramOf(currentMeta.value, 'window'))
const thresholdParam = computed(() => paramOf(currentMeta.value, 'threshold'))
// 说明区固定四行，缺哪项由后端决定，前端不按 type 分支拼文案
const explainRows = computed(() => {
  const meta = currentMeta.value
  if (!meta) return []
  return [
    { label: '时间窗', text: meta.windowRole },
    { label: '阈值', text: meta.thresholdRole || '不需要阈值' },
    { label: '数据', text: meta.dataNeeded },
    { label: '不适用', text: meta.notFor },
  ]
})

function paramOf(meta, name) {
  return (meta?.params ?? []).find((param) => param.name === name) ?? null
}

// 卡片展开态用 id 集合记录：展开一条不影响另一条，收起只影响自己
const expandedIds = ref(new Set())

function isExpanded(id) {
  return expandedIds.value.has(id)
}

function toggleExplain(id) {
  const next = new Set(expandedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedIds.value = next
}

/**
 * 展开里显示这条规则的实际参数取值（不是类型默认值）。
 * 没有值的参数（如无阈值类型的 threshold）直接不出现，不显示「—」占位。
 */
function paramLines(rule, meta) {
  return (meta?.params ?? [])
    .map((param) => {
      const value = rule[param.name]
      if (value === null || value === undefined) return ''
      const shown = param.unit === '%' ? `${value}%` : `${value} ${param.unit}`
      return `${param.label} ${shown}`
    })
    .filter(Boolean)
}

// 说明里的术语会跳到 /glossary；离开时暂存表单，回来时放回去
onBeforeRouteLeave((to) => {
  if (to.path === '/glossary' && showForm.value) {
    formStash = { ...form, editingId: editing.value }
  }
})
async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await fetchRules()
    items.value = data.items
  } catch (err) {
    error.value = err.message
    items.value = []
  } finally {
    loading.value = false
  }
}

/** 类型说明与术语表分开降级：说明失败不拖累下拉与表单，术语失败只影响文字里的链接。 */
async function loadTypes(force = false) {
  await loadRuleTypes(force)
  try {
    const data = await fetchGlossary()
    glossary.value = data.items ?? []
  } catch {
    glossary.value = []
  }
}

function openCreate() {
  Object.assign(form, blank())
  form.window = windowParam.value?.default ?? form.window
  editing.value = null
  formError.value = ''
  showForm.value = true
}

function openEdit(rule) {
  Object.assign(form, {
    type: rule.type,
    name: rule.name,
    scope: rule.scope,
    scopeCode: rule.scopeCode || '',
    window: rule.window,
    threshold: rule.threshold,
  })
  editing.value = rule.id
  formError.value = ''
  showForm.value = true
}

function closeForm() {
  showForm.value = false
  editing.value = null
  formError.value = ''
}

function onTypeChange() {
  // 换类型时把时间窗换成该类型的常规起点，避免留着上一个类型的残留值
  if (!isEditing.value) {
    form.window = windowParam.value?.default ?? 20
    form.threshold = null
  }
}

function validate() {
  if (!form.name.trim()) return '请填写规则名称'
  const minWindow = windowParam.value?.min ?? 2
  if (!Number.isInteger(Number(form.window)) || Number(form.window) < minWindow) return `时间窗不得小于 ${minWindow}`
  if (needsThreshold.value) {
    const raw = form.threshold
    const leftBlank = raw === null || raw === ''
    // 元数据没拿到时不知道这条规则要不要阈值，留空就交给后端判定，不在这里拦住建规则
    if (leftBlank && currentMeta.value) return '请填写阈值'
    if (!leftBlank) {
      const value = Number(raw)
      if (Number.isNaN(value)) return '阈值必须是数字'
      if (value <= 0) return '阈值必须大于 0'
      // 上限由接口的 params.max 给（超跌 100%），不在前端按类型写死
      const maximum = thresholdParam.value?.max
      if (maximum !== null && maximum !== undefined && value > maximum) {
        return `阈值不得大于 ${maximum}${thresholdParam.value.unit}`
      }
    }
  }
  if (form.scope === 'single' && !form.scopeCode.trim()) return '选择「指定单只」时必须填写标的代码'
  return ''
}

async function submit() {
  formError.value = validate()
  if (formError.value) return

  saving.value = true
  try {
    const window = Number(form.window)
    const threshold = needsThreshold.value && form.threshold !== null && form.threshold !== ''
      ? Number(form.threshold)
      : null
    let data = null
    if (isEditing.value) {
      await updateRule(editing.value, { name: form.name.trim(), window, threshold })
    } else {
      // 新建会先做静默回放，按钮上的提示要让用户知道这一下会等几秒
      busyText.value = '正在按历史数据计算触发状态，请稍候…'
      data = await createRule({
        type: form.type,
        name: form.name.trim(),
        scope: form.scope,
        scopeCode: form.scope === 'single' ? form.scopeCode.trim() : null,
        window,
        threshold,
      })
    }
    closeForm()
    await load()
    // 回放失败时规则已建好但仍是停用态，得把原因说出来，不能让用户以为已经生效
    if (data?.replay?.error) {
      error.value = `规则已保存但未启用：${data.replay.error}。可在列表里重试启用。`
    }
  } catch (err) {
    formError.value = err.message
  } finally {
    saving.value = false
    busyText.value = ''
  }
}

async function toggle(rule) {
  busyId.value = rule.id
  busyText.value = rule.enabled ? '正在收尾当前触发状态…' : '正在回放历史状态，请稍候…'
  error.value = ''
  try {
    const data = await setRuleEnabled(rule.id, !rule.enabled)
    await load()
    if (data?.replay?.error) {
      error.value = `未能启用：${data.replay.error}。规则仍为停用态，可稍后重试。`
    }
  } catch (err) {
    error.value = err.message
  } finally {
    busyId.value = null
    busyText.value = ''
  }
}

function paramText(rule) {
  if (rule.type === 'oversold') return `${rule.window} 日 · 阈值 ${rule.threshold}%`
  if (rule.type === 'volume_surge') return `${rule.window} 日均量 · 量比 ≥ ${rule.threshold}`
  if (rule.type === 'volume_shrink') return `${rule.window} 日均量 · 量比 ≤ ${rule.threshold}`
  if (rule.type === 'breakout') return `${rule.window} 日最高`
  return `${rule.window} 日均线`
}

function scopeText(rule) {
  return rule.scope === 'single' ? `${rule.scopeLabel} · ${rule.scopeCode}` : `${rule.scopeLabel}（${rule.scopeCount} 只）`
}

onMounted(() => {
  // 只有从术语页返回时才恢复草稿：此刻浏览器历史里的「前进」目标正是术语页。
  // 其他路径进来一律丢弃，避免旧草稿突然冒出来。
  const fromGlossary = String(window.history.state?.forward || '').startsWith('/glossary')
  if (formStash && fromGlossary) {
    const { editingId, ...values } = formStash
    Object.assign(form, values)
    editing.value = editingId ?? null
    showForm.value = true
  }
  formStash = null
  load()
  loadTypes()
})
</script>

<template>
  <AppShell>
    <div class="mb-6 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold tracking-tight">规则</h1>
        <p class="mt-1 text-sm text-muted-foreground">
          共 {{ items.length }} 条，{{ items.filter((r) => r.enabled).length }} 条启用中
        </p>
      </div>
      <div class="flex items-center gap-2">
        <Button variant="outline" size="sm" :disabled="loading" @click="load">
          <RefreshCw class="h-3.5 w-3.5" :class="loading ? 'animate-spin' : ''" /> 刷新
        </Button>
        <Button size="sm" :disabled="saving" @click="openCreate">
          <Plus class="h-3.5 w-3.5" /> 新建规则
        </Button>
      </div>
    </div>

    <p v-if="error" class="mb-4 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive">
      {{ error }}
    </p>

    <Card v-if="showForm" class="mb-4">
      <CardHeader class="flex-row items-start justify-between space-y-0">
        <div>
          <CardTitle>{{ isEditing ? '修改规则' : '新建规则' }}</CardTitle>
          <CardDescription class="mt-1">
            {{ isEditing
              ? '改时间窗或阈值会先收尾当前触发状态，新参数从下一个求值日起算'
              : '创建后会先按历史行情回放一遍，把触发状态算到昨天' }}
          </CardDescription>
        </div>
        <Button variant="ghost" size="icon" :disabled="saving" @click="closeForm">
          <X class="h-4 w-4" />
        </Button>
      </CardHeader>
      <CardContent>
        <div class="grid gap-4 sm:grid-cols-2">
          <div>
            <label class="mb-1 block text-xs text-muted-foreground" for="rule-type">规则类型</label>
            <select
              id="rule-type"
              v-model="form.type"
              :disabled="isEditing"
              class="h-10 w-full rounded-lg border border-input bg-background px-2 text-sm disabled:opacity-60"
              @change="onTypeChange"
            >
              <option v-for="option in typeOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
            </select>
            <p v-if="isEditing" class="mt-1 text-xs text-muted-foreground">类型不可修改，需要换类型请新建</p>
          </div>

          <div>
            <label class="mb-1 block text-xs text-muted-foreground" for="rule-name">名称</label>
            <Input id="rule-name" v-model="form.name" placeholder="例如：均线 20 日上穿" />
          </div>
        </div>

        <!-- 选定类型后的现场说明：判定式、窗口口径、参数语义与不适用场景都来自后端 -->
        <section class="mt-4 rounded-lg border bg-secondary/40 px-4 py-3">
          <div class="flex items-center justify-between gap-2">
            <p class="text-sm font-medium">怎么判定</p>
            <span v-if="ruleTypesLoading" class="text-xs text-muted-foreground">说明加载中…</span>
            <button
              v-else-if="ruleTypesError"
              type="button"
              class="text-xs underline underline-offset-2 hover:text-foreground"
              @click="loadTypes(true)"
            >
              重试
            </button>
          </div>

          <p v-if="ruleTypesError" class="mt-2 text-sm text-destructive">
            说明加载失败，可重试
          </p>

          <template v-else-if="currentMeta">
            <p class="mt-2 text-sm font-medium">{{ currentMeta.what }}</p>
            <p class="mt-1 text-sm">
              <GlossaryText :text="currentMeta.how" :terms="glossary" />
            </p>

            <div class="mt-3 space-y-1 text-xs text-muted-foreground">
              <p v-for="row in explainRows" :key="row.label">
                <span class="font-medium text-foreground/70">{{ row.label }}：</span>
                <GlossaryText :text="row.text" :terms="glossary" />
              </p>
            </div>

            <ul class="mt-2 list-disc space-y-1 pl-4 text-xs text-muted-foreground">
              <li v-for="(caveat, index) in currentMeta.caveats" :key="`caveat-${index}`">
                <GlossaryText :text="caveat" :terms="glossary" />
              </li>
            </ul>

            <p class="mt-2 text-xs text-muted-foreground">
              <GlossaryText :text="currentMeta.example.text" :terms="glossary" />
            </p>
          </template>
        </section>

        <div class="mt-4 grid gap-4 sm:grid-cols-2">
          <div v-if="!isEditing">
            <label class="mb-1 block text-xs text-muted-foreground" for="rule-scope">标的范围</label>
            <select
              id="rule-scope"
              v-model="form.scope"
              class="h-10 w-full rounded-lg border border-input bg-background px-2 text-sm"
            >
              <option value="watchlist">全部自选</option>
              <option value="single">指定单只</option>
            </select>
          </div>

          <div v-if="!isEditing && form.scope === 'single'">
            <label class="mb-1 block text-xs text-muted-foreground" for="rule-code">标的代码</label>
            <Input id="rule-code" v-model="form.scopeCode" placeholder="sh.600000" />
          </div>

          <div>
            <label class="mb-1 block text-xs text-muted-foreground" for="rule-window">
              时间窗（{{ windowParam?.unit || '交易日' }}）
            </label>
            <Input
              id="rule-window"
              v-model="form.window"
              type="number"
              :min="windowParam?.min ?? 2"
              :step="windowParam?.step ?? 1"
            />
            <p v-if="windowParam" class="mt-1 text-xs text-muted-foreground">{{ windowParam.help }}</p>
          </div>

          <div v-if="needsThreshold">
            <label class="mb-1 block text-xs text-muted-foreground" for="rule-threshold">
              阈值{{ thresholdParam ? `（${thresholdParam.unit}）` : '（可选）' }}
            </label>
            <Input
              id="rule-threshold"
              v-model="form.threshold"
              type="number"
              :step="thresholdParam?.step ?? 0.1"
              :min="thresholdParam?.min ?? undefined"
              :max="thresholdParam?.max ?? undefined"
            />
            <p v-if="thresholdParam" class="mt-1 text-xs text-muted-foreground">{{ thresholdParam.help }}</p>
            <p v-else class="mt-1 text-xs text-muted-foreground">说明暂不可用；留空表示该类型不需要阈值</p>
          </div>
        </div>

        <p v-if="formError" class="mt-4 text-sm text-destructive">{{ formError }}</p>

        <div class="mt-5 flex items-center gap-2">
          <Button :disabled="saving" @click="submit">
            <Loader2 v-if="saving" class="h-4 w-4 animate-spin" />
            {{ saving ? '处理中…' : isEditing ? '保存修改' : '创建并启用' }}
          </Button>
          <Button variant="ghost" :disabled="saving" @click="closeForm">取消</Button>
          <span v-if="busyText" class="text-xs text-muted-foreground">{{ busyText }}</span>
        </div>
      </CardContent>
    </Card>

    <p v-if="!loading && items.length === 0" class="rounded-xl border border-dashed px-6 py-12 text-center text-sm text-muted-foreground">
      还没有规则。点「新建规则」开始，创建后会自动回放历史状态。
    </p>

    <div v-else class="space-y-3">
      <Card v-for="rule in items" :key="rule.id">
        <CardContent class="pt-6">
          <div class="flex flex-wrap items-center gap-4">
            <div class="min-w-[200px] flex-1">
              <div class="flex items-center gap-2">
                <span class="font-medium">{{ rule.name }}</span>
                <Badge :variant="rule.enabled ? 'success' : 'secondary'">
                  {{ rule.enabled ? '启用中' : '已停用' }}
                </Badge>
              </div>
              <p class="mt-1 text-sm text-muted-foreground">
                {{ ruleTypeLabel(rule.type) }} · {{ paramText(rule) }}
              </p>
              <p class="mt-0.5 text-xs text-muted-foreground">
                {{ scopeText(rule) }}
              </p>
            </div>

            <div class="text-right text-xs text-muted-foreground">
              <p>最近触发</p>
              <p class="mt-0.5 font-mono text-sm text-foreground">{{ rule.lastTriggeredAt || '—' }}</p>
            </div>

            <div class="flex items-center gap-2">
              <Button variant="ghost" size="sm" @click="toggleExplain(rule.id)">
                <ChevronDown :class="cn('h-3.5 w-3.5 transition-transform', isExpanded(rule.id) && 'rotate-180')" />
                {{ isExpanded(rule.id) ? '收起说明' : '怎么判定' }}
              </Button>
              <Button variant="outline" size="sm" :disabled="busyId !== null" @click="openEdit(rule)">
                <Pencil class="h-3.5 w-3.5" /> 编辑
              </Button>
              <Button
                :variant="rule.enabled ? 'outline' : 'default'"
                size="sm"
                :disabled="busyId !== null"
                @click="toggle(rule)"
              >
                <Loader2 v-if="busyId === rule.id" class="h-3.5 w-3.5 animate-spin" />
                <Power v-else class="h-3.5 w-3.5" />
                {{ rule.enabled ? '停用' : '启用' }}
              </Button>
            </div>
          </div>

          <!-- 怎么判定：判定式 → 本规则参数实际值 → 不适用 → 注意事项 → 示例（顺序固定） -->
          <div
            v-if="isExpanded(rule.id)"
            class="mt-4 max-h-72 space-y-2 overflow-auto break-words rounded-lg border bg-secondary/30 px-4 py-3 text-xs"
          >
            <template v-if="metaByType[rule.type]">
              <p class="text-sm font-medium">
                <GlossaryText :text="metaByType[rule.type].how" :terms="glossary" />
              </p>
              <p v-if="paramLines(rule, metaByType[rule.type]).length" class="text-muted-foreground">
                <span class="font-medium text-foreground/70">参数：</span><span>{{ paramLines(rule, metaByType[rule.type]).join(' · ') }}</span>
              </p>
              <p class="text-muted-foreground">
                <span class="font-medium text-foreground/70">不适用：</span><GlossaryText :text="metaByType[rule.type].notFor" :terms="glossary" />
              </p>
              <div class="text-muted-foreground">
                <span class="font-medium text-foreground/70">注意事项：</span>
                <ul class="mt-1 list-disc space-y-0.5 pl-4">
                  <li v-for="(caveat, index) in metaByType[rule.type].caveats" :key="index">
                    <GlossaryText :text="caveat" :terms="glossary" />
                  </li>
                </ul>
              </div>
              <p class="text-muted-foreground">
                <span class="font-medium text-foreground/70">示例：</span><GlossaryText :text="metaByType[rule.type].example.text" :terms="glossary" />
              </p>
            </template>
            <p v-else-if="ruleTypesLoading" class="text-muted-foreground">说明加载中…</p>
            <p v-else class="text-destructive">
              说明加载失败，
              <button type="button" class="underline underline-offset-2" @click="loadTypes(true)">可重试</button>
            </p>
          </div>
        </CardContent>
      </Card>
    </div>

    <p v-if="busyText" class="mt-4 text-xs text-muted-foreground">{{ busyText }}</p>
  </AppShell>
</template>
