import { describe, expect, it } from 'vitest'

import { toOcrLines } from './mlkit-mapping'

describe('ML Kit 结果映射', () => {
  it('把块里的行摊平，坐标原样带出，置信度统一记 1', () => {
    const lines = toOcrLines({
      blocks: [
        {
          lines: [
            { text: '2026-01-02 09:31 证券买入 贵州茅台', frame: { top: 10, left: 0, width: 300, height: 12 } },
            { text: '价格 10.00', frame: { top: 12, left: 310, width: 80, height: 12 } },
          ],
        },
        {
          lines: [
            { text: '数量 100 金额 1005.00', frame: { top: 24, left: 0, width: 300, height: 12 } },
          ],
        },
      ],
    })

    expect(lines).toEqual([
      { text: '2026-01-02 09:31 证券买入 贵州茅台', x: 0, y: 10, width: 300, height: 12, confidence: 1 },
      { text: '价格 10.00', x: 310, y: 12, width: 80, height: 12, confidence: 1 },
      { text: '数量 100 金额 1005.00', x: 0, y: 24, width: 300, height: 12, confidence: 1 },
    ])
  })

  it('没有坐标的行丢掉：解析层靠坐标分列，留着也没法用', () => {
    const lines = toOcrLines({
      blocks: [{ lines: [{ text: '无坐标' }, { text: '有坐标', frame: { top: 1, left: 1, width: 2, height: 2 } }] }],
    })

    expect(lines.map((line) => line.text)).toEqual(['有坐标'])
  })

  it('空白行与空结果不产出识别行', () => {
    expect(toOcrLines({})).toEqual([])
    expect(toOcrLines({ blocks: [{ lines: [{ text: '   ', frame: { top: 0, left: 0, width: 1, height: 1 } }] }] }))
      .toEqual([])
    expect(toOcrLines({ blocks: [{}] })).toEqual([])
  })

  it('只裁掉首尾空白，不动行内空格（列间距是解析线索）', () => {
    const [line] = toOcrLines({
      blocks: [{ lines: [{ text: '  100 5.00  ', frame: { top: 0, left: 0, width: 10, height: 10 } }] }],
    })
    expect(line.text).toBe('100 5.00')
  })
})
