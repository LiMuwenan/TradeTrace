import { describe, expect, it } from 'vitest'

import { addAccount, addStock, addTransaction, ingestBatch } from './state'
import { accountProfit, mergedProfit, stockCycleSummary, stockTransactions } from './stats'
import { createEmptyState } from './types'
import type { BatchTradeDraft, TradeState } from './types'

const T0 = '2026-01-01T00:00:00.000Z'
const T1 = '2026-01-02T00:00:00.000Z'
const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/

function withAccount(name = '华泰'): { state: TradeState; accountId: string } {
  const state = addAccount(createEmptyState('device-1', T0), name, T0)
  return { state, accountId: state.accounts[0].id }
}

function buy(overrides: Partial<BatchTradeDraft> = {}): BatchTradeDraft {
  return {
    stockName: '贵州茅台',
    stockCode: '600519',
    date: '2026-01-02',
    time: '09:31:00',
    type: '买入',
    price: 10,
    shares: 100,
    commission: 5,
    sourceRef: { imageHash: 'hash-1', templateId: 'ths_statement_v1', lineNo: 3 },
    ...overrides,
  }
}

function drafts(items: Partial<BatchTradeDraft>[]): BatchTradeDraft[] {
  return items.map((item) => buy(item))
}

describe('批量入库：建股票与复用股票', () => {
  it('空账户一笔买入：建一只股票、写一笔流水，来源与溯源完整', () => {
    const { state, accountId } = withAccount()
    const result = ingestBatch(state, { accountId, trades: drafts([{}]) }, T1)

    expect(result.createdStocks).toHaveLength(1)
    expect(result.createdStocks[0].name).toBe('贵州茅台')
    expect(result.createdStocks[0].code).toBe('600519')
    expect(result.createdStocks[0].id).toMatch(UUID_V4)

    expect(result.inserted).toHaveLength(1)
    const trade = result.inserted[0]
    expect(trade.stockId).toBe(result.createdStocks[0].id)
    expect(trade.source).toBe('ocr')
    expect(trade.sourceRef).toEqual({
      imageHash: 'hash-1',
      templateId: 'ths_statement_v1',
      lineNo: 3,
      batchId: result.batchId,
    })
    expect(trade.dedupeKey).toBe('600519|2026-01-02|买入|100|10.00')
    expect(trade.createdAt).toBe(T1)
    expect(trade.updatedAt).toBe(T1)
    expect(result.batchId).toMatch(UUID_V4)
    expect(result.skipped).toEqual([])
  })

  it('同一批的所有流水共用一个批次标识，且与业务字段无关', () => {
    const { state, accountId } = withAccount()
    const result = ingestBatch(
      state,
      {
        accountId,
        trades: drafts([
          { date: '2026-01-02' },
          { stockName: '宁德时代', stockCode: '300750', date: '2026-01-03' },
        ]),
      },
      T1,
    )

    const batchIds = new Set(result.inserted.map((trade) => trade.sourceRef?.batchId))
    expect(batchIds.size).toBe(1)
    expect(batchIds.has(result.batchId)).toBe(true)
    // 溯源其余字段仍逐笔来自各自的截图
    expect(result.inserted[0].sourceRef?.imageHash).toBe('hash-1')
  })

  it('整批一次推进一个 revision，不出现中间态', () => {
    const { state, accountId } = withAccount()
    const result = ingestBatch(
      state,
      {
        accountId,
        trades: drafts([
          { stockName: '贵州茅台', stockCode: '600519' },
          { stockName: '宁德时代', stockCode: '300750', price: 20, shares: 200 },
        ]),
      },
      T1,
    )

    expect(result.createdStocks).toHaveLength(2)
    expect(result.inserted).toHaveLength(2)
    expect(result.state.revision).toBe(state.revision + 1)
    expect(result.state.transactions).toHaveLength(2)
    expect(result.state.stocks).toHaveLength(2)
  })

  it('同一批内同名（含除权前缀）只建一只股票，两笔挂同一个 stockId', () => {
    const { state, accountId } = withAccount()
    const result = ingestBatch(
      state,
      {
        accountId,
        trades: drafts([
          { stockName: 'XD贵州茅台', stockCode: '', date: '2026-01-02' },
          { stockName: '贵州茅台', stockCode: '', date: '2026-01-03', price: 11 },
        ]),
      },
      T1,
    )

    expect(result.createdStocks).toHaveLength(1)
    expect(result.inserted).toHaveLength(2)
    expect(new Set(result.inserted.map((trade) => trade.stockId)).size).toBe(1)
    expect(result.state.stocks).toHaveLength(1)
  })

  it('账户内已有同名股票时复用，不新建第二条', () => {
    const { state, accountId } = withAccount()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const stockId = seeded.stocks[0].id

    const result = ingestBatch(
      seeded,
      { accountId, trades: drafts([{ stockName: '贵州茅台', stockCode: '600519' }]) },
      T1,
    )

    expect(result.createdStocks).toEqual([])
    expect(result.inserted[0].stockId).toBe(stockId)
    expect(result.state.stocks).toHaveLength(1)
  })

  it('截图读到代码时补进已有股票；读不到代码时不把已有代码清空', () => {
    const { state, accountId } = withAccount()
    const seeded = addStock(state, { accountId, name: '工商银行', code: '' }, T0)

    const filled = ingestBatch(
      seeded,
      {
        accountId,
        trades: drafts([
          { stockName: '工商银行', stockCode: '601398', date: '2026-01-02' },
          { stockName: '工商银行', stockCode: '', date: '2026-01-03' },
        ]),
      },
      T1,
    )

    expect(filled.state.stocks).toHaveLength(1)
    expect(filled.state.stocks[0].code).toBe('601398')
    // 第二笔没读到代码，代码仍是第一笔补上的值
    expect(filled.inserted).toHaveLength(2)
  })

  it('别的账户的同名股票不算命中，仍在本账户新建', () => {
    const { state, accountId } = withAccount()
    const withOther = addAccount(state, '另一个账户', T0)
    const otherAccountId = withOther.accounts[1].id
    const seeded = addStock(withOther, { accountId: otherAccountId, name: '贵州茅台', code: '' }, T0)

    const result = ingestBatch(
      seeded,
      { accountId, trades: drafts([{ stockName: '贵州茅台', stockCode: '' }]) },
      T1,
    )

    expect(result.createdStocks).toHaveLength(1)
    expect(result.createdStocks[0].accountId).toBe(accountId)
  })

  it('已指定 stockId 时直接挂到那只股票上', () => {
    const { state, accountId } = withAccount()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '' }, T0)
    const stockId = seeded.stocks[0].id

    const result = ingestBatch(
      seeded,
      { accountId, trades: drafts([{ stockName: '随便写错的名字', stockId }]) },
      T1,
    )

    expect(result.createdStocks).toEqual([])
    expect(result.inserted[0].stockId).toBe(stockId)
  })
})

describe('批量入库：幂等', () => {
  it('同一批提交两次，第二次全部判重、不入库、不动状态', () => {
    const { state, accountId } = withAccount()
    const tradeDrafts = drafts([{}])

    const once = ingestBatch(state, { accountId, trades: tradeDrafts }, T1)
    const twice = ingestBatch(once.state, { accountId, trades: tradeDrafts }, T1)

    expect(once.inserted).toHaveLength(1)
    expect(twice.inserted).toEqual([])
    expect(twice.skipped).toHaveLength(1)
    expect(twice.skipped[0].reason).toBe('duplicate')
    expect(twice.state.transactions).toHaveLength(1)
    expect(twice.state.revision).toBe(once.state.revision)
  })

  it('同一批内撞键的第二笔按「已合并」跳过，不会写两条', () => {
    const { state, accountId } = withAccount()
    const result = ingestBatch(
      state,
      { accountId, trades: drafts([{}, {}]) },
      T1,
    )

    expect(result.inserted).toHaveLength(1)
    expect(result.skipped).toEqual([
      expect.objectContaining({ index: 1, reason: 'merged' }),
    ])
    expect(result.skipped[0].detail).toContain('第 1 笔')
  })

  it('与库内已有流水撞键标「疑似已导入」，与同批合并分开', () => {
    const { state, accountId } = withAccount()
    const once = ingestBatch(state, { accountId, trades: drafts([{}]) }, T1)
    const twice = ingestBatch(once.state, { accountId, trades: drafts([{}]) }, T1)

    expect(twice.skipped[0].reason).toBe('duplicate')
    expect(twice.skipped[0].detail).toContain('疑似已导入')
  })

  it('先按手续费 0 导入、次日费用更新（0 → 5.12）再导同一批：不产生第二笔', () => {
    const { state, accountId } = withAccount()
    // 收盘后导入：券商还没结算，费用列为 --，手续费只能是 0
    const settled = ingestBatch(state, { accountId, trades: drafts([{ commission: 0 }]) }, T1)
    expect(settled.inserted).toHaveLength(1)

    // 次日同一笔截图：价格股数不变，只多出 5.12 的手续费
    const nextDay = ingestBatch(
      settled.state,
      { accountId, trades: drafts([{ commission: 5.12 }]) },
      '2026-01-03T00:00:00.000Z',
    )

    expect(nextDay.inserted).toEqual([])
    expect(nextDay.skipped).toEqual([
      expect.objectContaining({ index: 0, reason: 'duplicate' }),
    ])
    expect(nextDay.state.transactions).toHaveLength(1)
    // 补导不会回头改已有那笔的手续费（ADR 0020：只认截图值或人填）
    expect(nextDay.state.transactions[0].commission).toBe(0)
  })

  it('同一天内先导后补（手续费 0 → 5.12）同样只留一笔', () => {
    const { state, accountId } = withAccount()
    const first = ingestBatch(state, { accountId, trades: drafts([{ commission: 0 }]) }, T1)
    const second = ingestBatch(first.state, { accountId, trades: drafts([{ commission: 5.12 }]) }, T1)

    expect(second.skipped.map((item) => item.reason)).toEqual(['duplicate'])
    expect(second.state.transactions).toHaveLength(1)
  })

  it('判重只看本账户：同一笔在另一个账户里不算重复', () => {
    const { state, accountId } = withAccount()
    const withOther = addAccount(state, '另一个账户', T0)
    const otherAccountId = withOther.accounts[1].id
    const first = ingestBatch(withOther, { accountId, trades: drafts([{}]) }, T1)

    const second = ingestBatch(first.state, { accountId: otherAccountId, trades: drafts([{}]) }, T1)

    expect(second.inserted).toHaveLength(1)
    expect(second.skipped).toEqual([])
  })

  it('整批判重时状态原样返回：不建空股票、不推进 revision', () => {
    const { state, accountId } = withAccount()
    const seeded = ingestBatch(state, { accountId, trades: drafts([{}]) }, T1)
    const again = ingestBatch(seeded.state, { accountId, trades: drafts([{}]) }, T1)

    expect(again.inserted).toEqual([])
    expect(again.createdStocks).toEqual([])
    expect(again.state).toBe(seeded.state)
    expect(again.state.stocks).toHaveLength(1)
    expect(again.state.revision).toBe(seeded.state.revision)
  })

  it('允许重复时，与库内撞键的笔照样入库（确认页手动勾回）', () => {
    const { state, accountId } = withAccount()
    const once = ingestBatch(state, { accountId, trades: drafts([{}]) }, T1)
    const twice = ingestBatch(
      once.state,
      { accountId, trades: drafts([{ allowDuplicate: true }]) },
      T1,
    )

    expect(twice.inserted).toHaveLength(1)
    expect(twice.skipped).toEqual([])
    expect(twice.state.transactions).toHaveLength(2)
  })

  it('允许重复也不会把同一批内的两笔变成两条（截图重叠仍合并）', () => {
    const { state, accountId } = withAccount()
    const result = ingestBatch(
      state,
      { accountId, trades: drafts([{ allowDuplicate: true }, { allowDuplicate: true }]) },
      T1,
    )

    expect(result.inserted).toHaveLength(1)
    expect(result.skipped.map((item) => item.reason)).toEqual(['merged'])
  })

  it('两只都没有代码的不同股票，同一天同价同量不算重复', () => {
    const { state, accountId } = withAccount()
    const result = ingestBatch(
      state,
      {
        accountId,
        trades: drafts([
          { stockName: '工商银行', stockCode: '' },
          { stockName: '建设银行', stockCode: '' },
        ]),
      },
      T1,
    )

    expect(result.createdStocks).toHaveLength(2)
    expect(result.inserted).toHaveLength(2)
    expect(result.skipped).toEqual([])
  })

  it('已软删除的流水不再参与判重，可以重新导入', () => {
    const { state, accountId } = withAccount()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const stockId = seeded.stocks[0].id
    const added = addTransaction(
      seeded,
      { stockId, date: '2026-01-02', price: 10, shares: 100, commission: 5, type: '买入' },
      T1,
    )
    const deleted = {
      ...added,
      transactions: added.transactions.map((trade) => ({ ...trade, deletedAt: T1 })),
    }

    const result = ingestBatch(
      deleted,
      { accountId, trades: drafts([{ stockName: '贵州茅台', stockCode: '600519' }]) },
      T1,
    )

    expect(result.inserted).toHaveLength(1)
    expect(result.skipped).toEqual([])
  })
})

describe('批量入库：非法行跳过而非整批失败', () => {
  it('日期为空、价格为负、买入股数为负的行被跳过，其余照常入库', () => {
    const { state, accountId } = withAccount()
    const result = ingestBatch(
      state,
      {
        accountId,
        trades: drafts([
          { date: '' },
          { price: -1 },
          { shares: -100 },
          { date: '2026-01-05', price: 12 },
        ]),
      },
      T1,
    )

    expect(result.inserted).toHaveLength(1)
    expect(result.skipped.map((item) => item.reason)).toEqual(['invalid', 'invalid', 'invalid'])
    expect(result.skipped.map((item) => item.index)).toEqual([0, 1, 2])
    expect(result.skipped.every((item) => item.detail.length > 0)).toBe(true)
  })

  it('整批都非法时状态原样返回，不推进 revision', () => {
    const { state, accountId } = withAccount()
    const result = ingestBatch(state, { accountId, trades: drafts([{ date: '' }]) }, T1)

    expect(result.inserted).toEqual([])
    expect(result.createdStocks).toEqual([])
    expect(result.state).toBe(state)
  })

  it('股息行没有股息金额、或股数不为 0，视为非法', () => {
    const { state, accountId } = withAccount()
    const result = ingestBatch(
      state,
      {
        accountId,
        trades: drafts([
          { type: '股息', shares: 0, price: 0, commission: 0 },
          { type: '股息', shares: 100, price: 10, commission: 0, dividend: 50 },
        ]),
      },
      T1,
    )

    expect(result.inserted).toEqual([])
    expect(result.skipped.map((item) => item.reason)).toEqual(['invalid', 'invalid'])
  })

  it('账户不存在或已删除时整批拒绝，不产出状态', () => {
    const { state } = withAccount()
    expect(() => ingestBatch(state, { accountId: 'nope', trades: [] }, T1)).toThrow()
    const deleted = { ...state, accounts: state.accounts.map((item) => ({ ...item, deletedAt: T1 })) }
    expect(() => ingestBatch(deleted, { accountId: deleted.accounts[0].id, trades: [] }, T1)).toThrow()
  })
})

describe('批量入库：与手工录入同口径', () => {
  /** 手工逐笔录入同一组交易，作为对照 */
  function manual(accountId: string, items: BatchTradeDraft[], now: string): TradeState {
    let state = addStock(
      { ...createEmptyState('device-1', T0), accounts: [{ id: accountId, name: '华泰', createdAt: T0, updatedAt: T0 }] },
      { accountId, name: '贵州茅台', code: '600519' },
      now,
    )
    const stockId = state.stocks[0].id
    for (const item of items) {
      state = addTransaction(
        state,
        {
          stockId,
          date: item.date,
          price: item.price,
          shares: item.shares,
          commission: item.commission,
          type: item.type,
          ...(item.dividend !== undefined ? { dividend: item.dividend } : {}),
          ...(item.time !== undefined ? { time: item.time } : {}),
        },
        now,
      )
    }
    return state
  }

  function six(state: TradeState) {
    const stockId = state.stocks[0].id
    const summary = stockCycleSummary(stockTransactions(state, stockId))
    return {
      持有股数: summary.totalShares,
      持仓成本: summary.avgCost,
      持仓收益: summary.cycleCost,
      总成本: summary.totalAvgCost,
      总收益: summary.totalCost,
      清仓收益: summary.totalCost - summary.cycleCost,
    }
  }

  it('清仓重开仓：跨周期的六项指标与手工录入一致', () => {
    const { state, accountId } = withAccount()
    const items = drafts([
      { date: '2026-01-02', price: 10, shares: 100, commission: 5 },
      { date: '2026-01-05', price: 13, shares: -100, commission: 5, type: '卖出' },
      { date: '2026-01-08', price: 9, shares: 300, commission: 8 },
    ])

    const ocr = ingestBatch(state, { accountId, trades: items }, T1).state
    const byHand = manual(accountId, items, T1)

    expect(six(ocr)).toEqual(six(byHand))
    // 手算：第一轮 1295 - 1005 = 290 已结算，重开仓后持仓成本按新周期算
    expect(six(ocr)).toEqual({
      持有股数: 300,
      持仓成本: 2708 / 300,
      持仓收益: -2708,
      总成本: 2418 / 300,
      总收益: -2418,
      清仓收益: 290,
    })
  })

  it('买、卖、再买：六项指标与手工录入完全一致', () => {
    const { state, accountId } = withAccount()
    const items = drafts([
      { date: '2026-01-02', price: 10, shares: 100, commission: 5 },
      { date: '2026-01-03', price: 12, shares: -50, commission: 5, type: '卖出' },
      { date: '2026-01-04', price: 11, shares: 200, commission: 6 },
    ])

    const ocr = ingestBatch(state, { accountId, trades: items }, T1).state
    const byHand = manual(accountId, items, T1)

    expect(six(ocr)).toEqual(six(byHand))
    expect(accountProfit(ocr, accountId)).toBeCloseTo(accountProfit(byHand, accountId), 10)
    expect(mergedProfit(ocr)).toBeCloseTo(mergedProfit(byHand), 10)
  })

  it('股息与负股息（红利税补缴）经批量入口入库后收益口径与手工一致', () => {
    const { state, accountId } = withAccount()
    const items = drafts([
      { date: '2026-01-02', price: 10, shares: 100, commission: 5 },
      { date: '2026-01-20', type: '股息', price: 0, shares: 0, commission: 0, dividend: 50 },
      { date: '2026-02-10', type: '股息', price: 0, shares: 0, commission: 0, dividend: -12.5 },
    ])

    const ocr = ingestBatch(state, { accountId, trades: items }, T1).state
    const byHand = manual(accountId, items, T1)

    expect(six(ocr)).toEqual(six(byHand))
    // 股息是收入、负股息是费用，两者都进总收益：-1005 + 50 - 12.5
    expect(six(ocr)['总收益']).toBeCloseTo(-967.5, 10)
  })
})
