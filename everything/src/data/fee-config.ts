import type { AccountBuyFee, AccountFeeConfig, AccountSellFee, TradeState } from './types'

/**
 * 账户费率的纯逻辑：单位换算、输入解析、摘要文案。
 *
 * 这里刻意不碰 UI 与存储——佣金率的单位（万分之）是这条链路上最容易出错的地方，
 * 把「字符串 ↔ 数字」的边界收进一个可单测的模块，页面只负责摆放控件。
 */

/** 监管上限：佣金不超过成交额的 0.3%，即万 30 */
export const COMMISSION_RATE_MAX_BP = 30

/**
 * 固定费率（百分比），用户不可配置，只决定「收不收」。
 * 集中在这里，界面文案与 06 的计算共用同一份，避免两处各写一个 0.001%。
 */
export const TRANSFER_FEE_RATE_PERCENT = 0.001
export const STAMP_DUTY_RATE_PERCENT = 0.05
export const REG_FEE_RATE_PERCENT = 0.00541

/** 参考默认值：只用于界面提示与占位符，**不预填**进表单 */
export const REFERENCE_COMMISSION_BP = 2.5
export const REFERENCE_MIN_COMMISSION = 5

/** 新开一份配置时的开关初值：全佣、收过户费、收印花税 */
export const DEFAULT_FEE_FLAGS = {
  commissionIncludesRegFee: true,
  transferFee: true,
  stampDuty: true,
} as const

/** 金额上限，防止手抖多打几位把配置写成天文数字 */
const MAX_MONEY_INPUT = 1_000_000

/** 去掉小数尾零：2.50 → 2.5，3.00 → 3 */
function trimZeros(value: number, digits: number): string {
  return value.toFixed(digits).replace(/\.?0+$/, '')
}

/** 输入框里的佣金率（万分之）→ 数字；非法或超限返回 `null` */
export function parseCommissionRateBp(text: string): number | null {
  const raw = text.trim()
  if (!/^\d+(\.\d+)?$/.test(raw)) return null
  const value = Number(raw)
  if (!Number.isFinite(value) || value < 0 || value > COMMISSION_RATE_MAX_BP) return null
  // 万 0.85 这类费率需要两位以上小数，多的位就近取舍，不把尾差写进配置
  return Math.round(value * 10000) / 10000
}

/** 数字 → 输入框文本，回填时不留无意义的尾零 */
export function formatCommissionRateBp(value: number): string {
  return trimZeros(value, 4)
}

/** 输入框里的金额（最低佣金）→ 数字；只接受两位小数以内的非负数 */
export function parseMoneyInput(text: string): number | null {
  const raw = text.trim()
  if (!/^\d+(\.\d{1,2})?$/.test(raw)) return null
  const value = Number(raw)
  if (!Number.isFinite(value) || value > MAX_MONEY_INPUT) return null
  return value
}

export function formatMoneyInput(value: number): string {
  return trimZeros(value, 2)
}

/** 该账户当前生效的费率；未配置或已删除时返回 `undefined` */
export function activeFeeConfig(
  state: TradeState,
  accountId: string,
): AccountFeeConfig | undefined {
  return (state.feeConfigs ?? []).find(
    (item) => item.accountId === accountId && !item.deletedAt,
  )
}

function describeRate(buy: AccountBuyFee, sell: AccountSellFee): string {
  const buyText = `万 ${formatCommissionRateBp(buy.commissionRateBp)}`
  if (buy.commissionRateBp === sell.commissionRateBp) return buyText
  return `买 ${buyText} / 卖 万 ${formatCommissionRateBp(sell.commissionRateBp)}`
}

function describeMin(buy: AccountBuyFee, sell: AccountSellFee): string {
  if (buy.minCommission === sell.minCommission) {
    return buy.minCommission === 0 ? '无最低' : `最低 ${formatMoneyInput(buy.minCommission)} 元`
  }
  const side = (value: number) => (value === 0 ? '无最低' : `${formatMoneyInput(value)} 元`)
  return `最低 买 ${side(buy.minCommission)} / 卖 ${side(sell.minCommission)}`
}

/** 账户页上那一行摘要：佣金率 + 最低佣金，净佣另标一笔 */
export function describeFeeConfig(config: AccountFeeConfig): string {
  const parts = [describeRate(config.buy, config.sell), describeMin(config.buy, config.sell)]
  if (!config.commissionIncludesRegFee) parts.push('净佣')
  return parts.join(' · ')
}
