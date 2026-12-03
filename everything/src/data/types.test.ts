import { describe, expect, it } from 'vitest'

import { computeDedupeKey, createEmptyState, normalizeStockName, stockDedupeKey, transactionCost } from './types'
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
    commission: 5,
  }

  it('价格与手续费尾差归一化后键稳定', () => {
    expect(computeDedupeKey('600519', base)).toBe(
      computeDedupeKey('600519', { ...base, price: 10.004, commission: 5.001 }),
    )
  })

  it('股票代码、日期、方向不同则键不同', () => {
    const key = computeDedupeKey('600519', base)
    expect(computeDedupeKey('000001', base)).not.toBe(key)
    expect(computeDedupeKey('600519', { ...base, date: '2026-01-03' })).not.toBe(key)
    expect(computeDedupeKey('600519', { ...base, type: '卖出', shares: -100 })).not.toBe(key)
  })

  it('股息用金额区分，不混入价格与手续费', () => {
    const dividend = { date: '2026-02-01', type: '股息' as const, shares: 0, price: 0, commission: 0, dividend: 50 }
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
    commission: 5,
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
    expect(a).toBe('工商银行|2026-01-02|买入|100|10.00|5.00')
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
