/**
 * 回测页的纯辅助：默认参数与本地范围校验、策略配置只读摘要、订单原因与状态中文映射、
 * 指标格式化。页面组件只负责取数、轮询与布局，口径文案集中在这里。
 */

export const BACKTEST_DISCLAIMER =
  '历史回测不代表未来收益，不构成投资建议；信号日收盘计算、次日才可执行'

export const EQUAL_WEIGHT_BENCHMARK = 'equal_weight'

/**
 * 「交易与成本参数（高级）」字段：UI 单位 → 提交字段的换算在这里统一声明。
 * 带 `scale` 的字段按百分数填写（10 表示 10%），提交时除以 scale 变成小数。
 */
export const PARAM_FIELDS = [
  {
    key: 'initialCapital',
    submitKey: 'initialCapital',
    label: '初始资金（元）',
    hint: '10000 ~ 1000000000',
    min: 10000,
    max: 1_000_000_000,
    step: 1000,
    default: '100000',
  },
  {
    key: 'commissionBp',
    submitKey: 'commissionBp',
    label: '佣金（bp）',
    hint: '0 ~ 100，万 0.8 记 0.8',
    min: 0,
    max: 100,
    step: 0.1,
    default: '0.8',
  },
  {
    key: 'minCommission',
    submitKey: 'minCommission',
    label: '最低佣金（元）',
    hint: '0 ~ 100，0 表示不设最低',
    min: 0,
    max: 100,
    step: 1,
    default: '0',
  },
  {
    key: 'stampDutySellBp',
    submitKey: 'stampDutySellBp',
    label: '印花税（bp，卖出）',
    hint: '0 ~ 20，仅卖出单边收取',
    min: 0,
    max: 20,
    step: 0.5,
    default: '5',
  },
  {
    key: 'transferFeeBp',
    submitKey: 'transferFeeBp',
    label: '过户费（bp）',
    hint: '0 ~ 10',
    min: 0,
    max: 10,
    step: 0.1,
    default: '0',
  },
  {
    key: 'slippageBp',
    submitKey: 'slippageBp',
    label: '滑点（bp，每边）',
    hint: '0 ~ 50',
    min: 0,
    max: 50,
    step: 1,
    default: '10',
  },
  {
    key: 'participationPct',
    submitKey: 'volumeParticipationCap',
    label: '成交量参与率（%）',
    hint: '1 ~ 30，提交时换算为小数',
    min: 1,
    max: 30,
    step: 1,
    default: '10',
    scale: 100,
  },
  {
    key: 'splitPct',
    submitKey: 'splitRatio',
    label: '样本内占比（%）',
    hint: '10 ~ 90，提交时换算为小数',
    min: 10,
    max: 90,
    step: 1,
    default: '70',
    scale: 100,
  },
]

export const DEFAULT_PARAM_FORM = Object.fromEntries(
  PARAM_FIELDS.map((field) => [field.key, field.default])
)

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/

/** 日期区间本地校验：与后端一致，起晚于止直接拦下不发请求。 */
export function dateRangeProblem(startDate, endDate) {
  if (!DATE_RE.test(String(startDate || ''))) return '起始日期应为 YYYY-MM-DD 格式'
  if (endDate && !DATE_RE.test(String(endDate))) return '结束日期应为 YYYY-MM-DD 格式'
  if (endDate && startDate > endDate) return '起始日期不能晚于结束日期'
  return ''
}

/** 单个高级参数的本地范围校验：越界就地提示，不 clamp、不发请求。 */
export function paramFieldProblem(field, raw) {
  const text = String(raw ?? '').trim()
  if (text === '') return `请填写${field.label}`
  const value = Number(text)
  if (!Number.isFinite(value)) return `${field.label}必须为数值`
  if (value < field.min || value > field.max) {
    return `${field.label}应在 ${field.min} ~ ${field.max} 之间`
  }
  return ''
}

/** 把表单值换算成 POST /backtests 的 params 对象（只含后端认识的键）。 */
export function buildParamsPayload(form) {
  const params = {}
  for (const field of PARAM_FIELDS) {
    const value = Number(form[field.key])
    params[field.submitKey] = field.scale ? Number((value / field.scale).toFixed(6)) : value
  }
  return params
}

/** 「重新运行」：把某次回测的原始参数换算回表单值（params 是后端补齐默认值后的快照）。 */
export function formValuesFromDetail(detail) {
  const params = detail?.params || {}
  const values = {}
  for (const field of PARAM_FIELDS) {
    const raw = params[field.submitKey]
    if (raw === undefined || raw === null) continue
    const value = field.scale ? Number(raw) * field.scale : Number(raw)
    values[field.key] = String(Number(value.toFixed(6)))
  }
  return {
    versionId: detail?.strategyVersionId,
    startDate: detail?.startDate || '',
    endDate: detail?.endDate || '',
    benchmark: detail?.benchmark || '',
    ...values,
  }
}

// ---------------------------------------------------------------------------
// 策略配置只读摘要
// ---------------------------------------------------------------------------

const FACTOR_LABELS = {
  reversal_20: '20 日反转',
  momentum_60: '60 日动量',
  volatility_20: '20 日低波动',
  turnover_mean_20: '20 日均换手',
  amount_mean_20: '20 日均成交额',
  float_mktcap: '流通市值（近似）',
  ep: 'EP',
  bp: 'BP',
  sp: 'SP',
  boll_pct_b: '布林 %B',
  boll_bandwidth: '布林带宽',
  rsi_14: 'RSI14',
  macd_hist_ratio: 'MACD 柱/close',
  kdj_k: 'KDJ 的 K',
  ma_pos: '均线位置',
  range_pos_60: '60 日区间位置',
}

const DIRECTION_LABELS = { '1': '越大越优先', '-1': '越小越优先', '0': '观察方向' }
const OP_LABELS = { gt: '>', lt: '<', gte: '≥', lte: '≤', between: '介于' }
const WEIGHT_METHOD_LABELS = { equal: '等权', score: '按得分加权' }

function directionText(direction) {
  return DIRECTION_LABELS[String(direction)] ?? '默认方向'
}

function filterText(filter) {
  const op = OP_LABELS[filter.op] || filter.op
  if (filter.op === 'between') return `${filter.field} ${op} ${filter.value} ~ ${filter.max}`
  return `${filter.field} ${op} ${filter.value}`
}

function formatWan(amount) {
  const number = Number(amount)
  if (!Number.isFinite(number)) return '—'
  return number >= 10000 ? `${Number((number / 10000).toFixed(2))} 万` : `${number} 元`
}

function rebalanceText(rebalance) {
  if (rebalance.freq === 'everyNDays') return `每 ${rebalance.n ?? '—'} 个交易日调仓`
  if (rebalance.freq === 'weekly') return '每周最后交易日调仓'
  if (rebalance.freq === 'monthly') return '每月最后交易日调仓'
  return rebalance.freq || '—'
}

function universeText(universe, hardFilter) {
  const scope = universe.type === 'watchlist' ? '自选股' : '全市场'
  if (!hardFilter.enabled) return `${scope} · 硬过滤关闭`
  const parts = [
    `成交额 ≥ ${formatWan(hardFilter.minAmount)}`,
    `收盘 ≥ ${hardFilter.minClose} 元`,
    `上市满 ${hardFilter.minBars} 个交易日`,
    hardFilter.excludeST ? '剔除 ST' : '',
  ].filter(Boolean)
  return `${scope} · 硬过滤开启（${parts.join('、')}）`
}

/** 把策略版本的 config 转成只读文字行；页面不提供任何编辑控件。 */
export function describeConfig(config) {
  if (!config || typeof config !== 'object') return null
  const factors = Array.isArray(config.factors) ? config.factors : []
  const filters = Array.isArray(config.filters) ? config.filters : []
  const portfolio = config.portfolio || {}
  const rebalance = config.rebalance || {}
  const universe = config.universe || {}
  const hardFilter = universe.hardFilter || {}

  const factorText = factors.length
    ? factors
        .map(
          (factor) =>
            `${FACTOR_LABELS[factor.id] || factor.id}（权重 ${factor.weight}，${directionText(factor.direction)}）`
        )
        .join('；')
    : '未配置打分因子'

  const weightMethod = WEIGHT_METHOD_LABELS[portfolio.weightMethod] || portfolio.weightMethod || '—'
  const maxWeight = Number(portfolio.maxWeight)
  const capText = Number.isFinite(maxWeight) && maxWeight > 0
    ? ` · 单票上限 ${(maxWeight * 100).toFixed(0)}%`
    : ''

  return [
    { label: '打分因子', value: factorText },
    { label: '过滤条件', value: filters.length ? filters.map(filterText).join('；') : '无' },
    {
      label: '组合构建',
      value: `持仓 Top ${portfolio.topN ?? '—'} · ${weightMethod}${capText}`,
    },
    { label: '调仓规则', value: rebalanceText(rebalance) },
    { label: '股票池', value: universeText(universe, hardFilter) },
  ]
}

// ---------------------------------------------------------------------------
// 状态与原因中文映射
// ---------------------------------------------------------------------------

export const RUN_STATUS = {
  running: { label: '运行中', variant: 'warning' },
  done: { label: '已完成', variant: 'success' },
  failed: { label: '失败', variant: 'destructive' },
}

export function runStatusOf(status) {
  return RUN_STATUS[status] || { label: status || '未知', variant: 'secondary' }
}

export const SEGMENTS = [
  { key: 'full', label: '全区间' },
  { key: 'inSample', label: '样本内' },
  { key: 'outOfSample', label: '样本外' },
]

export const ORDER_STATUS_TABS = [
  { value: 'all', label: '全部' },
  { value: 'filled', label: '已成交' },
  { value: 'partial', label: '部分成交' },
  { value: 'rejected', label: '拒单' },
]

export const ORDER_STATUS = {
  filled: { label: '已成交', variant: 'success' },
  partial: { label: '部分成交', variant: 'warning' },
  rejected: { label: '拒单', variant: 'destructive' },
}

export function orderStatusOf(status) {
  return ORDER_STATUS[status] || { label: status || '未知', variant: 'secondary' }
}

const REASON_LABELS = {
  limit_up: '涨停不可买',
  limit_down: '跌停不可卖',
  suspended: '停牌不可交易',
  t_plus_one: 'T+1 不可卖',
  capacity_limit: '成交量参与率上限',
  insufficient_cash: '资金不足',
  lot_rounding: '不足一手',
  invalid_preclose: '昨收参考价无效',
}

export function reasonLabel(reason) {
  if (!reason) return ''
  return REASON_LABELS[reason] || `其他原因（${reason}）`
}

// ---------------------------------------------------------------------------
// 展示格式化
// ---------------------------------------------------------------------------

export function benchmarkLabel(code, nameByCode) {
  if (code === EQUAL_WEIGHT_BENCHMARK) return '全市场等权（自算）'
  return nameByCode?.get?.(code) || code || '—'
}

export function formatDateTime(value) {
  if (!value) return '—'
  return String(value).slice(0, 16).replace('T', ' ')
}

export function formatElapsed(ms) {
  if (ms === null || ms === undefined) return '—'
  const value = Number(ms)
  if (!Number.isFinite(value)) return '—'
  if (value < 1000) return `${Math.round(value)} ms`
  return `${(value / 1000).toFixed(value < 10000 ? 2 : 1)} s`
}

/** 收益类小数 → 带正负号的百分比（+12.34% / -5.60%）。 */
export function formatSignedPct(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  const rounded = Number((Number(value) * 100).toFixed(2))
  return `${rounded > 0 ? '+' : ''}${rounded.toFixed(2)}%`
}

/** 比率类小数 → 不带符号的百分比（换手率、胜率、现金占比、波动率）。 */
export function formatPct(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return `${(Number(value) * 100).toFixed(2)}%`
}

/** 最大回撤非负小数 → 带负号的百分比；回撤为 0 显示 0.00%。 */
export function formatDrawdown(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  const number = Number(value)
  return number > 0 ? `-${(number * 100).toFixed(2)}%` : '0.00%'
}

export function formatRatio(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return Number(value).toFixed(2)
}

export function formatDays(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return `${Number(value).toFixed(1)} 天`
}

export function formatInteger(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return Number(value).toLocaleString('zh-CN')
}

export function formatShares(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return Math.round(Number(value)).toLocaleString('zh-CN')
}

export function formatWeight(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return `${(Number(value) * 100).toFixed(2)}%`
}

export function formatMoney(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return Number(value).toFixed(2)
}
