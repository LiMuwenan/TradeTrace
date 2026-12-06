import { describe, expect, it } from 'vitest'

import { parseThsStatement } from './parse-ths'
import {
  baseHeader,
  buyFixture,
  crossYearFixture,
  dividendFixture,
  ipoFixture,
  misreadAmountSamples,
  misreadAmountsFixture,
  missingOperationHeaderFixture,
  sellFixture,
  taxFixture,
  transferFixture,
  truncatedFixture,
} from './fixtures/ths'
import { wanlianFixture, wanlianNoHeaderFixture } from './fixtures/wanlian'

describe('parseThsStatement', () => {
  it('买入：方向、名称、价格、数量、费用、时间与日期', () => {
    const result = parseThsStatement(buyFixture(), { imageWidth: 400, today: '2026-10-25' })
    expect(result.templateId).toBe('ths_zheshang_v1')
    expect(result.accountHint).toBe('浙商证券 *4768')
    expect(result.skipped).toHaveLength(0)
    const row = result.candidates[0]
    expect(row).toMatchObject({
      type: '买入',
      name: '工商银行',
      date: '2026-10-23',
      time: '09:49',
      price: 8.5,
      shares: 1000,
      commission: 5.09,
      amount: 8505.09,
    })
    expect(row.warnings).toEqual([])
    expect(result.columnsTrusted).toBe(true)
  })

  it('卖出：shares 为负，费用由金额反推一致', () => {
    const row = parseThsStatement(sellFixture(), { imageWidth: 400, today: '2026-10-25' }).candidates[0]
    expect(row).toMatchObject({ type: '卖出', name: '贵州茅台', price: 1500, shares: -100, commission: 5 })
    expect(row.warnings).toEqual([])
  })

  it('股息入账：价格列不得作为成交价，dividend 为正', () => {
    const row = parseThsStatement(dividendFixture(), { imageWidth: 400, today: '2026-10-25' }).candidates[0]
    expect(row).toMatchObject({ type: '股息', shares: 0, price: 0, dividend: 166.21, commission: 0 })
    expect(row.note).toContain('8.58')
    expect(row.warnings).toEqual([])
  })

  it('红利税补缴：dividend 为负并带说明', () => {
    const row = parseThsStatement(taxFixture(), { imageWidth: 400, today: '2026-10-25' }).candidates[0]
    expect(row).toMatchObject({ type: '股息', dividend: -16.89, shares: 0, price: 0 })
    expect(row.note).toContain('红利税补缴')
  })

  it('银证转账与申购配号被跳过并标注类型', () => {
    const transfer = parseThsStatement(transferFixture(), { imageWidth: 400, today: '2026-10-25' })
    expect(transfer.candidates).toHaveLength(0)
    expect(transfer.skipped.map((s) => s.kind)).toEqual(['银证转账', '银证转账'])

    const ipo = parseThsStatement(ipoFixture(), { imageWidth: 400, today: '2026-10-25' })
    expect(ipo.candidates).toHaveLength(0)
    expect(ipo.skipped[0].kind).toBe('申购配号')
  })

  it('金额列截断：仍产出候选但带警告且置信度低', () => {
    const row = parseThsStatement(truncatedFixture(), { imageWidth: 400, today: '2026-10-25' }).candidates[0]
    expect(row.price).toBe(10)
    expect(row.shares).toBe(500)
    expect(row.warnings.join()).toContain('金额缺失')
    expect(row.confidence).toBeLessThan(0.7)
  })

  it('跨年：每行使用所属月份分组的年份', () => {
    const result = parseThsStatement(crossYearFixture(), { imageWidth: 400, today: '2027-01-10' })
    expect(result.candidates.map((c) => c.date)).toEqual(['2026-12-31', '2027-01-04'])
  })

  it('月份行带折叠图标（V/^/A）时仍能识别分组年份', () => {
    const lines = crossYearFixture().map((l) =>
      l.text === '2026-12' ? { ...l, text: 'V 2026-12' } : l.text === '2027-01' ? { ...l, text: '^ 2027-01' } : l,
    )
    const result = parseThsStatement(lines, { imageWidth: 400, today: '2027-01-10' })
    expect(result.candidates.map((c) => c.date)).toEqual(['2026-12-31', '2027-01-04'])
  })

  it('手续费只认截图值：金额与字段对不上时不在解析层判对错', () => {
    const lines = buyFixture().map((l) => (l.text === '-8,505.09' ? { ...l, text: '-8,600.00' } : l))
    const result = parseThsStatement(lines, { imageWidth: 400, today: '2026-10-25' })
    const row = result.candidates[0]

    // 金额保留截图值，费用保留截图上的 5.09；对不上由导入计划的 0.5% 判定阻断
    expect(row).toMatchObject({ amount: 8600, commission: 5.09 })
    expect(row.warnings).toEqual([])
  })

  it('OCR 把日期与时间粘在一起（11-1913:00）仍能解析', () => {
    const lines = buyFixture().map((l) =>
      l.text === '买 10-23 09:49' ? { ...l, text: '更10-2309:49' } : l,
    )
    const row = parseThsStatement(lines, { imageWidth: 400, today: '2026-10-25' }).candidates[0]
    expect(row.date).toBe('2026-10-23')
    expect(row.time).toBe('09:49')
  })

  it('万联版式：价格与数量同处合并列，七笔全部解析', () => {
    const result = parseThsStatement(wanlianFixture(), { imageWidth: 1260, today: '2026-12-04' })
    expect(result.candidates.map((row) => [row.type, row.name, row.price, row.shares])).toEqual([
      ['卖出', 'GC001', 1.2, -280],
      ['买入', '比亚迪', 72.94, 100],
      ['卖出', '工商银行', 9.06, -2500],
      ['买入', '工商银行', 9.02, 2500],
      ['买入', '工商银行', 9.1, 2400],
      ['卖出', '工商银行', 9.17, -1400],
      ['卖出', '工商银行', 9.07, -1500],
    ])
    expect(result.skipped).toHaveLength(0)
  })

  it('表头整行漏读时按流水行的列位置对齐，结果与读到表头时一致', () => {
    const result = parseThsStatement(wanlianNoHeaderFixture(), { imageWidth: 1260, today: '2026-12-04' })
    expect(result.candidates.map((row) => [row.type, row.name, row.price, row.shares])).toEqual([
      ['卖出', 'GC001', 1.2, -280],
      ['买入', '比亚迪', 72.94, 100],
      ['卖出', '工商银行', 9.06, -2500],
      ['买入', '工商银行', 9.02, 2500],
      ['买入', '工商银行', 9.1, 2400],
      ['卖出', '工商银行', 9.17, -1400],
      ['卖出', '工商银行', 9.07, -1500],
    ])
    expect(result.skipped).toHaveLength(0)
  })

  it('筛选横幅里的「买入」「卖出」字样不算一笔交易', () => {
    const banner = Array.from({ length: 30 }, (_, i) => ({
      text: '当前页面处于已筛选中，按类型筛选了“买入”、“卖出”、“银证转账”、“分红派息”。',
      x: 20,
      y: 200 + i * 60,
      width: 1210,
      height: 40,
      confidence: 0.95,
    }))
    const result = parseThsStatement(banner, { imageWidth: 1260, today: '2026-12-04' })
    expect(result.candidates).toHaveLength(0)
    expect(result.skipped).toHaveLength(0)
  })

  it('股息入账金额为负视为税补缴口径错误并提示', () => {
    const lines = dividendFixture().map((l) => (l.text === '166.21' ? { ...l, text: '-166.21' } : l))
    const row = parseThsStatement(lines, { imageWidth: 400, today: '2026-10-25' }).candidates[0]
    expect(row.dividend).toBe(-166.21)
    expect(row.warnings.join()).toContain('负股息')
  })

  it('表头缺「操作」且股数被切进金额列：退回比例列宽照常出笔，但标「列位不可信」', () => {
    const result = parseThsStatement(missingOperationHeaderFixture(), {
      imageWidth: 400,
      today: '2026-10-25',
    })

    // 不声不响地整图 0 笔才是原来的缺陷：现在候选笔照常出，只是不装作可靠
    expect(result.candidates.map((row) => [row.type, row.name, row.price, row.shares])).toEqual([
      ['买入', '工商银行', 8.5, 1000],
      ['卖出', '贵州茅台', 1500, -100],
    ])
    expect(result.columnsTrusted).toBe(false)
    expect(result.warnings).toContain('列位不可信，请核对字段')
  })

  it('列位可信的截图不会被误标', () => {
    const result = parseThsStatement(wanlianNoHeaderFixture(), { imageWidth: 1260, today: '2026-12-04' })
    expect(result.columnsTrusted).toBe(true)
    expect(result.warnings.join()).not.toContain('列位不可信')
  })

  it('空图没有列位可判断，不标「列位不可信」', () => {
    const empty = parseThsStatement([], { imageWidth: 400, today: '2026-10-25' })
    expect(empty.candidates).toEqual([])
    expect(empty.columnsTrusted).toBe(true)
    expect(empty.warnings).toEqual([])

    // 只有表头、没有流水行（整页空状态）同理
    const headerOnly = parseThsStatement(baseHeader(), { imageWidth: 400, today: '2026-10-25' })
    expect(headerOnly.candidates).toEqual([])
    expect(headerOnly.columnsTrusted).toBe(true)
    expect(headerOnly.warnings).toEqual([])
  })

  it('审计的 10 笔千分位误读全部还原成真实金额', () => {
    const result = parseThsStatement(misreadAmountsFixture(), {
      imageWidth: 400,
      today: '2026-12-06',
    })

    expect(result.candidates).toHaveLength(misreadAmountSamples.length)
    expect(result.candidates.map((row) => [row.amount, row.commission])).toEqual(
      misreadAmountSamples.map((sample) => [sample.expectedAmount, sample.expectedCommission]),
    )
  })

  it('金额塌成 16.8、手续费变成 17 的那一笔：还原成 16,795.17 与 5.17', () => {
    const result = parseThsStatement(misreadAmountsFixture(), {
      imageWidth: 400,
      today: '2026-12-06',
    })
    const row = result.candidates.find((candidate) => candidate.date === '2026-09-10')

    expect(row).toMatchObject({
      type: '买入',
      price: 83.95,
      shares: 200,
      amount: 16795.17,
      commission: 5.17,
    })
    expect(row?.warnings).toEqual([])
  })

  it('金额被逐字断开的单元格仍能读出完整金额', () => {
    const lines = buyFixture().map((l) =>
      l.text === '-8,505.09' ? { ...l, text: '- 8 , 5 0 5 . 0 9' } : l,
    )
    const row = parseThsStatement(lines, { imageWidth: 400, today: '2026-10-25' }).candidates[0]

    expect(row).toMatchObject({ price: 8.5, shares: 1000, amount: 8505.09, commission: 5.09 })
    expect(row.warnings).toEqual([])
  })
})
