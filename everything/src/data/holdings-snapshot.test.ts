import { describe, expect, it } from 'vitest'

import { buildHoldingsSnapshot, normalizeBareCode } from './holdings-snapshot'
import { createEmptyState } from './types'
import type { Account, Stock, TradeState, TransactionTrade, TTrade } from './types'

const T0 = '2026-11-01T00:00:00.000Z'
const T1 = '2026-11-02T00:00:00.000Z'
const SNAPSHOT_OPTIONS = { snapshotId: 'snap-1', generatedAt: '2026-12-21T01:02:03Z' }

function account(id: string, name: string, deletedAt?: string): Account {
  return { id, name, createdAt: T0, updatedAt: T0, ...(deletedAt ? { deletedAt } : {}) }
}

function stock(
  id: string,
  accountId: string,
  name: string,
  code: string,
  deletedAt?: string,
): Stock {
  return {
    id,
    accountId,
    name,
    code,
    createdAt: T0,
    updatedAt: T0,
    ...(deletedAt ? { deletedAt } : {}),
  }
}

function trade(
  id: string,
  stockId: string,
  input: Pick<TransactionTrade, 'date' | 'type' | 'price' | 'shares' | 'commission'> &
    Partial<Pick<TransactionTrade, 'deletedAt' | 'legacyId'>>,
): TransactionTrade {
  return {
    id,
    stockId,
    date: input.date,
    type: input.type,
    price: input.price,
    shares: input.shares,
    commission: input.commission,
    source: 'manual',
    dedupeKey: id,
    createdAt: T0,
    updatedAt: T0,
    ...(input.deletedAt ? { deletedAt: input.deletedAt } : {}),
    ...(input.legacyId !== undefined ? { legacyId: input.legacyId } : {}),
  }
}

function tTrade(id: string, buyId: string, sellId: string, shares: number): TTrade {
  return {
    id,
    buyTransactionId: buyId,
    sellTransactionId: sellId,
    shares,
    createdAt: T0,
    updatedAt: T0,
  }
}

function stateWith(parts: Partial<TradeState>): TradeState {
  return { ...createEmptyState('device-1', T0), revision: 7, ...parts }
}

describe('buildHoldingsSnapshot', () => {
  it('多账户各出一行：清仓、软删除账户/股票/流水都不进快照', () => {
    const state = stateWith({
      accounts: [
        account('acc-1', '华泰证券'),
        account('acc-2', '浙商证券'),
        account('acc-3', '已删账户', T1),
      ],
      stocks: [
        stock('s-1', 'acc-1', '贵州茅台', '600519'),
        stock('s-2', 'acc-2', '平安银行', '000001'),
        stock('s-3', 'acc-1', '工商银行', '601398'),
        stock('s-4', 'acc-3', '已删账户股票', '600036'),
        stock('s-5', 'acc-1', '已删股票', '600000', T1),
        stock('s-6', 'acc-1', '被删流水测试', '601318'),
      ],
      transactions: [
        trade('t-1', 's-1', { date: '2026-11-03', type: '买入', price: 10, shares: 100, commission: 5 }),
        trade('t-2', 's-2', { date: '2026-10-01', type: '买入', price: 5, shares: 200, commission: 0 }),
        trade('t-3', 's-3', { date: '2026-09-01', type: '买入', price: 5, shares: 100, commission: 0 }),
        trade('t-4', 's-3', { date: '2026-09-10', type: '卖出', price: 6, shares: -100, commission: 0 }),
        trade('t-5', 's-4', { date: '2026-10-01', type: '买入', price: 30, shares: 100, commission: 0 }),
        trade('t-6', 's-5', { date: '2026-10-01', type: '买入', price: 10, shares: 100, commission: 0 }),
        trade('t-7', 's-6', { date: '2026-10-01', type: '买入', price: 20, shares: 100, commission: 0 }),
        trade('t-8', 's-6', {
          date: '2026-10-02',
          type: '卖出',
          price: 21,
          shares: -100,
          commission: 0,
          deletedAt: T1,
        }),
      ],
    })

    const snapshot = buildHoldingsSnapshot(state, SNAPSHOT_OPTIONS)

    expect(snapshot).toEqual({
      schemaVersion: 1,
      snapshotId: 'snap-1',
      generatedAt: '2026-12-21T01:02:03Z',
      dataRevision: 7,
      holdings: [
        {
          accountId: 'acc-1',
          accountName: '华泰证券',
          code: '600519',
          name: '贵州茅台',
          shares: 100,
          avgCost: 10.05,
          cycleCost: -1005,
          cycleStartDate: '2026-11-03',
        },
        {
          accountId: 'acc-1',
          accountName: '华泰证券',
          code: '601318',
          name: '被删流水测试',
          shares: 100,
          avgCost: 20,
          cycleCost: -2000,
          cycleStartDate: '2026-10-01',
        },
        {
          accountId: 'acc-2',
          accountName: '浙商证券',
          code: '000001',
          name: '平安银行',
          shares: 200,
          avgCost: 5,
          cycleCost: -1000,
          cycleStartDate: '2026-10-01',
        },
      ],
      unmapped: [],
    })
  })

  it('做T不影响持仓股数与成本', () => {
    const base = stateWith({
      accounts: [account('acc-1', '华泰证券')],
      stocks: [stock('s-1', 'acc-1', '贵州茅台', '600519')],
      transactions: [
        trade('buy', 's-1', { date: '2026-11-03', type: '买入', price: 10, shares: 200, commission: 5 }),
        trade('sell', 's-1', { date: '2026-11-10', type: '卖出', price: 12, shares: -100, commission: 6 }),
      ],
    })
    const withT = { ...base, tTrades: [tTrade('tt-1', 'buy', 'sell', 100)] }

    const withoutSnapshot = buildHoldingsSnapshot(base, SNAPSHOT_OPTIONS)
    const withSnapshot = buildHoldingsSnapshot(withT, SNAPSHOT_OPTIONS)

    expect(withSnapshot.holdings).toEqual(withoutSnapshot.holdings)
    expect(withSnapshot.holdings[0]).toMatchObject({
      shares: 100,
      cycleCost: -811,
      avgCost: 8.11,
      cycleStartDate: '2026-11-03',
    })
  })

  it('缺代码持仓不进 holdings，列入 unmapped，且不按名称反查代码', () => {
    const state = stateWith({
      accounts: [account('acc-1', '华泰证券')],
      stocks: [
        stock('s-1', 'acc-1', '贵州茅台', '600519'),
        stock('s-2', 'acc-1', '贵州茅台', ''),
        stock('s-3', 'acc-1', '已清仓缺代码', ''),
      ],
      transactions: [
        trade('t-1', 's-1', { date: '2026-11-03', type: '买入', price: 10, shares: 100, commission: 0 }),
        trade('t-2', 's-2', { date: '2026-11-04', type: '买入', price: 11, shares: 50, commission: 0 }),
        trade('t-3', 's-3', { date: '2026-11-04', type: '买入', price: 11, shares: 50, commission: 0 }),
        trade('t-4', 's-3', { date: '2026-11-05', type: '卖出', price: 12, shares: -50, commission: 0 }),
      ],
    })

    const snapshot = buildHoldingsSnapshot(state, SNAPSHOT_OPTIONS)

    expect(snapshot.holdings).toHaveLength(1)
    expect(snapshot.holdings[0]).toMatchObject({ code: '600519', shares: 100 })
    expect(snapshot.unmapped).toEqual([
      { accountName: '华泰证券', name: '贵州茅台', reason: 'missingCode' },
    ])
  })

  it('同账户同代码多条股票记录先合并：股数与周期成本相加、起始日取最早', () => {
    const state = stateWith({
      accounts: [account('acc-1', '华泰证券')],
      stocks: [
        stock('s-1', 'acc-1', '贵州茅台', '600519'),
        stock('s-2', 'acc-1', '贵州茅台二', 'sh600519'),
        stock('s-3', 'acc-1', '已清仓重复记录', '600519'),
      ],
      transactions: [
        trade('t-1', 's-1', { date: '2026-11-05', type: '买入', price: 10, shares: 100, commission: 5 }),
        trade('t-2', 's-2', { date: '2026-11-02', type: '买入', price: 11, shares: 200, commission: 0 }),
        trade('t-3', 's-3', { date: '2026-10-01', type: '买入', price: 9, shares: 100, commission: 0 }),
        trade('t-4', 's-3', { date: '2026-10-02', type: '卖出', price: 10, shares: -100, commission: 0 }),
      ],
    })

    const snapshot = buildHoldingsSnapshot(state, SNAPSHOT_OPTIONS)

    expect(snapshot.holdings).toEqual([
      {
        accountId: 'acc-1',
        accountName: '华泰证券',
        code: '600519',
        name: '贵州茅台二',
        shares: 300,
        avgCost: 10.6833,
        cycleCost: -3205,
        cycleStartDate: '2026-11-02',
      },
    ])
  })

  it('清仓后重开仓只取当前周期的成本与起始日；空持仓输出 []', () => {
    const reopened = stateWith({
      accounts: [account('acc-1', '华泰证券')],
      stocks: [stock('s-1', 'acc-1', '贵州茅台', '600519')],
      transactions: [
        trade('b1', 's-1', { date: '2026-01-01', type: '买入', price: 10, shares: 100, commission: 0 }),
        trade('s1', 's-1', { date: '2026-01-10', type: '卖出', price: 12, shares: -100, commission: 0 }),
        trade('b2', 's-1', { date: '2026-02-01', type: '买入', price: 20, shares: 200, commission: 10 }),
      ],
    })

    const snapshot = buildHoldingsSnapshot(reopened, SNAPSHOT_OPTIONS)
    expect(snapshot.holdings[0]).toMatchObject({
      shares: 200,
      cycleCost: -4010,
      avgCost: 20.05,
      cycleStartDate: '2026-02-01',
    })

    const empty = buildHoldingsSnapshot(stateWith({}), SNAPSHOT_OPTIONS)
    expect(empty.holdings).toEqual([])
    expect(empty.unmapped).toEqual([])
    expect(empty.dataRevision).toBe(7)
  })

  it('金额按协议精度四舍五入：cycleCost 两位、avgCost 四位', () => {
    const state = stateWith({
      accounts: [account('acc-1', '华泰证券')],
      stocks: [stock('s-1', 'acc-1', '贵州茅台', '600519')],
      transactions: [
        trade('b1', 's-1', {
          date: '2026-01-01',
          type: '买入',
          price: 10.1234,
          shares: 100,
          commission: 0.333,
        }),
      ],
    })

    const snapshot = buildHoldingsSnapshot(state, SNAPSHOT_OPTIONS)
    expect(snapshot.holdings[0].cycleCost).toBe(-1012.67)
    expect(snapshot.holdings[0].avgCost).toBe(10.1267)
  })

  it('股票名为空时用代码兜底，保证 name 非空', () => {
    const state = stateWith({
      accounts: [account('acc-1', '华泰证券')],
      stocks: [stock('s-1', 'acc-1', '   ', '600519')],
      transactions: [
        trade('t-1', 's-1', { date: '2026-11-03', type: '买入', price: 10, shares: 100, commission: 0 }),
      ],
    })

    expect(buildHoldingsSnapshot(state, SNAPSHOT_OPTIONS).holdings[0].name).toBe('600519')
  })
})

describe('normalizeBareCode', () => {
  it('常见前后缀归一为 6 位裸码，其余非空原样返回', () => {
    expect(normalizeBareCode('600519')).toBe('600519')
    expect(normalizeBareCode(' sh600519 ')).toBe('600519')
    expect(normalizeBareCode('SZ.000001')).toBe('000001')
    expect(normalizeBareCode('600519.SH')).toBe('600519')
    expect(normalizeBareCode('')).toBe('')
    expect(normalizeBareCode('abc')).toBe('abc')
  })
})
