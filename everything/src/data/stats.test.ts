import { describe, expect, it } from 'vitest'

import {
  accountProfit,
  accountRows,
  availableBuys,
  mergedProfit,
  sortTransactionsAsc,
  sortTransactionsDesc,
  stockCycleSummary,
  stockProfit,
  stockSummary,
  stockTransactions,
  tTradeDetails,
  tTradeProfit,
  transfersDesc,
} from './stats'
import {
  addAccount,
  addStock,
  addTransaction,
  addTransfer,
  addTTrade,
  deleteAccount,
  deleteStock,
  deleteTransaction,
} from './state'
import { createEmptyState, transactionCost } from './types'
import type { TransactionTrade, TradeState, TTrade } from './types'

const T0 = '2026-01-01T00:00:00.000Z'
const T1 = '2026-01-02T00:00:00.000Z'
const T2 = '2026-01-03T00:00:00.000Z'
const T3 = '2026-01-04T00:00:00.000Z'

function trade(
  partial: Partial<TransactionTrade> & Pick<TransactionTrade, 'id' | 'type'>,
): TransactionTrade {
  return {
    stockId: 'stock-1',
    date: '2026-01-01',
    price: 0,
    shares: 0,
    commission: 0,
    source: 'manual',
    dedupeKey: `key-${partial.id}`,
    createdAt: T0,
    updatedAt: T0,
    ...partial,
  }
}

describe('transactionCost', () => {
  it('买入为负费用，卖出为正收益，股息为收入', () => {
    expect(transactionCost(trade({ id: 't1', type: '买入', price: 10, shares: 100, commission: 5 }))).toBe(-1005)
    expect(transactionCost(trade({ id: 't2', type: '卖出', price: 12, shares: -100, commission: 5 }))).toBe(1195)
    expect(transactionCost(trade({ id: 't3', type: '股息', dividend: 50 }))).toBe(50)
  })
})

describe('stockSummary / stockCycleSummary', () => {
  const trades = [
    trade({ id: 't1', type: '买入', date: '2026-01-01', price: 10, shares: 100 }),
    trade({ id: 't2', type: '卖出', date: '2026-01-10', price: 12, shares: -100 }),
    trade({ id: 't3', type: '买入', date: '2026-02-01', price: 10, shares: 200 }),
    trade({ id: 't4', type: '买入', date: '2026-02-02', price: 11, shares: 100 }),
  ]

  it('简单汇总按 SUM(shares) 与费用累计', () => {
    const summary = stockSummary(trades)
    expect(summary.totalShares).toBe(300)
    expect(summary.totalCost).toBe(200 - 2000 - 1100)
    expect(summary.avgCost).toBeCloseTo((-2900) / 300)
  })

  it('清仓后重新建仓：持仓成本只算当前周期', () => {
    const summary = stockCycleSummary(trades)
    expect(summary.totalShares).toBe(300)
    expect(summary.totalCost).toBe(-2900)
    expect(summary.cycleCost).toBe(-3100)
    expect(summary.avgCost).toBeCloseTo(3100 / 300)
    expect(summary.cycleStartDate).toBe('2026-02-01')
  })

  it('全部清仓时持仓成本归零，总收益保留', () => {
    const summary = stockCycleSummary(trades.slice(0, 2))
    expect(summary.totalShares).toBe(0)
    expect(summary.cycleCost).toBe(0)
    expect(summary.avgCost).toBe(0)
    expect(summary.cycleStartDate).toBe('')
    expect(summary.totalCost).toBe(200)
  })

  it('同一周期多次买入时周期起始日取第一笔买入日', () => {
    const summary = stockCycleSummary(trades.slice(2))
    expect(summary.totalShares).toBe(300)
    expect(summary.cycleStartDate).toBe('2026-02-01')
  })

  it('同一天的多笔交易按旧 ID 顺序计算', () => {
    const summary = stockCycleSummary([
      trade({ id: 'b', legacyId: 2, type: '卖出', date: '2026-01-01', price: 12, shares: -100 }),
      trade({ id: 'a', legacyId: 1, type: '买入', date: '2026-01-01', price: 10, shares: 100 }),
    ])
    expect(summary.cycleCost).toBe(0)
    expect(summary.cycleStartDate).toBe('')
  })
})

describe('排序', () => {
  it('同日期依次按 legacyId、createdAt、ID 升序', () => {
    const legacy2 = trade({ id: 'b', legacyId: 2, type: '卖出' })
    const legacy1 = trade({ id: 'a', legacyId: 1, type: '买入' })
    expect(sortTransactionsAsc([legacy2, legacy1]).map((item) => item.id)).toEqual(['a', 'b'])

    const late = trade({ id: 'z', type: '买入', createdAt: T2 })
    const early = trade({ id: 'y', type: '买入', createdAt: T1 })
    expect(sortTransactionsAsc([late, early]).map((item) => item.id)).toEqual(['y', 'z'])
  })

  it('倒序时最新交易在前', () => {
    const older = trade({ id: 'a', type: '买入', date: '2026-01-01' })
    const newer = trade({ id: 'b', type: '卖出', date: '2026-01-02' })
    expect(sortTransactionsDesc([older, newer]).map((item) => item.id)).toEqual(['b', 'a'])
  })
})

describe('做T', () => {
  const buy = trade({ id: 't1', type: '买入', price: 10, shares: 100, commission: 10 })
  const sell = trade({ id: 't2', type: '卖出', price: 12, shares: -100, commission: 12 })
  const ttrade: TTrade = {
    id: 'tt1',
    buyTransactionId: 't1',
    sellTransactionId: 't2',
    shares: 50,
    createdAt: T0,
    updatedAt: T0,
  }

  it('收益按份额比例分摊手续费', () => {
    expect(tTradeProfit(ttrade, buy, sell)).toBeCloseTo(100 - 5 - 6)
  })

  it('可关联买入排除当前卖出已占用的份额', () => {
    const state: TradeState = {
      ...createEmptyState('device-1', T0),
      transactions: [buy, sell],
      tTrades: [ttrade],
    }
    expect(availableBuys(state, 'stock-1', 't2')).toHaveLength(1)
    expect(availableBuys(state, 'stock-1')).toHaveLength(1)

    const fullyLinked = { ...state, tTrades: [{ ...ttrade, shares: 100 }] }
    expect(availableBuys(fullyLinked, 'stock-1')).toHaveLength(0)
    expect(availableBuys(fullyLinked, 'stock-1', 't2')).toHaveLength(1)
  })
})

function buildState(): TradeState {
  let state = addAccount(createEmptyState('device-1', T0), '华泰', T0)
  const accountId = state.accounts[0].id
  state = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
  const stockId = state.stocks[0].id
  state = addTransaction(
    state,
    { stockId, date: '2026-01-02', price: 10, shares: 100, commission: 0, type: '买入' },
    T1,
  )
  state = addTransaction(
    state,
    { stockId, date: '2026-01-03', price: 12, shares: -100, commission: 0, type: '卖出' },
    T2,
  )
  const [buy, sell] = state.transactions
  return addTTrade(
    state,
    { buyTransactionId: buy.id, sellTransactionId: sell.id, shares: 50 },
    T2,
  )
}

describe('软删除过滤', () => {
  it('墓碑交易不计入收益与流水', () => {
    const state = buildState()
    const sell = state.transactions[1]
    const next = deleteTransaction(state, sell.id, T3)

    expect(stockTransactions(next, state.stocks[0].id)).toHaveLength(1)
    expect(mergedProfit(next)).toBe(-1000)
    expect(accountProfit(next, state.accounts[0].id)).toBe(-1000)
    expect(tTradeDetails(next, state.stocks[0].id)).toHaveLength(0)
  })

  it('墓碑股票与账户不出现在汇总行', () => {
    const state = buildState()
    const afterStock = deleteStock(state, state.stocks[0].id, T3)
    expect(accountRows(afterStock)[0].stockCount).toBe(0)
    expect(accountRows(afterStock)[0].holdingCount).toBe(0)
    expect(mergedProfit(afterStock)).toBe(0)

    const afterAccount = deleteAccount(state, state.accounts[0].id, T3)
    expect(accountRows(afterAccount)).toHaveLength(0)
    expect(mergedProfit(afterAccount)).toBe(0)
  })

  it('账户收益与合并收益口径一致', () => {
    const state = buildState()
    expect(accountProfit(state, state.accounts[0].id)).toBe(200)
    expect(mergedProfit(state)).toBe(200)
  })

  it('账户写了墓碑但其下股票没写时，收益同样归零', () => {
    const local = buildState()
    // 手工构造这条退化形态：历史数据里可能只给父级写了墓碑，
    // 靠「从账户出发遍历股票」的口径兜住，而不是指望子级也一定有墓碑
    const partial = {
      ...local,
      accounts: local.accounts.map((account) => ({ ...account, deletedAt: T2 })),
    }

    expect(mergedProfit(partial)).toBe(0)
    expect(partial.stocks.some((item) => !item.deletedAt)).toBe(true)
  })

  it('账户被删除后其下股票与流水一并失效，收益归零', () => {
    const local = buildState()
    const deleted = deleteAccount(local, local.accounts[0].id, T2)

    expect(deleted.accounts[0].deletedAt).toBe(T2)
    expect(deleted.stocks.filter((item) => !item.deletedAt)).toHaveLength(0)
    expect(mergedProfit(deleted)).toBe(0)
    expect(stockTransactions(deleted, local.stocks[0].id)).toHaveLength(0)
  })
})

describe('转账与收益口径完全隔离', () => {
  /** 在同一份交易数据上叠两笔转账，逐项断言六个指标一个数都不变 */
  function withTransfers(): TradeState {
    const base = buildState()
    const accountId = base.accounts[0].id
    const first = addTransfer(
      base,
      { accountId, direction: 'in', amount: 50000, date: '2026-01-01' },
      T3,
    )
    return addTransfer(
      first,
      { accountId, direction: 'out', amount: 12000.5, date: '2026-01-04' },
      T3,
    )
  }

  it('收益、成本、建仓周期与做T 分摊都不受转账影响', () => {
    const mixed = withTransfers()
    // 同一份数据的「只有交易」版本：只把转账摘掉，账户与股票 ID 完全一致
    const base: TradeState = { ...mixed, transfers: [] }
    const stockId = mixed.stocks[0].id
    const accountId = mixed.accounts[0].id

    expect(mergedProfit(mixed)).toBe(mergedProfit(base))
    expect(accountProfit(mixed, accountId)).toBe(accountProfit(base, accountId))
    expect(stockProfit(mixed, stockId)).toBe(stockProfit(base, stockId))
    expect(stockSummary(stockTransactions(mixed, stockId))).toEqual(
      stockSummary(stockTransactions(base, stockId)),
    )
    expect(stockCycleSummary(stockTransactions(mixed, stockId))).toEqual(
      stockCycleSummary(stockTransactions(base, stockId)),
    )
    expect(accountRows(mixed)).toEqual(accountRows(base))
    expect(tTradeDetails(mixed, stockId)).toEqual(tTradeDetails(base, stockId))
  })

  it('转账倒序：日期新的在上，同日按创建时间兜底', () => {
    const base = buildState()
    const accountId = base.accounts[0].id
    let state = addTransfer(
      base,
      { accountId, direction: 'in', amount: 50000, date: '2026-01-01' },
      T1,
    )
    state = addTransfer(
      state,
      { accountId, direction: 'out', amount: 12000.5, date: '2026-01-04' },
      T2,
    )
    // 与第一笔同一天、但创建更晚：同日期时它应排在前面
    state = addTransfer(
      state,
      { accountId, direction: 'in', amount: 7000, date: '2026-01-01' },
      T3,
    )

    expect(transfersDesc(state).map((row) => row.amount)).toEqual([12000.5, 7000, 50000])
  })

  it('墓碑转账不出现在列表里', () => {
    const state = withTransfers()
    const deleted = deleteAccount(state, state.accounts[0].id, T3)

    expect(transfersDesc(state)).toHaveLength(2)
    expect(transfersDesc(deleted)).toHaveLength(0)
  })
})
