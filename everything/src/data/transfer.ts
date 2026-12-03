import { isValidDateString } from '../utils/format'
import type { Account, Transfer, TransferDirection } from './types'

/**
 * 转账的输入校验与浏览口径（纯函数，脱离 UI 可单测）。
 *
 * 两条硬规则来自 spec：金额必须 > 0、最多两位小数、上限 1 亿；
 * 日期默认今天、允许补录过去、不允许未来。金额恒为正数，方向单独存。
 *
 * 筛选与「转入 / 转出 / 净额」也在这里产出，页面只渲染、不自行累加：
 * 汇总口径一旦散到页面里，列表与首页小卡就会各算一套。
 */

/** 单笔转账金额上限：1 亿元 */
export const MAX_TRANSFER_AMOUNT = 100_000_000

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

/* ---------------- 浏览：筛选与汇总 ---------------- */

/** 汇总三数：转入合计、转出合计、净额（转入 − 转出） */
export interface TransferTotals {
  inflow: number
  outflow: number
  net: number
}

/** 账户筛选的一项；`accountId` 为 `null` 表示「全部账户」 */
export interface TransferFilterOption {
  accountId: string | null
  label: string
}

/**
 * 筛选选项：第一项固定「全部」，其后是未删除账户。
 *
 * 用 `null` 而不是 `'all'` 这样的哨兵字符串表达「全部」，避免账户 id 恰好撞上哨兵，
 * 也让「未筛选」在类型上就是一个独立取值，页面不必再判空串。
 */
export function transferFilterOptions(accounts: Account[]): TransferFilterOption[] {
  return [
    { accountId: null, label: '全部' },
    ...accounts
      .filter((account) => !account.deletedAt)
      .map((account) => ({ accountId: account.id, label: account.name })),
  ]
}

/**
 * 按账户筛选：`accountId` 为 `null` 时是全账户视图。
 * 墓碑记录一律不进任何视图，所以这里连同删除状态一起过滤。
 */
export function filterTransfers(transfers: Transfer[], accountId: string | null): Transfer[] {
  return transfers.filter(
    (item) => !item.deletedAt && (accountId === null || item.accountId === accountId),
  )
}

/** 按分取整：几十笔两位小数相加会带出 `0.30000000000000004` 这类尾差 */
function roundToCents(value: number): number {
  return Math.round(value * 100) / 100
}

/**
 * 汇总转入、转出与净额。墓碑记录不计入，因此删掉一笔转账后净额立即变化。
 *
 * 转入与转出分别按分取整后再相减，保证界面上的「转入 − 转出 = 净额」当场对得上。
 */
export function transferTotals(transfers: Transfer[]): TransferTotals {
  let inflow = 0
  let outflow = 0
  for (const item of transfers) {
    if (item.deletedAt) continue
    if (item.direction === 'in') inflow += item.amount
    else outflow += item.amount
  }
  const inflowCents = roundToCents(inflow)
  const outflowCents = roundToCents(outflow)
  return {
    inflow: inflowCents,
    outflow: outflowCents,
    net: roundToCents(inflowCents - outflowCents),
  }
}

/** 列表展示用的带符号金额：转入为正、转出为负；只是展示，不参与任何汇总 */
export function signedTransferAmount(transfer: Pick<Transfer, 'direction' | 'amount'>): number {
  return transfer.direction === 'in' ? transfer.amount : -transfer.amount
}
