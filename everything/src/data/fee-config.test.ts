import { describe, expect, it } from 'vitest'

import {
  COMMISSION_RATE_MAX_BP,
  REG_FEE_RATE_PERCENT,
  STAMP_DUTY_RATE_PERCENT,
  TRANSFER_FEE_RATE_PERCENT,
  REFERENCE_COMMISSION_BP,
  REFERENCE_MIN_COMMISSION,
  activeFeeConfig,
  describeFeeConfig,
  formatCommissionRateBp,
  formatMoneyInput,
  parseCommissionRateBp,
  parseMoneyInput,
} from './fee-config'
import type { AccountFeeConfig, TradeState } from './types'
import { createEmptyState } from './types'

const AT = '2026-12-03T00:00:00.000Z'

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

describe('佣金率的单位与解析', () => {
  it('用户按「万分之」输入，原样存成万分之，不做百分比换算', () => {
    expect(parseCommissionRateBp('2.5')).toBe(2.5)
    expect(parseCommissionRateBp('1.2')).toBe(1.2)
    expect(parseCommissionRateBp('0.85')).toBe(0.85)
  })

  it('空、负数、非数字都不算有效输入', () => {
    expect(parseCommissionRateBp('')).toBeNull()
    expect(parseCommissionRateBp('   ')).toBeNull()
    expect(parseCommissionRateBp('-1')).toBeNull()
    expect(parseCommissionRateBp('万2.5')).toBeNull()
    expect(parseCommissionRateBp('2.5.1')).toBeNull()
  })

  it('超过监管上限 0.3%（万 30）的佣金率被拒绝', () => {
    expect(parseCommissionRateBp('30')).toBe(COMMISSION_RATE_MAX_BP)
    expect(parseCommissionRateBp('30.01')).toBeNull()
  })

  it('多输的小数位就近取舍，不保留脏尾数', () => {
    expect(parseCommissionRateBp('2.50004')).toBe(2.5)
  })

  it('回填输入框时去掉无意义的尾零', () => {
    expect(formatCommissionRateBp(2.5)).toBe('2.5')
    expect(formatCommissionRateBp(3)).toBe('3')
    expect(formatCommissionRateBp(0.85)).toBe('0.85')
  })

  it('固定费率与调研结论一致，界面文案与 06 的计算共用这一份', () => {
    expect(TRANSFER_FEE_RATE_PERCENT).toBe(0.001)
    expect(STAMP_DUTY_RATE_PERCENT).toBe(0.05)
    expect(REG_FEE_RATE_PERCENT).toBe(0.00541)
  })

  it('参考默认值只用于界面提示，是万 2.5 与最低 5 元', () => {
    expect(REFERENCE_COMMISSION_BP).toBe(2.5)
    expect(REFERENCE_MIN_COMMISSION).toBe(5)
  })
})

describe('最低佣金的解析', () => {
  it('接受整数与两位小数，拒绝更多小数位与非数字', () => {
    expect(parseMoneyInput('5')).toBe(5)
    expect(parseMoneyInput('5.5')).toBe(5.5)
    expect(parseMoneyInput('0')).toBe(0)
    expect(parseMoneyInput('5.555')).toBeNull()
    expect(parseMoneyInput('五元')).toBeNull()
    expect(parseMoneyInput('')).toBeNull()
  })

  it('负数被拒绝', () => {
    expect(parseMoneyInput('-5')).toBeNull()
  })

  it('回填输入框时去掉无意义的尾零', () => {
    expect(formatMoneyInput(5)).toBe('5')
    expect(formatMoneyInput(5.5)).toBe('5.5')
  })
})

describe('按账户取费率', () => {
  it('没有配置时返回 undefined，不凭空造一份默认费率', () => {
    const state: TradeState = createEmptyState('device-1', AT)
    expect(activeFeeConfig(state, 'acc-1')).toBeUndefined()
  })

  it('取该账户未删除的那一份', () => {
    const state: TradeState = {
      ...createEmptyState('device-1', AT),
      feeConfigs: [config()],
    }
    expect(activeFeeConfig(state, 'acc-1')?.buy.commissionRateBp).toBe(2.5)
    expect(activeFeeConfig(state, 'acc-2')).toBeUndefined()
  })

  it('墓碑的配置不算生效', () => {
    const state: TradeState = {
      ...createEmptyState('device-1', AT),
      feeConfigs: [config({ deletedAt: AT })],
    }
    expect(activeFeeConfig(state, 'acc-1')).toBeUndefined()
  })
})

describe('费率摘要文案', () => {
  it('全佣账户只说佣金率与最低佣金', () => {
    expect(describeFeeConfig(config())).toBe('万 2.5 · 最低 5 元')
  })

  it('净佣账户点明「净佣」，避免用户以为已含规费', () => {
    expect(describeFeeConfig(config({ commissionIncludesRegFee: false }))).toBe(
      '万 2.5 · 最低 5 元 · 净佣',
    )
  })

  it('最低佣金为 0 时说「无最低」', () => {
    const zero = config({
      buy: { commissionRateBp: 1.2, minCommission: 0, transferFee: true },
      sell: { commissionRateBp: 1.2, minCommission: 0, transferFee: true, stampDuty: true },
    })
    expect(describeFeeConfig(zero)).toBe('万 1.2 · 无最低')
  })

  it('买入与卖出佣金率不同时两个都写出来', () => {
    const split = config({
      sell: { commissionRateBp: 1.5, minCommission: 5, transferFee: true, stampDuty: true },
    })
    expect(describeFeeConfig(split)).toBe('买 万 2.5 / 卖 万 1.5 · 最低 5 元')
  })
})
