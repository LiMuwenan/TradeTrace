import { netTradeAmount } from '../trade-amounts'
import type { TransactionKind } from '../types'

/**
 * 截图金额与「价格 × 股数 ± 手续费」的交叉校验。
 *
 * 金额是钱：归一后仍对不上就不能给人「默认不勾但可以勾上」的漏洞，必须判阻断。
 * 相对阈值取 0.5%——手续费、逐笔尾差与 OCR 的四舍五入都在这个量级以内；
 * 真正读错一位数至少差 10%，不会被放过。
 */

export const AMOUNT_MISMATCH_RATIO = 0.005

export function amountMismatch(expected: number, actual: number): boolean {
  const base = Math.abs(expected)
  if (base === 0) return Math.abs(actual) > 0
  return Math.abs(expected - actual) / base > AMOUNT_MISMATCH_RATIO
}

/** 阈值写进文案时由常量算出来，改阈值不会留下过期的 0.5% */
const MISMATCH_PERCENT = `${Number((AMOUNT_MISMATCH_RATIO * 100).toFixed(1))}`

/** 买入/卖出的金额对不上时返回原因；股息与没有截图金额的行返回 null */
export function amountMismatchIssue(input: {
  type: TransactionKind
  price: number
  shares: number
  commission: number
  amount?: number
}): string | null {
  if (input.type === '股息' || input.amount === undefined) return null
  if (!Number.isFinite(input.price) || !Number.isFinite(input.shares)) return null
  const expected = netTradeAmount(input)
  if (!amountMismatch(expected, input.amount)) return null
  return `成交金额与价格×股数±费用相差超过 ${MISMATCH_PERCENT}%：按字段算 ${expected.toFixed(2)}，截图 ${input.amount.toFixed(2)}`
}
