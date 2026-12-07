import { describe, expect, it } from 'vitest'

import { matchOperation, parseThsStatement } from './parse-ths'
import {
  badDateFixture,
  baseHeader,
  buyFixture,
  cappedTaxRowsFixture,
  crossYearFixture,
  crowdedColumnsFixture,
  dateRangeBannerFixture,
  dividendFixture,
  ipoFixture,
  lostRowsPairFixture,
  misreadAmountSamples,
  misreadAmountsFixture,
  missingOperationHeaderFixture,
  reverseRepoFixture,
  sellFixture,
  splitGlyphTaxFixture,
  taxFixture,
  taxWithoutTimeFixture,
  transferFixture,
  truncatedFixture,
  truncatedTaxPairFixture,
  wanlianDeviceFixture,
} from './fixtures/ths'
import { wanlianBlankFeeFixture, wanlianFixture, wanlianNoHeaderFixture } from './fixtures/wanlian'

describe('matchOperation：关键词边界', () => {
  it('只对税补缴放一个字的余量：末字缺省仍认，裸「税补」不认', () => {
    expect(matchOperation('股息红利税补缴-工商银行')).toMatchObject({
      type: '税补缴',
      name: '工商银行',
    })
    expect(matchOperation('股息红利税补-工商银行')).toMatchObject({ type: '税补缴', name: '工商银行' })
    expect(matchOperation('红利税补-工商银行')).toMatchObject({ type: '税补缴', name: '工商银行' })

    expect(matchOperation('税补-工商银行')).toBeNull()
    expect(matchOperation('费用税补-工商银行')).toBeNull()
  })
})

describe('parseThsStatement', () => {
  it('买入：方向、名称、价格、数量、费用、时间与日期', () => {
    const result = parseThsStatement(buyFixture(), { imageWidth: 400, today: '2026-10-25' })
    expect(result.templateId).toBe('ths_statement_v1')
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

  it('卖出：shares 为负，费用取截图值', () => {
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

  it('「缴」被读成「纟敫」时仍识别为税补缴', () => {
    const row = parseThsStatement(splitGlyphTaxFixture(), {
      imageWidth: 400,
      today: '2026-12-06',
    }).candidates[0]
    expect(row).toMatchObject({ type: '股息', dividend: -11.82, shares: 0, price: 0 })
    expect(row.note).toContain('股息红利税补缴')
  })

  it('只有日期没有时间的红利税补缴行：时间空、股息为负、价格与股数为 0', () => {
    const result = parseThsStatement(taxWithoutTimeFixture(), { imageWidth: 400, today: '2026-12-06' })

    expect(result.candidates).toHaveLength(1)
    expect(result.candidates[0]).toMatchObject({
      type: '股息',
      dividend: -4.24,
      date: '2026-06-30',
      time: '',
      price: 0,
      shares: 0,
    })
    expect(result.candidates[0].note).toContain('股息红利税补缴')
  })

  it('连着的三行税补缴：包括末字「缴」没读出来的那行，全部进来', () => {
    const result = parseThsStatement(cappedTaxRowsFixture(), {
      imageWidth: 400,
      today: '2026-12-06',
    })

    expect(result.candidates.map((row) => [row.type, row.dividend, row.time])).toEqual([
      ['买入', undefined, '10:31'],
      ['股息', -1, '16:00'],
      ['股息', -11.82, ''],
      ['股息', -5.07, ''],
    ])
    // 三行税补缴一笔都没丢，也没有任何行掉进未归属
    expect(result.skipped).toEqual([])
  })

  it('相邻两行都认不出：各留一条未归属行，不并成一条', () => {
    const result = parseThsStatement(lostRowsPairFixture(), {
      imageWidth: 400,
      today: '2026-12-06',
    })

    const orphans = result.skipped.filter((row) => row.kind === '未归属行')
    expect(orphans).toHaveLength(2)
    expect(orphans[0].raw).toContain('-30.22')
    expect(orphans[1].raw).toContain('-1.51')
  })

  it('末字漏读的税补缴连成两行：各成一笔，不再当未归属行', () => {
    const result = parseThsStatement(truncatedTaxPairFixture(), {
      imageWidth: 400,
      today: '2026-12-06',
    })

    expect(result.candidates.map((row) => [row.type, row.dividend, row.date])).toEqual([
      ['买入', undefined, '2026-06-30'],
      ['股息', -30.22, '2026-10-30'],
      ['股息', -1.51, '2026-10-30'],
    ])
    expect(result.candidates[1].note).toContain('股息红利税补缴')
    expect(result.skipped).toEqual([])
  })

  it('带日期但没有金额的说明横幅不是流水行，不记未归属行', () => {
    const result = parseThsStatement(dateRangeBannerFixture(), {
      imageWidth: 400,
      today: '2026-12-06',
    })

    expect(result.candidates).toHaveLength(1)
    expect(result.skipped).toEqual([])
  })

  it('日期格读成月份格式或非法日月时不猜日期，整行判无法识别', () => {
    for (const when of ['2026-10', '13-32', '02-31']) {
      const result = parseThsStatement(badDateFixture(when), { imageWidth: 400, today: '2026-12-06' })
      expect(result.candidates).toEqual([])
      expect(result.skipped.map((row) => row.reason)).toEqual(['缺少可识别的日期'])
    }
  })

  it('逆回购丢弃并单列：GC001 / R-001 / 204xxx / 1318xx 不进候选笔，也不算没能识别', () => {
    const result = parseThsStatement(reverseRepoFixture(), {
      imageWidth: 400,
      today: '2026-12-06',
    })

    // 普通卖出照常解析，逆回购一个都不留
    expect(result.candidates.map((row) => [row.type, row.name])).toEqual([['卖出', '工商银行']])

    const repo = result.skipped.filter((row) => row.kind === '逆回购')
    expect(repo).toHaveLength(4)
    expect(repo[0].raw).toContain('GC001')
    expect(repo[0].raw).toContain('336.00')
    expect(repo[0].raw).toContain('1.200')
    expect(repo.map((row) => row.raw.split(' | ').join(' '))).toEqual(
      expect.arrayContaining([
        expect.stringContaining('204001'),
        expect.stringContaining('131880'),
        expect.stringContaining('R-001'),
      ]),
    )
    expect(result.skipped.some((row) => row.kind === '无法识别')).toBe(false)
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

  it('费用列是 `--`：手续费记 0 并标注「券商尚未更新」，不按金额反推', () => {
    const result = parseThsStatement(wanlianFixture(), { imageWidth: 1260, today: '2026-12-04' })
    const row = result.candidates.find((candidate) => candidate.name === '比亚迪')

    expect(row).toMatchObject({
      price: 72.94,
      shares: 100,
      amount: 7294,
      commission: 0,
      feeMissing: 'pending',
    })
    // 「券商还没结算」是数据没到，不是读得不准：不挂警告，也不扣置信度
    expect(row?.warnings).toEqual([])
    expect(row?.confidence).toBeCloseTo(0.95, 5)
  })

  it('费用列空白：手续费记 0 并标注「没读到」，与 `--` 分开', () => {
    const row = parseThsStatement(wanlianBlankFeeFixture(), { imageWidth: 1260, today: '2026-12-04' }).candidates.find(
      (candidate) => candidate.name === '比亚迪',
    )

    expect(row).toMatchObject({ commission: 0, feeMissing: 'unread' })
    expect(row?.warnings).toEqual([])
  })

  it('万联的占位是一根破折号（`—`）：同样算「券商尚未更新」', () => {
    const lines = wanlianFixture().map((line) => (line.text === '--' ? { ...line, text: '—' } : line))
    const row = parseThsStatement(lines, { imageWidth: 1260, today: '2026-12-04' }).candidates.find(
      (candidate) => candidate.name === '比亚迪',
    )

    expect(row).toMatchObject({ commission: 0, feeMissing: 'pending' })
  })

  it('手续费读到了就只认截图值，不留 feeMissing 标记', () => {
    const row = parseThsStatement(buyFixture(), { imageWidth: 400, today: '2026-10-25' }).candidates[0]
    expect(row.commission).toBe(5.09)
    expect(row.feeMissing).toBeUndefined()
  })

  it('金额格多出第三位小数：按两位小数记账，不把多出的位当费用', () => {
    // 万联那批图里 `22,650.002` 的实际金额就是 22,650.00（9.060×2500），费用格写着 `—`
    const lines = wanlianFixture().map((line) =>
      line.text === '22,650.00' ? { ...line, text: '22,650.002' } : line,
    )
    const row = parseThsStatement(lines, { imageWidth: 1260, today: '2026-12-04' }).candidates.find(
      (candidate) => candidate.price === 9.06,
    )

    expect(row).toMatchObject({ amount: 22650, commission: 0 })
    expect(row?.feeMissing).toBeDefined()
    expect(row?.warnings.join()).toContain('小数位多于两位')
  })

  it('表头被整行读成一行时不当表头：按流水行对齐，不标「列位不可信」', () => {
    // 真机 ML Kit 把「操作 价格/数量 金额/费用」读成一行：三个锚点会落在同一个 x 上
    const lines = wanlianFixture().filter(
      (line) => !['操作', '价格/数量', '金额/费用'].includes(line.text),
    )
    lines.push({ text: '操作 价格/数量 金额/费用', x: 50, y: 1190, width: 1100, height: 38, confidence: 1 })

    const result = parseThsStatement(lines, { imageWidth: 1260, today: '2026-12-04' })

    expect(result.candidates).toHaveLength(6)
    expect(result.columnsTrusted).toBe(true)
    expect(result.warnings.join()).toContain('表头没读到或对不上')
    expect(result.warnings.join()).not.toContain('列位不可信')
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

  it('万联版式：价格与数量同处合并列，逆回购单列，其余六笔全部解析', () => {
    const result = parseThsStatement(wanlianFixture(), { imageWidth: 1260, today: '2026-12-04' })
    expect(result.candidates.map((row) => [row.type, row.name, row.price, row.shares])).toEqual([
      ['买入', '比亚迪', 72.94, 100],
      ['卖出', '工商银行', 9.06, -2500],
      ['买入', '工商银行', 9.02, 2500],
      ['买入', '工商银行', 9.1, 2400],
      ['卖出', '工商银行', 9.17, -1400],
      ['卖出', '工商银行', 9.07, -1500],
    ])
    expect(result.skipped.map((row) => row.kind)).toEqual(['逆回购'])
  })

  it('表头整行漏读时按流水行的列位置对齐，结果与读到表头时一致', () => {
    const result = parseThsStatement(wanlianNoHeaderFixture(), { imageWidth: 1260, today: '2026-12-04' })
    expect(result.candidates.map((row) => [row.type, row.name, row.price, row.shares])).toEqual([
      ['买入', '比亚迪', 72.94, 100],
      ['卖出', '工商银行', 9.06, -2500],
      ['买入', '工商银行', 9.02, 2500],
      ['买入', '工商银行', 9.1, 2400],
      ['卖出', '工商银行', 9.17, -1400],
      ['卖出', '工商银行', 9.07, -1500],
    ])
    expect(result.skipped.map((row) => row.kind)).toEqual(['逆回购'])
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

  it('表头缺「操作」时按流水行的列位置对齐：股数回到价格列，两笔都出得来', () => {
    const result = parseThsStatement(missingOperationHeaderFixture(), {
      imageWidth: 400,
      today: '2026-10-25',
    })

    // 不声不响地整图 0 笔才是原来的缺陷：推断分界后候选笔照常出
    expect(result.candidates.map((row) => [row.type, row.name, row.price, row.shares])).toEqual([
      ['买入', '工商银行', 8.5, 1000],
      ['卖出', '贵州茅台', 1500, -100],
    ])
    expect(result.columnsTrusted).toBe(true)
    expect(result.warnings).toContain('表头没读到或对不上，已按流水行的列位置对齐，请核对字段')
  })

  it('真机读出的万联对账单（表头并成一行、日期缩进 56px）：三笔按列位对齐，不再整图 0 笔', () => {
    const result = parseThsStatement(wanlianDeviceFixture(), { imageWidth: 900, today: '2026-12-04' })

    expect(
      result.candidates.map((row) => [row.date, row.time, row.type, row.name, row.price, row.shares, row.amount, row.commission]),
    ).toEqual([
      ['2026-12-04', '09:31', '买入', '工商银行', 9.02, 2500, 22550, 0],
      ['2026-12-03', '09:42', '买入', '工商银行', 9.1, 2400, 21841.75, 1.75],
      ['2026-12-03', '09:35', '卖出', '工商银行', 9.17, -1400, 12830.55, 7.45],
    ])
    expect(result.columnsTrusted).toBe(true)
    // 金额格多印的第三位小数只报警，绝不记成手续费
    expect(result.candidates[0].warnings.join()).toContain('多出的 2 未计入费用')
  })

  it('列全挤在一处推不出分界：照常出笔，但标「列位不可信」', () => {
    const result = parseThsStatement(crowdedColumnsFixture(), { imageWidth: 400, today: '2026-10-25' })

    // 兜底列宽接不住任何一列：一笔也解不出，只能如实报告列位不可信
    expect(result.candidates).toEqual([])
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
