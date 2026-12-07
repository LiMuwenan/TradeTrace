import { describe, expect, it } from 'vitest'

import {
  accountLiveDedupeKeys,
  computeDedupeKey,
  createEmptyState,
  normalizeStockName,
  stockDedupeKey,
  tradeFieldIssues,
  transactionCost,
} from './types'
import type { TransactionTrade } from './types'

function trade(
  partial: Partial<TransactionTrade> & Pick<TransactionTrade, 'type'>,
): TransactionTrade {
  return {
    id: 'trade-1',
    stockId: 'stock-1',
    date: '2026-01-01',
    price: 0,
    shares: 0,
    commission: 0,
    source: 'manual',
    dedupeKey: '',
    createdAt: '2026-01-01T00:00:00.000Z',
    updatedAt: '2026-01-01T00:00:00.000Z',
    ...partial,
  }
}

describe('transactionCost', () => {
  it('买入为负费用，卖出为正收益，股息为收入', () => {
    expect(transactionCost(trade({ type: '买入', price: 10, shares: 100, commission: 5 }))).toBe(
      -1005,
    )
    expect(transactionCost(trade({ type: '卖出', price: 12, shares: -100, commission: 5 }))).toBe(
      1195,
    )
    expect(transactionCost(trade({ type: '股息', dividend: 50 }))).toBe(50)
  })

  it('负股息（红利税等调整）返回负数', () => {
    expect(transactionCost(trade({ type: '股息', dividend: -20 }))).toBe(-20)
  })
})

describe('computeDedupeKey', () => {
  const base = {
    date: '2026-01-02',
    type: '买入' as const,
    shares: 100,
    price: 10,
  }

  it('价格尾差归一化后键稳定', () => {
    expect(computeDedupeKey('600519', base)).toBe(
      computeDedupeKey('600519', { ...base, price: 10.004 }),
    )
  })

  it('手续费不是身份的一部分：先导（0）与次日补费（5.12）给出同一个键', () => {
    const noFee = { ...base, commission: 0 }
    const withFee = { ...base, commission: 5.12 }
    expect(computeDedupeKey('600519', noFee)).toBe(computeDedupeKey('600519', withFee))
    expect(computeDedupeKey('600519', noFee)).toBe('600519|2026-01-02|买入|100|10.00')
  })

  it('股票代码、日期、方向不同则键不同', () => {
    const key = computeDedupeKey('600519', base)
    expect(computeDedupeKey('000001', base)).not.toBe(key)
    expect(computeDedupeKey('600519', { ...base, date: '2026-01-03' })).not.toBe(key)
    expect(computeDedupeKey('600519', { ...base, type: '卖出', shares: -100 })).not.toBe(key)
  })

  it('股息用金额区分，不混入价格与手续费', () => {
    const dividend = { date: '2026-02-01', type: '股息' as const, shares: 0, price: 0, dividend: 50 }
    expect(computeDedupeKey('600519', dividend)).toBe('600519|2026-02-01|股息|0|50.00')
    expect(computeDedupeKey('600519', { ...dividend, dividend: 60 })).not.toBe(
      computeDedupeKey('600519', dividend),
    )
  })
})

describe('createEmptyState', () => {
  it('返回 v2 空状态并携带快照元信息', () => {
    expect(createEmptyState('device-1', '2026-01-01T00:00:00.000Z')).toEqual({
      schemaVersion: 2,
      deviceId: 'device-1',
      revision: 0,
      updatedAt: '2026-01-01T00:00:00.000Z',
      accounts: [],
      stocks: [],
      transactions: [],
      tTrades: [],
      transfers: [],
      feeConfigs: [],
    })
  })
})

describe('stockDedupeKey', () => {
  const base = {
    date: '2026-01-02',
    type: '买入' as const,
    shares: 100,
    price: 10,
  }

  it('有代码时用代码', () => {
    expect(stockDedupeKey({ name: '贵州茅台', code: '600519' })).toBe('600519')
    expect(stockDedupeKey({ name: '贵州茅台', code: ' 600519 ' })).toBe('600519')
  })

  it('无代码时用归一后的名称兜底', () => {
    expect(stockDedupeKey({ name: 'XD贵州茅台', code: '' })).toBe('贵州茅台')
    expect(stockDedupeKey({ name: 'ST工商银行', code: '   ' })).toBe('工商银行')
  })

  it('两只都没代码的不同股票不会互相判重', () => {
    const a = computeDedupeKey(stockDedupeKey({ name: '工商银行', code: '' }), base)
    const b = computeDedupeKey(stockDedupeKey({ name: '建设银行', code: '' }), base)
    expect(a).not.toBe(b)
    expect(a).toBe('工商银行|2026-01-02|买入|100|10.00')
  })

  it('有代码与无代码的同一只股票可能给出不同的键（已知取舍）', () => {
    const withCode = computeDedupeKey(stockDedupeKey({ name: '贵州茅台', code: '600519' }), base)
    const withoutCode = computeDedupeKey(stockDedupeKey({ name: '贵州茅台', code: '' }), base)
    expect(withCode).not.toBe(withoutCode)
  })
})

describe('normalizeStockName', () => {
  it('只剥前缀，不动名称本体', () => {
    expect(normalizeStockName('XD贵州茅台')).toBe('贵州茅台')
    expect(normalizeStockName('*ST康得')).toBe('康得')
    expect(normalizeStockName('贵州茅台')).toBe('贵州茅台')
  })

  it('剥完不足两字就保留原样，避免把名称剥没', () => {
    expect(normalizeStockName('ST中')).toBe('ST中')
    expect(normalizeStockName('N')).toBe('N')
  })

  it('去掉空白（含全角空格）', () => {
    expect(normalizeStockName(' 贵州　茅台 ')).toBe('贵州茅台')
  })
})

describe('tradeFieldIssues', () => {
  const base = {
    date: '2026-01-02',
    type: '买入' as const,
    price: 10,
    shares: 100,
    commission: 5,
  }

  it('合法买入与卖出没有意见', () => {
    expect(tradeFieldIssues(base)).toEqual([])
    expect(tradeFieldIssues({ ...base, type: '卖出', shares: -100 })).toEqual([])
  })

  it('日期按真实日历校验，2 月 31 日不合法', () => {
    expect(tradeFieldIssues({ ...base, date: '2026-02-31' })).toContain('交易日期不合法')
    expect(tradeFieldIssues({ ...base, date: '' })).toContain('交易日期不合法')
  })

  it('买入价格必须为正、股数不能为 0', () => {
    expect(tradeFieldIssues({ ...base, price: 0 })).toContain('价格不合法')
    expect(tradeFieldIssues({ ...base, price: -1 })).toContain('价格不合法')
    expect(tradeFieldIssues({ ...base, shares: 0 })).toContain('股数不能为 0')
  })

  it('股数符号与方向矛盾要报出来', () => {
    expect(tradeFieldIssues({ ...base, shares: -100 })).toContain('买入的股数必须为正')
    expect(tradeFieldIssues({ ...base, type: '卖出', shares: 100 })).toContain(
      '卖出的股数必须为负',
    )
  })

  it('手续费为负不合法', () => {
    expect(tradeFieldIssues({ ...base, commission: -5 })).toContain('手续费不合法')
  })

  it('股息只看金额与股数，价格列不参与（分红参数可能是任意值）', () => {
    const dividend = {
      date: '2026-01-20',
      type: '股息' as const,
      price: 0,
      shares: 0,
      commission: 0,
      dividend: 50,
    }
    expect(tradeFieldIssues(dividend)).toEqual([])
    expect(tradeFieldIssues({ ...dividend, shares: 100 })).toContain('股息行的股数必须为 0')
    expect(tradeFieldIssues({ ...dividend, dividend: undefined })).toContain('股息金额缺失')
  })
})

describe('accountLiveDedupeKeys', () => {
  it('只收本账户、未写墓碑的流水键', () => {
    const trades = [
      { stockId: 'a', dedupeKey: 'k1' },
      { stockId: 'b', dedupeKey: 'k2' },
      { stockId: 'a', dedupeKey: 'k3', deletedAt: 'now' },
    ]
    const state = {
      ...createEmptyState('d', 'now'),
      accounts: [{ id: 'acc', name: '华泰', createdAt: 'now', updatedAt: 'now' }],
      stocks: [
        { id: 'a', accountId: 'acc', name: 'A', code: '', createdAt: 'now', updatedAt: 'now' },
        { id: 'b', accountId: 'other', name: 'B', code: '', createdAt: 'now', updatedAt: 'now' },
        { id: 'c', accountId: 'acc', name: 'C', code: '', createdAt: 'now', updatedAt: 'now', deletedAt: 'now' },
      ],
      transactions: trades.map((trade, index) => ({
        id: `t${index}`,
        stockId: trade.stockId,
        date: '2026-01-02',
        price: 1,
        shares: 1,
        commission: 0,
        type: '买入' as const,
        source: 'manual' as const,
        dedupeKey: trade.dedupeKey,
        createdAt: 'now',
        updatedAt: 'now',
        ...(trade.deletedAt ? { deletedAt: trade.deletedAt } : {}),
      })),
    }

    expect([...accountLiveDedupeKeys(state, 'acc')]).toEqual(['k1'])
  })
})
