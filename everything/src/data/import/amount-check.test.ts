import { describe, expect, it } from 'vitest'

import { amountMismatch, amountMismatchIssue } from './amount-check'

const base = { type: '买入' as const, price: 10, shares: 100, commission: 5, amount: 1005 }

describe('amountMismatchIssue', () => {
  it('金额与「价格×股数±费用」一致时没有问题', () => {
    expect(amountMismatchIssue(base)).toBeNull()
    // 卖出的净额是「成交额 − 手续费」
    expect(
      amountMismatchIssue({ ...base, type: '卖出', shares: -100, amount: 995 }),
    ).toBeNull()
  })

  it('相对差在 0.5% 以内放过', () => {
    expect(amountMismatchIssue({ ...base, amount: 1010 })).toBeNull()
  })

  it('超过 0.5% 返回可读原因，带上两个数', () => {
    const issue = amountMismatchIssue({ ...base, amount: 1011 })

    expect(issue).toContain('相差超过 0.5%')
    expect(issue).toContain('1005.00')
    expect(issue).toContain('1011.00')
  })

  it('没有截图金额或股息行不做交叉校验', () => {
    expect(amountMismatchIssue({ ...base, amount: undefined })).toBeNull()
    expect(amountMismatchIssue({ ...base, type: '股息', price: 0, shares: 0, amount: 5000 })).toBeNull()
  })

  it('价格/股数非法时不参与比较', () => {
    expect(amountMismatchIssue({ ...base, price: Number.NaN })).toBeNull()
  })

  it('费用列缺失的行按「不含费」比对：人补的手续费不会被自己判成金额对不上', () => {
    // 336 元的成交、5 元手续费占 1.5%：含费比对必然阻断，不含费就与截图一致
    const input = { type: '买入' as const, price: 3.36, shares: 100, commission: 5, amount: 336 }

    expect(amountMismatchIssue(input)).toContain('价格×股数±费用')
    expect(amountMismatchIssue({ ...input, feeIncluded: false })).toBeNull()
  })

  it('不含费比对仍会拦住读错的金额，并且文案只说价格×股数', () => {
    const issue = amountMismatchIssue({
      type: '买入',
      price: 3.36,
      shares: 100,
      commission: 0,
      amount: 340,
      feeIncluded: false,
    })

    expect(issue).toContain('成交金额与价格×股数相差超过 0.5%')
    expect(issue).not.toContain('±费用')
  })

  it('期望值为 0 时只看截图金额是否为 0', () => {
    expect(amountMismatch(0, 0)).toBe(false)
    expect(amountMismatch(0, 1)).toBe(true)
  })
})
