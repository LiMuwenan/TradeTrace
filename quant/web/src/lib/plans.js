import { ref } from 'vue'
import { fetchPlanTemplates, fetchPlans } from '../api/client'

/** 交易计划的状态、原因、事件与模板元数据辅助；页面不各自维护一份口径。 */

export const STATUS_LABELS = {
  pending: '待入场',
  holding: '持有中',
  exited: '已离场',
  invalidated: '已失效',
}

export const STATUS_FILTERS = [
  { value: '', label: '全部' },
  ...Object.entries(STATUS_LABELS).map(([value, label]) => ({ value, label })),
]

export const STATUS_VARIANTS = {
  pending: 'warning',
  holding: 'success',
  exited: 'secondary',
  invalidated: 'outline',
}

export const REASON_LABELS = {
  manual: '手动确认',
  snapshot: '持仓快照',
  newCycle: '新周期开始',
  expired: '到期未入场',
  cancelled: '用户取消',
  grid: '网格成交激活',
  completed: '突破上沿清仓',
  breakout: '跌破下沿清仓',
}

export const ENTRY_SOURCE_LABELS = {
  manual: '手动确认',
  snapshot: '持仓快照自动匹配',
}

export const ENTRY_EDGE_LABELS = {
  armed: '等待入场信号',
  triggered: '已触发入场提醒',
}

export const EVENT_LABELS = {
  entry_alert: '入场提醒',
  exit_alert: '离场提醒',
  entry_confirm: '入场确认',
  exit_confirm: '离场确认',
  auto_exit: '自动离场',
  expired: '到期失效',
  cancelled: '取消',
  grid_level_fix: '格位修正',
}

export const CALIBRATION_LABELS = {
  calibrated: '已校准',
  uncalibrated: '未校准',
  failed: '未通过',
}

const CALIBRATION_REASONS = {
  sample: '样本不足',
  expectancy: '样本外无正期望',
  benchmark: '跑输基准',
}

/** 筛选方案与交易计划模板的对应关系：从命中行进入建计划时默认选中对应模板。 */
export const SCREEN_PRESET_TEMPLATE = {
  trend: 'trend_breakout',
  ma_touch: 'ma_pullback',
  oversold: 'oversold_rebound',
}

export const planTemplates = ref([])
export const planTemplatesLoading = ref(false)
export const planTemplatesError = ref('')
let templatesPending = null

/** 模板元数据会话级共享缓存；失败保留上次成功结果。 */
export async function loadPlanTemplates(force = false) {
  if (templatesPending) return templatesPending
  if (planTemplates.value.length && !force) return true
  planTemplatesLoading.value = true
  planTemplatesError.value = ''
  templatesPending = (async () => {
    try {
      const data = await fetchPlanTemplates()
      planTemplates.value = data.items ?? []
      return true
    } catch (err) {
      planTemplatesError.value = err.message || '计划模板加载失败'
      return false
    } finally {
      planTemplatesLoading.value = false
      templatesPending = null
    }
  })()
  return templatesPending
}

export function findTemplate(id) {
  return planTemplates.value.find((item) => item.id === id) || null
}

async function fetchAllPlansByStatus(status) {
  const items = []
  let total = Infinity
  for (let page = 1; items.length < total; page += 1) {
    const data = await fetchPlans({ status, page, pageSize: 100 })
    const batch = data.items || []
    items.push(...batch)
    total = data.total || 0
    if (!batch.length) break
  }
  return items
}

/**
 * 当前未结束（待入场 / 持有中）计划按代码索引。
 * 入口按钮据此提示「已有计划」；失败由调用方降级成入口可用，不阻断页面主流程。
 */
export async function fetchActivePlans() {
  const [pending, holding] = await Promise.all([
    fetchAllPlansByStatus('pending'),
    fetchAllPlansByStatus('holding'),
  ])
  const active = new Map()
  for (const item of [...pending, ...holding]) {
    active.set(item.code, item)
  }
  return active
}

/** 入口页共用的「已有计划」状态：读取失败时退化为空表，不阻断页面主流程。 */
export function useActivePlans() {
  const activePlans = ref(new Map())
  async function loadActivePlans() {
    try {
      activePlans.value = await fetchActivePlans()
    } catch {
      activePlans.value = new Map()
    }
  }
  return { activePlans, loadActivePlans }
}

export function calibrationText(calibration, options = {}) {
  const status = calibration?.status || 'uncalibrated'
  const label = CALIBRATION_LABELS[status] || status
  if (status === 'calibrated' && calibration?.calibratedOn) {
    return `${label} · ${calibration.calibratedOn}`
  }
  if (status === 'failed') {
    const reason = calibration?.reason
      ? `（${CALIBRATION_REASONS[calibration.reason] || calibration.reason}）`
      : ''
    return `未通过回测验证${reason}`
  }
  if (status === 'uncalibrated' && options.template) return '阈值未校准'
  return label
}

export function calibrationVariant(calibration) {
  const status = calibration?.status || 'uncalibrated'
  if (status === 'calibrated') return 'success'
  if (status === 'failed') return 'destructive'
  return 'warning'
}

export function isEnumNumeric(spec) {
  const options = spec?.options || []
  return typeof spec?.default === 'number' || options.every((option) => typeof option === 'number')
}

/** 参数值展示：枚举取中文名或带单位，数字拼单位。 */
export function formatParamValue(spec, value) {
  if (value === null || value === undefined) return '—'
  if (!spec) return String(value)
  if (spec.type === 'enum') {
    if (spec.optionLabels && spec.optionLabels[String(value)] !== undefined) {
      return spec.optionLabels[String(value)]
    }
    const unit = spec.unit
    if (unit === '%') return `${value}%`
    return unit ? `${value} ${unit}` : String(value)
  }
  if (spec.type === 'number' || spec.type === 'int') {
    if (spec.unit === '%') return `${value}%`
    return spec.unit ? `${value} ${spec.unit}` : String(value)
  }
  return String(value)
}

export const GRID_LEVEL_STATUS_LABELS = {
  pending_buy: '待买',
  bought_wait_sell: '已买待卖',
}

export const GRID_BREAKOUT_LABELS = {
  stop_add: '破下沿只停止加仓',
  stop_and_clear: '停止加仓并在再跌 X% 时清仓',
  clear_on_break: '破下沿清仓',
}

export function gridBreakoutVariantLabel(variant) {
  if (!variant) return '—'
  return GRID_BREAKOUT_LABELS[variant] || variant
}

export function gridLevelStatusLabel(status) {
  return GRID_LEVEL_STATUS_LABELS[status] || status || '—'
}

export function gridLevelStatusVariant(status) {
  if (status === 'bought_wait_sell') return 'success'
  if (status === 'pending_buy') return 'warning'
  return 'outline'
}

/** 网格档位价格展示：最多 3 位小数并去掉末尾 0（后复权价可能不是整分）。 */
export function formatGridPrice(value) {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  if (!Number.isFinite(number)) return '—'
  return number.toFixed(3).replace(/\.?0+$/, '')
}

export function reasonText(reason) {
  if (!reason) return '—'
  return REASON_LABELS[reason] || reason
}

export function entrySourceText(source) {
  if (!source) return '—'
  return ENTRY_SOURCE_LABELS[source] || source
}

export function eventLabel(event) {
  return event?.label || EVENT_LABELS[event?.type] || event?.type || '事件'
}

/** 事件载荷摘要：把常见字段转成可读短句，未知载荷不整段倾倒 JSON。 */
export function eventSummary(event) {
  const payload = event?.payload || {}
  const type = event?.type
  if (type === 'entry_confirm') {
    const source = payload.source ? `（${entrySourceText(payload.source)}）` : ''
    return payload.entryDate ? `入场日 ${payload.entryDate}${source}` : source.replace(/[（）]/g, '')
  }
  if (type === 'exit_confirm') {
    const source = payload.source ? `（${entrySourceText(payload.source)}）` : ''
    return payload.exitDate ? `离场日 ${payload.exitDate}${source}` : source.replace(/[（）]/g, '')
  }
  if (type === 'auto_exit') {
    const parts = []
    if (payload.reason === 'snapshot') parts.push('持仓快照中未找到该持仓')
    else if (payload.reason === 'newCycle') parts.push('新周期开始')
    else if (payload.reason) parts.push(reasonText(payload.reason))
    if (payload.cycleStartDate) parts.push(`新周期起始 ${payload.cycleStartDate}`)
    if (payload.exitDate) parts.push(`离场日 ${payload.exitDate}`)
    return parts.join(' · ')
  }
  if (type === 'expired') {
    const parts = []
    if (payload.createdDate) parts.push(`建档 ${payload.createdDate}`)
    if (payload.expiryDate) parts.push(`到期 ${payload.expiryDate}`)
    return parts.join(' · ')
  }
  if (type === 'cancelled') {
    return reasonText(payload.reason || 'cancelled')
  }
  if (type === 'entry_alert' || type === 'exit_alert') {
    const conditions = payload.conditions || payload.reasons
    if (Array.isArray(conditions) && conditions.length) {
      return conditions
        .map((item) => (typeof item === 'string' ? item : item?.label || item?.condition || ''))
        .filter(Boolean)
        .join('；')
    }
    if (typeof payload.summary === 'string') return payload.summary
    if (typeof payload.reason === 'string') return payload.reason
  }
  if (type === 'grid_level_fix') {
    const level = payload.level ?? payload.levelIndex
    const state = payload.filled === true ? '补记成交' : payload.filled === false ? '改回未成交' : ''
    return [level !== undefined ? `第 ${level} 档` : '', state].filter(Boolean).join(' · ')
  }
  if (payload.entryDate) return `入场日 ${payload.entryDate}`
  if (payload.exitDate) return `离场日 ${payload.exitDate}`
  if (payload.expiryDate) return `到期日 ${payload.expiryDate}`
  if (payload.reason) return reasonText(payload.reason)
  const keys = Object.keys(payload)
  if (!keys.length) return ''
  return keys
    .slice(0, 3)
    .map((key) => `${key}: ${typeof payload[key] === 'object' ? JSON.stringify(payload[key]) : payload[key]}`)
    .join(' · ')
}

const HINT_CODE_TEXT = {
  confirm_entry: '请确认是否已入场',
  snapshot_missing: '快照中未找到该持仓，请手动确认离场',
  holdings_unsynced: '尚未同步持仓',
}

/**
 * 详情提示归一：后端 `hints` 来自持仓对账，包含「请确认是否已入场」
 * 「快照中未找到该持仓，请手动确认离场」「尚未同步持仓」「持仓数据截至 YYYY-MM-DD」
 * 等提示。这里同时兼容纯字符串与带 code/message 的对象。
 */
export function normalizeHints(plan) {
  const raw = Array.isArray(plan?.hints) ? plan.hints : []
  const hints = []
  for (const item of raw) {
    if (typeof item === 'string' && item.trim()) {
      hints.push({ level: 'warning', text: item.trim() })
      continue
    }
    if (!item || typeof item !== 'object') continue
    const message = item.message || item.text || item.label
    if (message) {
      hints.push({ level: item.level || item.tone || 'warning', text: String(message) })
      continue
    }
    const code = item.code || item.type
    if (!code) continue
    if (code === 'holdings_stale') {
      const day = item.date || item.asOf || item.tradeDate || plan?.holdings?.asOf || ''
      hints.push({
        level: 'warning',
        text: day ? `持仓数据截至 ${day}` : '持仓数据已陈旧，自动匹配照常使用',
      })
      continue
    }
    const text = HINT_CODE_TEXT[code]
    if (text) hints.push({ level: item.level || 'warning', text })
  }
  return hints
}

/** 本地日期 YYYY-MM-DD（不用 toISOString，避免时区把日期推到前一天）。 */
export function localDateString(value = new Date()) {
  const year = value.getFullYear()
  const month = String(value.getMonth() + 1).padStart(2, '0')
  const day = String(value.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

/** 列表「关键提示」列：按状态给出最需要扫一眼的一条信息。 */
export function planKeyHint(plan) {
  if (!plan) return '—'
  if (plan.status === 'pending') {
    const parts = [`建档 ${plan.createdDate || '—'}`]
    if (plan.entryEdgeState === 'triggered') parts.push('已触发入场提醒')
    return parts.join(' · ')
  }
  if (plan.status === 'holding') {
    const parts = [`入场 ${plan.entryDate || '—'}`]
    if (plan.entrySource) parts.push(entrySourceText(plan.entrySource))
    return parts.join(' · ')
  }
  if (plan.status === 'exited') return `原因：${reasonText(plan.statusReason)}`
  if (plan.status === 'invalidated') return `原因：${reasonText(plan.statusReason)}`
  return '—'
}
