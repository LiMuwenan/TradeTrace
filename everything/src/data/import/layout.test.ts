import { describe, expect, it } from 'vitest'

import type { OcrLine } from './types'
import {
  anchorsFitLines,
  assignColumn,
  boundsFitLines,
  boundsFromAnchors,
  findHeaderAnchors,
  groupIntoBands,
  inferColumnBounds,
  resolveColumns,
} from './layout'
import { wanlianDeviceFixture } from './fixtures/ths'

function line(text: string, x: number, y: number, width = 60, height = 20): OcrLine {
  return { text, x, y, width, height, confidence: 0.95 }
}

const header = [
  line('操作', 10, 100, 40),
  line('价格/数量', 150, 100, 80),
  line('金额/费用', 280, 100, 80),
]

/** 一条两行式流水（合并列版式）：操作/价格/金额在上，日期/数量/费用在下 */
function wanlianRow(y: number, name: string): OcrLine[] {
  return [
    line(name, 60, y, 300),
    line('9.060', 673, y, 128),
    line('22,650.00', 940, y, 200),
    line('12-04 11:03', 100, y + 80, 290),
    line('2500', 690, y + 80, 111),
    line('--', 1143, y + 80, 57),
  ]
}

describe('layout', () => {
  it('按纵坐标聚行带，容差内合并、超出另起一带', () => {
    const bands = groupIntoBands([
      line('证券买入-工商银行', 10, 160),
      line('8.500', 150, 161),
      line('买 10-23 09:49', 10, 181),
      line('1000', 150, 182),
    ])
    expect(bands).toHaveLength(2)
    expect(bands[0].lines.map((l) => l.text)).toEqual(['证券买入-工商银行', '8.500'])
    expect(bands[1].lines.map((l) => l.text)).toEqual(['买 10-23 09:49', '1000'])
  })

  it('表头三列锚点可定位', () => {
    expect(findHeaderAnchors(header)).toEqual({ op: 10, price: 150, amount: 280 })
    expect(findHeaderAnchors([line('随便', 1, 1)])).toBeNull()
  })

  it('整条表头被读成一行时不算表头：锚点会全落在同一个 x 上', () => {
    expect(
      findHeaderAnchors([line('操作 价格/数量 金额/费用', 36, 100, 600)]),
    ).toBeNull()
    // 只并了两列（价格/数量 + 金额/费用）同样不可用
    expect(
      findHeaderAnchors([line('操作', 36, 100, 40), line('价格/数量 金额/费用', 400, 100, 400)]),
    ).toBeNull()
  })

  it('OCR 常见误识别：繁体金額/全額/金颜、价格/教量、前缀竖线，仍能定位', () => {
    for (const amountText of ['金額/费用①', '全額/費用0', '金颜/费用①', '金额/费用']) {
      expect(
        findHeaderAnchors([
          line('|操作', 10, 100),
          line('价格/教量', 150, 100),
          line(amountText, 280, 100),
        ]),
      ).toEqual({ op: 10, price: 150, amount: 280 })
    }
  })

  it('列归属按分界线', () => {
    const bounds = boundsFromAnchors(findHeaderAnchors(header)!)
    expect(assignColumn(line('证券买入', 12, 160, 120), bounds)).toBe('op')
    expect(assignColumn(line('8.500', 152, 160), bounds)).toBe('price')
    expect(assignColumn(line('-8,505.09', 285, 160), bounds)).toBe('amount')
  })

  it('表头锚点接不住价格列（整行读成一整块、金额列读进价格列）时判定为对不上', () => {
    const body = [...wanlianRow(200, '卖出-工商银行'), ...wanlianRow(300, '买入-工商银行')]
    // 三列锚点重合：所有行都会被推进金额列
    expect(anchorsFitLines({ op: 50, price: 50, amount: 50 }, body)).toBe(false)
    // 金额列读到了价格列的位置：价格列被挤空
    expect(anchorsFitLines({ op: 50, price: 570, amount: 570 }, body)).toBe(false)
    // 本版式真实的表头锚点是对得上的
    expect(anchorsFitLines({ op: 50, price: 570, amount: 930 }, body)).toBe(true)
  })

  it('没有表头时按流水行推断分界：价格与数量归价格列，金额与费用归金额列', () => {
    const body = [
      ...wanlianRow(200, '卖出-工商银行'),
      ...wanlianRow(300, '买入-工商银行'),
      // 月份分组行里的涨跌数字是噪声，只出现一次，不该占掉一处空白
      line('171.07', 458, 150, 110),
    ]
    const bounds = inferColumnBounds(body, 1260)!
    expect(assignColumn(line('卖出-工商银行', 60, 200), bounds)).toBe('op')
    expect(assignColumn(line('12-04 11:03', 100, 280), bounds)).toBe('op')
    expect(assignColumn(line('9.060', 673, 200), bounds)).toBe('price')
    expect(assignColumn(line('2500', 690, 280), bounds)).toBe('price')
    expect(assignColumn(line('22,650.00', 940, 200), bounds)).toBe('amount')
    expect(assignColumn(line('--', 1143, 280), bounds)).toBe('amount')
  })

  it('流水行太少或没有明显列间距时不给推断，交给兜底', () => {
    expect(inferColumnBounds([line('9.060', 673, 200)], 1260)).toBeNull()
    const crowded = Array.from({ length: 8 }, (_, i) => line(`${i}`, 100 + i * 10, 200 + i * 30))
    expect(inferColumnBounds(crowded, 1260)).toBeNull()
  })

  it('定列优先级：表头对得上用表头；对不上先按流水行推断，推断不成才兜底', () => {
    const body = [...wanlianRow(200, '卖出-工商银行'), ...wanlianRow(300, '买入-工商银行')]

    // 三列锚点重合的表头不可用：流水行自己的列位置还站得住，用它
    expect(resolveColumns(body, { op: 50, price: 570, amount: 570 }, 1260)).toMatchObject({
      source: 'body',
      columnsTrusted: true,
    })
    // 没有表头、流水行分界能对上：按流水行对齐
    expect(resolveColumns(body, null, 1260)).toMatchObject({ source: 'body', columnsTrusted: true })
    // 没有流水行也没有表头：谈不上列位，兜底且不标不可信
    expect(resolveColumns([], null, 1260)).toMatchObject({ source: 'fallback', columnsTrusted: true })

    const zheshang = [
      line('证券买入-工商银行', 10, 160, 200),
      line('8.500', 150, 160),
      line('-8,505.09', 280, 160),
      line('买 10-23 09:49', 10, 180, 200),
      line('1000', 150, 180),
      line('5.09', 280, 180),
    ]
    expect(resolveColumns(zheshang, { op: 10, price: 150, amount: 280 }, 400)).toMatchObject({
      source: 'header',
      columnsTrusted: true,
    })
  })

  it('自检两判据都过才算可信：价格列接得住行、金额列没有股数形状的整数', () => {
    const body = [...wanlianRow(200, '卖出-工商银行'), ...wanlianRow(300, '买入-工商银行')]
    expect(resolveColumns(body, null, 1260)).toMatchObject({ source: 'body', columnsTrusted: true })

    // 价格列被挤空：比例判据不过
    expect(anchorsFitLines({ op: 50, price: 570, amount: 570 }, body)).toBe(false)
  })

  it('股数比金额靠左时，最大的两处空白把股数留在价格列，推断才成立', () => {
    const body = [
      line('证券买入-工商银行', 10, 160, 200),
      line('8.500', 150, 160),
      line('-8,505.09', 280, 160),
      line('买 10-23 09:49', 10, 180, 200),
      line('1000', 200, 180),
      line('5.09', 280, 180),
      line('证券卖出-贵州茅台', 10, 220, 200),
      line('1,500.000', 150, 220),
      line('149,995.00', 280, 220),
      line('卖 10-22 14:05', 10, 240, 200),
      line('100', 200, 240),
      line('5.00', 280, 240),
    ]

    // 价格(150) 挨着股数(200)，比股数到金额(280) 更近：最大的两处空白是 10→150 与 200→280，
    // 股数因此留在价格列，金额列只剩带两位小数的金额与费用
    const resolved = resolveColumns(body, null, 400)

    expect(resolved).toMatchObject({ source: 'body', columnsTrusted: true })
    expect(assignColumn(line('1000', 200, 180), resolved.bounds)).toBe('price')
    expect(assignColumn(line('-8,505.09', 280, 160), resolved.bounds)).toBe('amount')
  })

  it('分界让金额列吃进股数形状的整数时，自检直接否掉这条分界', () => {
    const body = [
      line('证券买入-工商银行', 10, 160, 200),
      line('8.500', 150, 160),
      line('-8,505.09', 280, 160),
      line('买 10-23 09:49', 10, 180, 200),
      line('1000', 200, 180),
      line('5.09', 280, 180),
      line('证券卖出-贵州茅台', 10, 220, 200),
      line('1,500.000', 150, 220),
      line('149,995.00', 280, 220),
      line('卖 10-22 14:05', 10, 240, 200),
      line('100', 200, 240),
      line('5.00', 280, 240),
    ]
    // 分界落在 175：股数(200) 与金额(280) 一起进金额列，两条股数形状的整数暴露了它
    expect(boundsFitLines({ opPrice: 80, priceAmount: 175 }, body)).toBe(false)
  })

  it('真机坐标（操作名顶格、日期缩进 56px）：推断取最大两处空白，价格列不被推空', () => {
    const resolved = resolveColumns(wanlianDeviceFixture(), findHeaderAnchors(wanlianDeviceFixture()), 900)

    expect(resolved).toMatchObject({ source: 'body', columnsTrusted: true })
    expect(assignColumn(line('9.020', 480, 1462), resolved.bounds)).toBe('price')
    expect(assignColumn(line('2500', 491, 1521), resolved.bounds)).toBe('price')
    expect(assignColumn(line('22,550.002', 670, 1464), resolved.bounds)).toBe('amount')
    expect(assignColumn(line('1.75', 790, 1663), resolved.bounds)).toBe('amount')
  })
})
