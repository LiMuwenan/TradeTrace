import { describe, expect, it } from 'vitest'

import { normalizeAmountCell, readAmountCell } from './amount-text'

describe('normalizeAmountCell', () => {
  it('千分位被读成小数点时还原成真实金额', () => {
    expect(normalizeAmountCell('-16.795.17')).toBe('-16795.17')
    expect(normalizeAmountCell('2.345.678.90')).toBe('2345678.90')
    // 带前导零的尾段（金额与费用被粘在一起）沿用同一形状判断
    expect(normalizeAmountCell('22.550.002')).toBe('22550.002')
  })

  it('正常小数不受影响', () => {
    expect(normalizeAmountCell('85.600')).toBe('85.600')
    expect(normalizeAmountCell('-8,505.09')).toBe('-8,505.09')
    expect(normalizeAmountCell('0.00')).toBe('0.00')
  })

  it('逐字断开的金额去掉数字内部的空格', () => {
    expect(normalizeAmountCell('1 0 , 589 . 70')).toBe('10,589.70')
    expect(normalizeAmountCell('- 1 6 . 7 9 5 . 1 7')).toBe('-16795.17')
  })

  it('金额与费用是两个完整数字时保留分隔空格', () => {
    expect(normalizeAmountCell('22,650.00 2')).toBe('22,650.00 2')
    expect(normalizeAmountCell('166.21 --')).toBe('166.21 --')
  })

  it('全角数字与标点先转半角', () => {
    expect(normalizeAmountCell('－１６．７９５．１７')).toBe('-16795.17')
    expect(normalizeAmountCell('８，５００．００')).toBe('8,500.00')
  })
})

describe('readAmountCell', () => {
  it('金额与费用各占一行：第一行是金额，第二行才是费用', () => {
    expect(readAmountCell(['22,650.00', '2.00'])).toEqual({
      amount: '22,650.00',
      fee: '2.00',
      surplus: '',
      noise: '',
    })
    expect(readAmountCell(['-21,841.75', '1.75'])).toEqual({
      amount: '-21,841.75',
      fee: '1.75',
      surplus: '',
      noise: '',
    })
  })

  it('金额格多出第三位小数：只裁掉、不当费用，交回 surplus 让调用方报警', () => {
    expect(readAmountCell(['22,650.002', '--'])).toEqual({
      amount: '22,650.00',
      fee: null,
      surplus: '2',
      noise: '',
    })
    expect(readAmountCell(['22,550.002'])).toMatchObject({ amount: '22,550.00', fee: null, surplus: '2' })
  })

  it('金额行里读到第二个数也不当费用：费用不在这行', () => {
    expect(readAmountCell(['22,650.00 2'])).toMatchObject({ amount: '22,650.00', fee: null, noise: '2' })
  })

  it('只有占位符时金额与费用都算没读到', () => {
    expect(readAmountCell(['--'])).toMatchObject({ amount: null, fee: null })
    expect(readAmountCell([])).toMatchObject({ amount: null, fee: null })
  })
})
