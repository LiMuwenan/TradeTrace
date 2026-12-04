import { describe, expect, it } from 'vitest'

import { parseAmountInput, parseDateInput, parseTimeInput } from './row-input'

describe('逐笔编辑：金额/数量输入', () => {
  it('正常数字', () => {
    expect(parseAmountInput('价格', '10.5')).toEqual({ value: 10.5 })
    expect(parseAmountInput('手续费', '0')).toEqual({ value: 0 })
    expect(parseAmountInput('股息金额', '-16.89')).toEqual({ value: -16.89 })
  })

  it('容忍千分位逗号（跟展示格式对齐，方便对照截图抄）', () => {
    expect(parseAmountInput('价格', '1,500.000')).toEqual({ value: 1500 })
    expect(parseAmountInput('股数', '10,000')).toEqual({ value: 10000 })
  })

  it('空值报错，绝不回落成 0', () => {
    expect(parseAmountInput('手续费', '')).toEqual({ error: '手续费要填数字' })
    expect(parseAmountInput('手续费', '   ')).toEqual({ error: '手续费要填数字' })
  })

  it('非数字报错', () => {
    expect(parseAmountInput('股数', '100股')).toEqual({ error: '股数要填数字' })
    expect(parseAmountInput('价格', '.')).toEqual({ error: '价格要填数字' })
  })

  it('负值不在这里拦：交给计划层报「价格不合法」这类明确原因', () => {
    expect(parseAmountInput('价格', '-5')).toEqual({ value: -5 })
  })
})

describe('逐笔编辑：日期输入', () => {
  it('只认 yyyy-MM-dd', () => {
    expect(parseDateInput('2026-01-02')).toEqual({ value: '2026-01-02' })
    expect(parseDateInput(' 2026-01-02 ')).toEqual({ value: '2026-01-02' })
  })

  it('格式不对给出示例', () => {
    expect(parseDateInput('2026-1-2')).toEqual({ error: '日期按 2026-01-02 的格式填' })
    expect(parseDateInput('2026/01/02')).toEqual({ error: '日期按 2026-01-02 的格式填' })
    expect(parseDateInput('')).toEqual({ error: '日期按 2026-01-02 的格式填' })
  })
})

describe('逐笔编辑：时间输入', () => {
  it('留空是合法的（对账单有些行没有时间）', () => {
    expect(parseTimeInput('')).toEqual({ value: '' })
    expect(parseTimeInput('   ')).toEqual({ value: '' })
  })

  it('个位数小时补零，和解析层产出保持同一形状', () => {
    expect(parseTimeInput('9:35')).toEqual({ value: '09:35' })
    expect(parseTimeInput('09:35')).toEqual({ value: '09:35' })
    expect(parseTimeInput('14:05')).toEqual({ value: '14:05' })
  })

  it('格式不对或越界都报错', () => {
    expect(parseTimeInput('0935')).toEqual({ error: '时间按 09:35 的格式填，或留空' })
    expect(parseTimeInput('9:3')).toEqual({ error: '时间按 09:35 的格式填，或留空' })
    expect(parseTimeInput('25:00')).toEqual({ error: '时间超出 00:00–23:59' })
    expect(parseTimeInput('12:60')).toEqual({ error: '时间超出 00:00–23:59' })
  })
})
