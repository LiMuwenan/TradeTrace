import { describe, expect, it } from 'vitest'

import { tradeRowLines } from './trade-amounts'
import type { TransactionTrade } from './types'

/** 只填本模块关心的字段，其余给稳定的占位值 */
function trade(patch: Pick<TransactionTrade, 'type' | 'price' | 'shares' | 'commission'> &
  Partial<TransactionTrade>): TransactionTrade {
  return {
    id: 'tx-1',
    createdAt: '2026-12-03T00:00:00.000Z',
    updatedAt: '2026-12-03T00:00:00.000Z',
    stockId: 'stock-1',
    date: '2026-12-03',
    source: 'manual',
    dedupeKey: 'k',
    ...patch,
  }
}

function linesOf(tradeRow: TransactionTrade): [string, number][] {
  return tradeRowLines(tradeRow).map((line) => [line.label, line.value])
}

describe('tradeRowLines', () => {
  it.each([
    {
      name: '买入：成交额、手续费、应付',
      patch: { type: '买入' as const, price: 10, shares: 100, commission: 5 },
      expected: [
        ['成交额', 1000],
        ['手续费', 5],
        ['应付', 1005],
      ],
    },
    {
      name: '卖出：成交额、手续费、实收',
      patch: { type: '卖出' as const, price: 10.55, shares: -100, commission: 5.28 },
      expected: [
        ['成交额', 1055],
        ['手续费', 5.28],
        ['实收', 1049.72],
      ],
    },
    {
      name: '零股数买入：成交额 0，手续费照收，应付等于手续费',
      patch: { type: '买入' as const, price: 10, shares: 0, commission: 5 },
      expected: [
        ['成交额', 0],
        ['手续费', 5],
        ['应付', 5],
      ],
    },
    {
      name: '零股数卖出：成交额 0，手续费照收，实收为负手续费',
      patch: { type: '卖出' as const, price: 10, shares: 0, commission: 5 },
      expected: [
        ['成交额', 0],
        ['手续费', 5],
        ['实收', -5],
      ],
    },
    {
      name: '手续费为 0 也保留这一行，三行结构不随数据变形',
      patch: { type: '买入' as const, price: 10, shares: 100, commission: 0 },
      expected: [
        ['成交额', 1000],
        ['手续费', 0],
        ['应付', 1000],
      ],
    },
    {
      name: '三位小数价格带出的浮点尾差按分收掉',
      patch: { type: '买入' as const, price: 0.1 + 0.2, shares: 3, commission: 0.1 + 0.2 },
      expected: [
        ['成交额', 0.9],
        ['手续费', 0.3],
        ['应付', 1.2],
      ],
    },
  ])('$name', ({ patch, expected }) => {
    expect(linesOf(trade(patch))).toEqual(expected)
  })

  it('成交额取价格 × 股数绝对值，不看股数符号', () => {
    const buy = trade({ type: '买入', price: 12.345, shares: 300, commission: 0 })
    const sell = trade({ type: '卖出', price: 12.345, shares: -300, commission: 0 })
    expect(linesOf(buy)[0]).toEqual(['成交额', 3703.5])
    expect(linesOf(sell)[0]).toEqual(['成交额', 3703.5])
  })

  it('股息不产出金额行，股息金额仍由页面按原样显示', () => {
    const row = trade({ type: '股息', price: 0, shares: 0, commission: 0, dividend: 12.5 })
    expect(tradeRowLines(row)).toEqual([])
  })
})
