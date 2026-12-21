import { cycleAvgCost, stockCycleSummary, stockTransactions } from './stats'
import type { Account, Stock, TradeState } from './types'

/**
 * 持仓快照生成（《持仓与成本同步协议 v1》§4.1）。
 *
 * 只做口径转换与过滤，不发请求、不读写存储：
 * - 全部读取都过滤软删除的账户、股票与流水；
 * - 每 `(accountId, code)` 一条，只保留 `shares > 0`；
 * - 同账户同代码的多条历史股票记录先按协议公式合并；
 * - 缺代码（`stocks.code` 为空串）的持仓不进 `holdings`，列入 `unmapped`，不猜代码。
 */

export interface HoldingsSnapshotHolding {
  accountId: string
  accountName: string
  code: string
  name: string
  shares: number
  avgCost: number
  cycleCost: number
  cycleStartDate: string
}

export interface HoldingsSnapshotUnmapped {
  accountName: string
  name: string
  reason: 'missingCode'
}

export interface HoldingsSnapshot {
  schemaVersion: 1
  snapshotId: string
  generatedAt: string
  dataRevision: number
  holdings: HoldingsSnapshotHolding[]
  unmapped: HoldingsSnapshotUnmapped[]
}

export interface SnapshotBuildOptions {
  snapshotId: string
  generatedAt: string
}

interface StockContribution {
  name: string
  shares: number
  cycleCost: number
  cycleStartDate: string
}

interface HoldingGroup {
  accountId: string
  accountName: string
  code: string
  contributions: StockContribution[]
}

function roundTo(value: number, digits: number): number {
  const factor = 10 ** digits
  const rounded = Math.round(value * factor) / factor
  return Object.is(rounded, -0) ? 0 : rounded
}

/**
 * 归一为协议要求的 6 位裸码：接受常见的交易所前缀/后缀写法，
 * 其余非空原样返回（由 quant 侧按非法代码进入 `skipped` 诊断）。
 */
export function normalizeBareCode(raw: string): string {
  const trimmed = raw.trim()
  if (!trimmed) return ''
  const prefixed = /^(sh|sz|bj)\.?(\d{6})$/i.exec(trimmed)
  if (prefixed) return prefixed[2]
  const suffixed = /^(\d{6})\.(sh|sz|bj)$/i.exec(trimmed)
  if (suffixed) return suffixed[1]
  return trimmed
}

function fallbackName(stock: Stock, code: string): string {
  return stock.name.trim() || code || '未命名股票'
}

function toContribution(stock: Stock, state: TradeState): StockContribution | null {
  const summary = stockCycleSummary(stockTransactions(state, stock.id))
  if (summary.totalShares <= 0) return null
  return {
    name: fallbackName(stock, normalizeBareCode(stock.code)),
    shares: summary.totalShares,
    cycleCost: summary.cycleCost,
    cycleStartDate: summary.cycleStartDate,
  }
}

export function buildHoldingsSnapshot(
  state: TradeState,
  options: SnapshotBuildOptions,
): HoldingsSnapshot {
  const accounts = new Map<string, Account>(
    state.accounts.filter((account) => !account.deletedAt).map((account) => [account.id, account]),
  )
  const groups = new Map<string, HoldingGroup>()
  const unmapped: HoldingsSnapshotUnmapped[] = []

  for (const stock of state.stocks) {
    if (stock.deletedAt) continue
    const account = accounts.get(stock.accountId)
    if (!account) continue

    const contribution = toContribution(stock, state)
    if (!contribution) continue

    const code = normalizeBareCode(stock.code)
    if (code === '') {
      unmapped.push({
        accountName: account.name,
        name: fallbackName(stock, ''),
        reason: 'missingCode',
      })
      continue
    }

    const key = `${account.id}\u0000${code}`
    const existing = groups.get(key)
    if (existing) {
      existing.contributions.push(contribution)
    } else {
      groups.set(key, {
        accountId: account.id,
        accountName: account.name,
        code,
        contributions: [contribution],
      })
    }
  }

  const holdings: HoldingsSnapshotHolding[] = []
  for (const group of groups.values()) {
    const shares = group.contributions.reduce((sum, item) => sum + item.shares, 0)
    const cycleCost = group.contributions.reduce((sum, item) => sum + item.cycleCost, 0)
    // 同一账户同代码多条记录名称不一致时，取持仓股数最大的那条（与 quant 跨账户合并同口径）
    const representative = group.contributions.reduce((best, current) =>
      current.shares > best.shares ? current : best,
    )
    const startDates = group.contributions
      .map((item) => item.cycleStartDate)
      .filter((date) => date !== '')
    const cycleStartDate = startDates.length > 0 ? startDates.reduce((a, b) => (a < b ? a : b)) : ''

    holdings.push({
      accountId: group.accountId,
      accountName: group.accountName,
      code: group.code,
      name: representative.name,
      shares,
      avgCost: roundTo(cycleAvgCost(cycleCost, shares), 4),
      cycleCost: roundTo(cycleCost, 2),
      cycleStartDate,
    })
  }

  holdings.sort(
    (a, b) => a.accountId.localeCompare(b.accountId) || a.code.localeCompare(b.code),
  )
  unmapped.sort(
    (a, b) => a.accountName.localeCompare(b.accountName) || a.name.localeCompare(b.name),
  )

  return {
    schemaVersion: 1,
    snapshotId: options.snapshotId,
    generatedAt: options.generatedAt,
    dataRevision: state.revision,
    holdings,
    unmapped,
  }
}
