import { describe, expect, it } from 'vitest'

import { calculateFee, canAutoCalcFee, feeText } from './fee-calc'
import type { AccountFeeConfig } from './types'

const AT = '2026-12-03T00:00:00.000Z'

/** 全佣账户：买卖都万 2.5、最低 5 元、收过户费，卖出另收印花税 */
function config(patch: Partial<AccountFeeConfig> = {}): AccountFeeConfig {
  return {
    id: 'fee-1',
    accountId: 'acc-1',
    commissionIncludesRegFee: true,
    buy: { commissionRateBp: 2.5, minCommission: 5, transferFee: true },
    sell: { commissionRateBp: 2.5, minCommission: 5, transferFee: true, stampDuty: true },
    createdAt: AT,
    updatedAt: AT,
    ...patch,
  }
}

interface Case {
  name: string
  price: number
  shares: number
  side: 'buy' | 'sell'
  config: AccountFeeConfig
  expected: { commission: number; transferFee: number; stampDuty: number; total: number }
}

const cases: Case[] = [
  {
    // 成交额 1000 → 佣金 0.25 低于最低 5，按 5 元收
    name: '最低佣金生效：成交额小时的佣金补到 5 元',
    price: 10,
    shares: 100,
    side: 'buy',
    config: config(),
    expected: { commission: 5, transferFee: 0.01, stampDuty: 0, total: 5.01 },
  },
  {
    // 成交额 100000 → 佣金 25 > 5
    name: '最低佣金不生效：成交额大时按佣金率算',
    price: 100,
    shares: 1000,
    side: 'buy',
    config: config(),
    expected: { commission: 25, transferFee: 1, stampDuty: 0, total: 26 },
  },
  {
    name: '买入不收印花税',
    price: 100,
    shares: 1000,
    side: 'buy',
    config: config(),
    expected: { commission: 25, transferFee: 1, stampDuty: 0, total: 26 },
  },
  {
    name: '卖出收印花税：佣金 + 过户费 + 印花税',
    price: 100,
    shares: 1000,
    side: 'sell',
    config: config(),
    expected: { commission: 25, transferFee: 1, stampDuty: 50, total: 76 },
  },
  {
    name: '买入过户费开关关闭时不收',
    price: 100,
    shares: 1000,
    side: 'buy',
    config: config({
      buy: { commissionRateBp: 2.5, minCommission: 5, transferFee: false },
    }),
    expected: { commission: 25, transferFee: 0, stampDuty: 0, total: 25 },
  },
  {
    name: '卖出过户费开关关闭时不收',
    price: 100,
    shares: 1000,
    side: 'sell',
    config: config({
      sell: { commissionRateBp: 2.5, minCommission: 5, transferFee: false, stampDuty: true },
    }),
    expected: { commission: 25, transferFee: 0, stampDuty: 50, total: 75 },
  },
  {
    name: '卖出印花税开关关闭时不收',
    price: 100,
    shares: 1000,
    side: 'sell',
    config: config({
      sell: { commissionRateBp: 2.5, minCommission: 5, transferFee: true, stampDuty: false },
    }),
    expected: { commission: 25, transferFee: 1, stampDuty: 0, total: 26 },
  },
  {
    // 净佣：2.5/10000 + 0.00541% = 0.0003041，100000 × 0.0003041 = 30.41
    name: '净佣在佣金率上补规费 0.00541%',
    price: 100,
    shares: 1000,
    side: 'buy',
    config: config({ commissionIncludesRegFee: false }),
    expected: { commission: 30.41, transferFee: 1, stampDuty: 0, total: 31.41 },
  },
  {
    name: '净佣同样受最低佣金兜底',
    price: 10,
    shares: 100,
    side: 'buy',
    config: config({ commissionIncludesRegFee: false }),
    expected: { commission: 5, transferFee: 0.01, stampDuty: 0, total: 5.01 },
  },
  {
    // 20020 × 0.00025 = 5.005，四舍五入进到 5.01
    name: '舍入边界：5.005 进位到 5.01',
    price: 20.02,
    shares: 1000,
    side: 'buy',
    config: config(),
    expected: { commission: 5.01, transferFee: 0.2, stampDuty: 0, total: 5.21 },
  },
  {
    // 2500 × 0.000402 = 1.005 → 1.01；2500 × 0.00001 = 0.025 → 0.03
    // 每项先舍入再相加得 1.04；若先加总再舍入只有 1.03
    name: '每项分别四舍五入后再相加，不是先加总再取整',
    price: 2.5,
    shares: 1000,
    side: 'buy',
    config: config({
      buy: { commissionRateBp: 4.02, minCommission: 0, transferFee: true },
    }),
    expected: { commission: 1.01, transferFee: 0.03, stampDuty: 0, total: 1.04 },
  },
  {
    name: '卖出股数为负时按绝对值算成交额',
    price: 100,
    shares: -1000,
    side: 'sell',
    config: config(),
    expected: { commission: 25, transferFee: 1, stampDuty: 50, total: 76 },
  },
]

describe('单笔手续费计算', () => {
  it.each(cases)('$name', ({ price, shares, side, config: feeConfig, expected }) => {
    const fee = calculateFee({ side, price, shares, config: feeConfig })
    expect(fee).toEqual(expected)
  })

  it('成交额为 0 时不计算', () => {
    expect(calculateFee({ side: 'buy', price: 0, shares: 1000, config: config() })).toBeNull()
    expect(calculateFee({ side: 'buy', price: 10, shares: 0, config: config() })).toBeNull()
  })

  it('价格非法时不计算', () => {
    expect(calculateFee({ side: 'buy', price: Number.NaN, shares: 1000, config: config() })).toBeNull()
  })

  it('账户未配置费率时返回 null，由用户手填', () => {
    expect(calculateFee({ side: 'buy', price: 10, shares: 1000, config: undefined })).toBeNull()
  })

  it('佣金率为 0、无最低佣金时只收固定费用', () => {
    const fee = calculateFee({
      side: 'sell',
      price: 100,
      shares: 1000,
      config: config({
        buy: { commissionRateBp: 0, minCommission: 0, transferFee: true },
        sell: { commissionRateBp: 0, minCommission: 0, transferFee: true, stampDuty: true },
      }),
    })
    expect(fee).toEqual({ commission: 0, transferFee: 1, stampDuty: 50, total: 51 })
  })
})

describe('手续费文本', () => {
  it('固定两位小数，便于直接填进输入框', () => {
    const fee = calculateFee({ side: 'buy', price: 100, shares: 1000, config: config() })
    expect(feeText(fee)).toBe('26.00')
  })

  it('算不出来时是空串，不是 0', () => {
    expect(feeText(null)).toBe('')
  })
})

describe('哪些交易参与自动计算', () => {
  it('手工新建的交易参与', () => {
    expect(canAutoCalcFee({ source: 'manual', editing: false })).toBe(true)
  })

  it('导入与 OCR 来源不参与', () => {
    expect(canAutoCalcFee({ source: 'import', editing: false })).toBe(false)
    expect(canAutoCalcFee({ source: 'ocr', editing: false })).toBe(false)
  })

  it('已保存的历史交易在编辑态不参与，保留用户已有的数字', () => {
    expect(canAutoCalcFee({ source: 'manual', editing: true })).toBe(false)
    expect(canAutoCalcFee({ source: 'import', editing: true })).toBe(false)
  })
})
