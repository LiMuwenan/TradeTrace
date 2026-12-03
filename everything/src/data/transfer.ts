import { isValidDateString } from '../utils/format'
import type { TransferDirection } from './types'

/**
 * 转账输入校验（纯函数，脱离 UI 可单测）。
 *
 * 三条硬规则来自 spec：金额必须 > 0、最多两位小数、上限 1 亿；
 * 日期默认今天、允许补录过去、不允许未来。金额恒为正数，方向单独存。
 */

/** 单笔转账金额上限：1 亿元 */
export const MAX_TRANSFER_AMOUNT = 100_000_000

export const TRANSFER_DIRECTION_OPTIONS: { value: TransferDirection; label: string }[] = [
  { value: 'in', label: '转入' },
  { value: 'out', label: '转出' },
]

export function transferDirectionLabel(direction: TransferDirection): string {
  return direction === 'in' ? '转入' : '转出'
}

/**
 * 金额输入解析：只接受「正整数或最多两位小数」，且 (0, 1 亿]。
 * 不合法返回 `null`，由调用方给出具体错误文案——不用 0 兜底，避免把非法输入存成合法金额。
 */
export function parseTransferAmount(input: string): number | null {
  const text = input.trim()
  if (!/^\d+(\.\d{1,2})?$/.test(text)) return null
  const value = Number(text)
  if (!Number.isFinite(value) || value <= 0 || value > MAX_TRANSFER_AMOUNT) return null
  return value
}

/** 转账日期：必须是合法日期，且不允许未来（`yyyy-MM-dd` 的字典序即时间序） */
export function isTransferDateAllowed(date: string, today: string): boolean {
  return isValidDateString(date) && date <= today
}
