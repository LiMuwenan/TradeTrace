import {
  REG_FEE_RATE_PERCENT,
  STAMP_DUTY_RATE_PERCENT,
  TRANSFER_FEE_RATE_PERCENT,
} from './fee-config'
import type { AccountFeeConfig, TransactionSource } from './types'

/**
 * 单笔手续费的计算（纯函数，唯一权威实现）。
 *
 * 口径：
 * - 成交额 = 价格 × |股数|
 * - 佣金 = max(成交额 × 佣金率, 最低佣金)，佣金率以「万分之」为单位，除以 10000 用
 * - 「佣金已含规费」关闭（净佣）时，佣金率上再补 0.00541%
 * - 买入：佣金 + 过户费；卖出：佣金 + 过户费 + 印花税，固定费率由开关决定收不收
 * - **每项费用先各自四舍五入到 0.01 元再相加**，最低佣金按笔判断（不按比例分摊到各项）
 *
 * 页面与表单只调用这里，不自己写公式——费率单位与取整顺序是最容易各写一套的地方。
 */

/** 买入侧 / 卖出侧的费率组 */
export type FeeSide = 'buy' | 'sell'

export interface FeeBreakdown {
  /** 佣金（含规费，已应用最低佣金） */
  commission: number
  transferFee: number
  stampDuty: number
  /** 三项之和 */
  total: number
}

export interface FeeInput {
  side: FeeSide
  price: number
  /** 带符号股数：正=买入、负=卖出，计算时取绝对值；股息为 0 */
  shares: number
  /** 账户费率；未配置的账户传 undefined，表示「不计算，由用户手填」 */
  config: AccountFeeConfig | undefined
}

/** 四舍五入到分。先放大 100 倍再取整，`toFixed(6)` 抹掉 1.005 × 100 = 500.4999… 这类浮点尾差 */
function roundToCent(value: number): number {
  return Math.round(Number((value * 100).toFixed(6))) / 100
}

/** 百分比 → 小数，例如 0.05% → 0.0005 */
function percentToRate(percent: number): number {
  return percent / 100
}

/** 计算单笔手续费；成交额为 0 或账户未配置费率时返回 null */
export function calculateFee(input: FeeInput): FeeBreakdown | null {
  const { side, price, shares, config } = input
  if (!config) return null

  const turnover = Math.abs(price * shares)
  if (!Number.isFinite(turnover) || turnover <= 0) return null

  const fee = side === 'buy' ? config.buy : config.sell
  // 万分之 → 小数；净佣再补规费，补在费率上而不是单独列一项，因为规费本就是佣金的一部分
  const commissionRate =
    fee.commissionRateBp / 10000 +
    (config.commissionIncludesRegFee ? 0 : percentToRate(REG_FEE_RATE_PERCENT))

  const commission = roundToCent(Math.max(turnover * commissionRate, fee.minCommission))
  const transferFee = fee.transferFee
    ? roundToCent(turnover * percentToRate(TRANSFER_FEE_RATE_PERCENT))
    : 0
  const stampDuty =
    side === 'sell' && config.sell.stampDuty
      ? roundToCent(turnover * percentToRate(STAMP_DUTY_RATE_PERCENT))
      : 0

  return {
    commission,
    transferFee,
    stampDuty,
    total: roundToCent(commission + transferFee + stampDuty),
  }
}

/** 手续费输入框里要显示的文本：两位小数；算不出来时是空串（不是 0） */
export function feeText(fee: FeeBreakdown | null): string {
  return fee ? fee.total.toFixed(2) : ''
}

/**
 * 这笔交易是否参与自动计算。
 *
 * 导入与 OCR 来源的手续费是对账单上的真实数字，重算等于改账；
 * 已保存的历史交易在编辑态一律保持用户已有的数字，只让「新建手工录入」参与。
 */
export function canAutoCalcFee(input: {
  source: TransactionSource
  editing: boolean
}): boolean {
  return !input.editing && input.source === 'manual'
}
