import { describe, expect, it } from 'vitest'

import { buyFixture, dividendFixture, missingOperationHeaderFixture, transferFixture, truncatedFixture } from './fixtures/ths'
import type { PreparedImage, SourceImage } from './image-prep'
import { recognizeBatch, skippedSummary, totalRows, imageNote, imageIssues } from './pipeline'
import type { OcrEngine } from './types'
import type { OcrLine } from './types'

const TODAY = '2026-11-01'

function source(uri: string, width = 1260, height = 2800): SourceImage {
  return { uri, width, height }
}

/** 假预处理器：只记调用顺序，压缩不起作用；压完的尺寸在用例里固定 */
function fakePrepare(log: string[], prepared: Partial<PreparedImage> = {}) {
  return async (image: SourceImage): Promise<PreparedImage> => {
    log.push(`prepare:${image.uri}`)
    return {
      uri: `${image.uri}?compressed`,
      width: 900,
      height: 2000,
      imageHash: `hash-of-${image.uri}`,
      dispose: () => log.push(`dispose:${image.uri}`),
      ...prepared,
    }
  }
}

/** 假引擎：按 uri 返回预设的行；抛错的 uri 记在 errors 里 */
function fakeEngine(lines: Record<string, OcrLine[]>, log: string[], errors: string[] = []): OcrEngine {
  return {
    async recognize(uri) {
      log.push(`recognize:${uri}`)
      if (errors.includes(uri)) throw new Error('引擎异常')
      const value = lines[uri]
      if (!value) throw new Error(`用例没给 ${uri} 准备识别行`)
      return value
    },
  }
}

describe('识别流水线：串行与进度', () => {
  it('逐张串行处理，进度从 1 报到最后一张', async () => {
    const log: string[] = []
    const progress: string[] = []
    const engine = fakeEngine(
      {
        'a?compressed': buyFixture(),
        // b 这张没读到交易行：只是空数组
        'b?compressed': [],
      },
      log,
    )

    const result = await recognizeBatch([source('a'), source('b')], {
      prepare: fakePrepare(log),
      engine,
      today: TODAY,
      onProgress: (current, total) => progress.push(`${current}/${total}`),
    })

    expect(log).toEqual([
      'prepare:a',
      'recognize:a?compressed',
      'dispose:a',
      'prepare:b',
      'recognize:b?compressed',
      'dispose:b',
    ])
    expect(progress).toEqual(['1/2', '2/2'])
    expect(result.cancelled).toBe(false)
    expect(result.images).toHaveLength(2)
    expect(result.images[0].index).toBe(0)
    expect(result.images[1].index).toBe(1)
  })

  it('每张图带出自己的内容哈希、模板与账户提示，行号与识别行都往下传', async () => {
    const log: string[] = []
    const result = await recognizeBatch([source('a')], {
      prepare: fakePrepare(log),
      engine: fakeEngine({ 'a?compressed': buyFixture() }, log),
      today: TODAY,
    })

    const image = result.images[0]
    expect(image.imageHash).toBe('hash-of-a')
    expect(image.templateId).toBe('ths_zheshang_v1')
    expect(image.accountHint).toContain('浙商证券')
    expect(image.width).toBe(900)
    expect(image.uri).toBe('a')
    expect(image.rows).toHaveLength(1)
    expect(image.rows[0].name).toBe('工商银行')
    expect(image.rows[0].type).toBe('买入')
    expect(image.columnsTrusted).toBe(true)
    expect(image.error).toBeUndefined()
  })

  it('结果里的尺寸取压缩后的值，供确认页与原图对照', async () => {
    const log: string[] = []
    const engine: OcrEngine = {
      async recognize() {
        return buyFixture()
      },
    }

    const result = await recognizeBatch([source('a', 1260, 2800)], {
      prepare: fakePrepare(log, { width: 640, height: 1422 }),
      engine,
      today: TODAY,
    })

    expect(result.images[0].width).toBe(640)
    expect(result.images[0].height).toBe(1422)
    expect(result.images[0].rows).toHaveLength(1)
  })
})

describe('识别流水线：单张失败与取消', () => {
  it('引擎抛错只让那一张记成 0 笔并带上原因，其余照常出结果', async () => {
    const log: string[] = []
    const result = await recognizeBatch([source('a'), source('bad'), source('c')], {
      prepare: fakePrepare(log),
      engine: fakeEngine({ 'a?compressed': buyFixture(), 'c?compressed': buyFixture() }, log, [
        'bad?compressed',
        // 退回原图重试也失败，才算这张没救
        'bad',
      ]),
      today: TODAY,
    })

    expect(result.images).toHaveLength(3)
    expect(result.images[1].rows).toEqual([])
    expect(result.images[1].imageHash).toBe('')
    expect(result.images[1].error).toBe('引擎异常')
    // 失败那张也要清理临时文件，否则压缩产物会一直留在缓存里
    expect(log).toContain('dispose:bad')
    expect(result.images[2].rows).toHaveLength(1)
  })

  it('压缩后的图识别失败时，用原图重试一次', async () => {
    const log: string[] = []
    const result = await recognizeBatch([source('a')], {
      prepare: fakePrepare(log),
      // 压缩产物打不开（原生解码异常），原图还能识别
      engine: fakeEngine({ a: buyFixture() }, log, ['a?compressed']),
      today: TODAY,
    })

    expect(result.images[0].error).toBeUndefined()
    expect(result.images[0].rows).toHaveLength(1)
    expect(log).toEqual(['prepare:a', 'recognize:a?compressed', 'recognize:a', 'dispose:a'])
  })

  it('原图也识别不了时才记错误，临时文件照样清理', async () => {
    const log: string[] = []
    const result = await recognizeBatch([source('a')], {
      prepare: fakePrepare(log),
      engine: fakeEngine({}, log, ['a?compressed', 'a']),
      today: TODAY,
    })

    expect(result.images[0].rows).toEqual([])
    expect(result.images[0].error).toBe('引擎异常')
    expect(log).toEqual(['prepare:a', 'recognize:a?compressed', 'recognize:a', 'dispose:a'])
  })

  it('原生异常换成一句能行动的话，不把 hostfunction 原文端给用户', async () => {
    const log: string[] = []
    const engine: OcrEngine = {
      async recognize() {
        throw new Error(
          "Exception in hostfunction: Attempt to invoke virtual method 'java.lang.Class java.lang.Object.getClass()' on a null object reference",
        )
      },
    }

    const result = await recognizeBatch([source('a')], {
      prepare: fakePrepare(log),
      engine,
      today: TODAY,
    })

    expect(result.images[0].error).toBe('读取这张图时原生模块报错，换一张图或重开应用再试')
  })

  it('预处理就失败时退回原图继续识别，不把这张图判死', async () => {
    const log: string[] = []
    const prepare = async (image: SourceImage): Promise<PreparedImage> => {
      if (image.uri === 'bad') throw new Error('压缩失败')
      return fakePrepare(log)(image)
    }

    const result = await recognizeBatch([source('bad'), source('a')], {
      prepare,
      // 压缩失败的这张没有哈希，直接从相册原图上识别
      engine: fakeEngine({ bad: buyFixture(), 'a?compressed': buyFixture() }, log),
      today: TODAY,
    })

    expect(result.images[0].error).toBeUndefined()
    expect(result.images[0].rows).toHaveLength(1)
    expect(result.images[0].imageHash).toBe('')
    // 尺寸退回相册给的值，解析层的列分带要按它算
    expect(result.images[0].width).toBe(1260)
    expect(log).toEqual(['recognize:bad', 'prepare:a', 'recognize:a?compressed', 'dispose:a'])
  })

  it('已取消时连第一张都不开始', async () => {
    const log: string[] = []
    const result = await recognizeBatch([source('a')], {
      prepare: fakePrepare(log),
      engine: fakeEngine({ 'a?compressed': buyFixture() }, log),
      today: TODAY,
      shouldCancel: () => true,
    })

    expect(result.cancelled).toBe(true)
    expect(result.images).toEqual([])
    expect(log).toEqual([])
  })

  it('中途取消：当前这张跑完就停，不再开始下一张', async () => {
    const log: string[] = []
    let cancelled = false
    const result = await recognizeBatch([source('a'), source('b'), source('c')], {
      prepare: fakePrepare(log),
      engine: fakeEngine(
        { 'a?compressed': buyFixture(), 'b?compressed': buyFixture(), 'c?compressed': buyFixture() },
        log,
      ),
      today: TODAY,
      onProgress: (current) => {
        // 第一张开始识别后用户点了返回
        if (current === 1) cancelled = true
      },
      shouldCancel: () => cancelled,
    })

    expect(result.cancelled).toBe(true)
    expect(result.images.map((image) => image.uri)).toEqual(['a'])
    expect(log).toEqual(['prepare:a', 'recognize:a?compressed', 'dispose:a'])
  })

  it('列位不可信的判断跟着图一起带到结果里，页面才能整图默认不勾', async () => {
    const log: string[] = []
    const result = await recognizeBatch([source('a', 400, 900)], {
      prepare: fakePrepare(log, { width: 400, height: 900 }),
      engine: fakeEngine({ 'a?compressed': missingOperationHeaderFixture() }, log),
      today: TODAY,
    })

    expect(result.images[0].rows).toHaveLength(2)
    expect(result.images[0].columnsTrusted).toBe(false)
    expect(result.images[0].warnings).toContain('列位不可信，请核对字段')
  })

  it('整批都是 0 笔：结果照常返回，由页面决定显示空状态', async () => {
    const log: string[] = []
    const result = await recognizeBatch([source('a'), source('b')], {
      prepare: fakePrepare(log),
      engine: fakeEngine({ 'a?compressed': [], 'b?compressed': [] }, log),
      today: TODAY,
    })

    expect(result.images).toHaveLength(2)
    expect(totalRows(result.images)).toBe(0)
  })
})

describe('识别流水线：跳过行汇总', () => {
  it('按类型合并计数，一类一句', async () => {
    const log: string[] = []
    const result = await recognizeBatch([source('a')], {
      prepare: fakePrepare(log),
      engine: fakeEngine({ 'a?compressed': transferFixture() }, log),
      today: TODAY,
    })

    expect(result.images[0].rows).toEqual([])
    expect(skippedSummary(result.images[0].skipped)).toBe('已跳过非交易行：银证转账 2 笔')
  })

  it('没有跳过行时不说话', () => {
    expect(skippedSummary([])).toBe('')
  })

  it('字段被截断的行记为「无法识别」，不当成已跳过', async () => {
    const log: string[] = []
    const result = await recognizeBatch([source('a')], {
      prepare: fakePrepare(log),
      engine: fakeEngine({ 'a?compressed': truncatedFixture() }, log),
      today: TODAY,
    })

    // 金额缺失但价格股数都在：仍出一笔带警告的行，不是跳过
    expect(result.images[0].rows).toHaveLength(1)
    expect(result.images[0].rows[0].warnings.join()).toContain('金额缺失')
    expect(result.images[0].skipped).toEqual([])
  })

  it('股息行与买入行混在一张图里各归各位', async () => {
    const log: string[] = []
    // 股息行块下移，避免与买入行落在同一行带里
    const shifted = dividendFixture()
      .slice(5)
      .map((line) => ({ ...line, y: line.y + 80 }))
    const result = await recognizeBatch([source('a')], {
      prepare: fakePrepare(log),
      engine: fakeEngine({ 'a?compressed': [...buyFixture(), ...shifted] }, log),
      today: TODAY,
    })

    expect(result.images[0].rows.map((row) => row.type)).toEqual(['买入', '股息'])
  })

  it('「无法识别」带上原因，不再只报一个笔数', () => {
    const summary = skippedSummary([
      { rowIndex: 1, kind: '无法识别', raw: '', reason: '价格或数量缺失' },
      { rowIndex: 2, kind: '无法识别', raw: '', reason: '价格或数量缺失' },
      { rowIndex: 3, kind: '无法识别', raw: '', reason: '缺少可识别的日期' },
    ])
    expect(summary).toBe('3 笔没能识别：价格或数量缺失 2 笔、缺少可识别的日期 1 笔')
  })

  it('非交易行与没法识别的行分两句说；逆回购算非交易行', () => {
    const summary = skippedSummary([
      { rowIndex: 1, kind: '银证转账', raw: '', reason: '银证转账不计入交易' },
      { rowIndex: 2, kind: '无法识别', raw: '', reason: '价格或数量缺失' },
      { rowIndex: 3, kind: '逆回购', raw: '', reason: '逆回购不计入交易' },
    ])
    expect(summary).toBe(
      '已跳过非交易行：银证转账 1 笔、逆回购 1 笔；1 笔没能识别：价格或数量缺失',
    )
  })

  it('未归属行单列一句，不混进「没能识别」', () => {
    const summary = skippedSummary([
      { rowIndex: 1, kind: '未归属行', raw: '', reason: '含日期或金额，但没被任何一笔用掉' },
      { rowIndex: 2, kind: '无法识别', raw: '', reason: '缺少可识别的日期' },
    ])
    expect(summary).toBe(
      '未归属行 1 行：含日期或金额，但没被任何一笔用掉；1 笔没能识别：缺少可识别的日期',
    )
  })

  it('图注只留图级提醒：跳过明细已进组头账目，不在组头重复一遍', () => {
    const base = {
      index: 0,
      uri: 'a',
      width: 1,
      height: 1,
      imageHash: '',
      templateId: '',
      accountHint: '',
      columnsTrusted: true,
      rows: [],
      skipped: [{ rowIndex: 1, kind: '未归属行' as const, raw: '', reason: '含日期或金额，但没被任何一笔用掉' }],
      warnings: ['列位不可信，请核对字段'],
    }
    expect(imageIssues(base)).toBe('列位不可信，请核对字段')
    expect(imageIssues({ ...base, error: '引擎异常' })).toBe('识别失败：引擎异常')
  })

  it('一张图的图注说清是哪一种空；有笔又没事可说时留白', () => {
    const base = {
      index: 0,
      uri: 'a',
      width: 1,
      height: 1,
      imageHash: '',
      templateId: '',
      accountHint: '',
      columnsTrusted: true,
      rows: [],
      skipped: [],
      warnings: [],
    }
    expect(imageNote(base)).toBe('没读到对账单的流水行，可能不是对账单截图')
    expect(imageNote({ ...base, error: '引擎异常' })).toBe('识别失败：引擎异常')
    expect(imageNote({ ...base, columnsTrusted: false, warnings: ['列位不可信，请核对字段'] })).toBe(
      '列位不可信，请核对字段',
    )
    expect(
      imageNote({
        ...base,
        skipped: [{ rowIndex: 1, kind: '无法识别', raw: '', reason: '价格或数量缺失' }],
      }),
    ).toBe('1 笔没能识别：价格或数量缺失')
  })
})
