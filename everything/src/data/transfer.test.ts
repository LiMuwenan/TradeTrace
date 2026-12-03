import { describe, expect, it } from 'vitest'

import { MAX_TRANSFER_AMOUNT, isTransferDateAllowed, parseTransferAmount } from './transfer'

describe('parseTransferAmount', () => {
  it('接受正整数与最多两位小数', () => {
    expect(parseTransferAmount('1')).toBe(1)
    expect(parseTransferAmount('50000')).toBe(50000)
    expect(parseTransferAmount('1234.5')).toBe(1234.5)
    expect(parseTransferAmount('1234.56')).toBe(1234.56)
    expect(parseTransferAmount('  800.00  ')).toBe(800)
  })

  it('拒绝 0、负数与空值', () => {
    expect(parseTransferAmount('0')).toBeNull()
    expect(parseTransferAmount('0.00')).toBeNull()
    expect(parseTransferAmount('-100')).toBeNull()
    expect(parseTransferAmount('')).toBeNull()
    expect(parseTransferAmount('   ')).toBeNull()
  })

  it('拒绝三位小数与非数字', () => {
    expect(parseTransferAmount('1.234')).toBeNull()
    expect(parseTransferAmount('12a')).toBeNull()
    expect(parseTransferAmount('1,000')).toBeNull()
    expect(parseTransferAmount('1e5')).toBeNull()
    expect(parseTransferAmount('.5')).toBeNull()
  })

  it('上限 1 亿，超过即拒绝', () => {
    expect(parseTransferAmount(String(MAX_TRANSFER_AMOUNT))).toBe(MAX_TRANSFER_AMOUNT)
    expect(parseTransferAmount(`${MAX_TRANSFER_AMOUNT}.01`)).toBeNull()
    expect(parseTransferAmount('999999999')).toBeNull()
  })
})

describe('isTransferDateAllowed', () => {
  const today = '2026-12-03'

  it('今天与过去可以，未来不行', () => {
    expect(isTransferDateAllowed(today, today)).toBe(true)
    expect(isTransferDateAllowed('2026-01-01', today)).toBe(true)
    expect(isTransferDateAllowed('2026-12-04', today)).toBe(false)
    expect(isTransferDateAllowed('2027-01-01', today)).toBe(false)
  })

  it('非法日期一律拒绝', () => {
    expect(isTransferDateAllowed('2026-02-30', today)).toBe(false)
    expect(isTransferDateAllowed('2026/01/01', today)).toBe(false)
    expect(isTransferDateAllowed('', today)).toBe(false)
  })
})
