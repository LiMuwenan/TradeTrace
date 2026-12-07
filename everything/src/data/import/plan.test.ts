import { describe, expect, it } from 'vitest'

import { addAccount, addStock, addTransaction, ingestBatch } from '../state'
import { createEmptyState } from '../types'
import type { TradeState } from '../types'
import { amountMismatchFixture } from './fixtures/ths'
import { wanlianBlankFeeFixture, wanlianFixture } from './fixtures/wanlian'
import { parseThsStatement } from './parse-ths'
import {
  applyPlanEdit,
  buildImportPlan,
  createPlanDraft,
  planGroupLedger,
  selectedBatchTrades,
  switchDraftAccount,
} from './plan'
import type { ImportImage } from './plan'
import type { ParsedRow } from './types'

const T0 = '2026-01-01T00:00:00.000Z'

function parsed(overrides: Partial<ParsedRow> = {}): ParsedRow {
  return {
    rowIndex: 1,
    templateId: 'ths_statement_v1',
    rawBlock: [],
    type: '买入',
    name: '贵州茅台',
    date: '2026-01-02',
    time: '09:31',
    price: 10,
    shares: 100,
    commission: 5,
    amount: 1005,
    confidence: 0.9,
    warnings: [],
    ...overrides,
  }
}

function image(rows: ParsedRow[], hash = 'hash-1'): ImportImage {
  return { imageHash: hash, rows }
}

function account(name = '华泰'): { state: TradeState; accountId: string } {
  const state = addAccount(createEmptyState('device-1', T0), name, T0)
  return { state, accountId: state.accounts[0].id }
}

describe('导入计划：分组', () => {
  it('行上保留模板标识与行号，供入库时写进溯源', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [
      image([parsed({ rowIndex: 7, templateId: 'ths_statement_v1' })]),
    ])

    const row = buildImportPlan(state, draft).groups[0].rows[0]

    expect(row.templateId).toBe('ths_statement_v1')
    expect(row.rowIndex).toBe(7)
    expect(row.imageIndex).toBe(0)
  })

  it('按图分组，组内按时间正序，组头带序号与识别笔数', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [
      image([parsed({ rowIndex: 2, time: '14:05', date: '2026-01-03' }), parsed({ rowIndex: 1 })]),
      image([parsed({ date: '2026-01-04' })], 'hash-2'),
    ])

    const plan = buildImportPlan(state, draft)

    expect(plan.groups).toHaveLength(2)
    expect(plan.groups[0].imageIndex).toBe(0)
    expect(plan.groups[0].recognizedCount).toBe(2)
    expect(plan.groups[0].rows.map((row) => row.date)).toEqual(['2026-01-02', '2026-01-03'])
    expect(plan.groups[1].recognizedCount).toBe(1)
    expect(plan.groups[1].imageHash).toBe('hash-2')
  })

  it('跨年：1 月与 12 月的两组图各自按日期排序，不串组', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [
      image([parsed({ date: '2026-12-30' }), parsed({ date: '2026-12-31' })]),
      image([parsed({ date: '2027-01-02' })], 'hash-2'),
    ])

    const plan = buildImportPlan(state, draft)

    expect(plan.groups[0].rows.map((row) => row.date)).toEqual(['2026-12-30', '2026-12-31'])
    expect(plan.groups[1].rows.map((row) => row.date)).toEqual(['2027-01-02'])
  })

  it('识别为 0 笔的图保留一个空组，供页面标「已跳过」', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [image([]), image([parsed()], 'hash-2')])

    const plan = buildImportPlan(state, draft)

    expect(plan.groups).toHaveLength(2)
    expect(plan.groups[0].recognizedCount).toBe(0)
    expect(plan.groups[0].rows).toEqual([])
    expect(plan.groups[1].rows).toHaveLength(1)
  })
})

describe('导入计划：股票匹配', () => {
  it('账户内精确同名直接匹配，带出已有代码', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed({ name: '贵州茅台', code: '' })])])

    const row = buildImportPlan(seeded, draft).groups[0].rows[0]

    expect(row.stock).toEqual({
      status: 'matched',
      stockId: seeded.stocks[0].id,
      name: '贵州茅台',
      code: '600519',
    })
  })

  it('按归一名称匹配：截图上的 XD 前缀不影响命中', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '工商银行', code: '601398' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed({ name: 'XD工商银行' })])])

    const row = buildImportPlan(seeded, draft).groups[0].rows[0]

    expect(row.stock.status).toBe('matched')
    expect(row.stock.status === 'matched' ? row.stock.stockId : '').toBe(seeded.stocks[0].id)
  })

  it('匹配不到标「需新建」，不编造代码', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [image([parsed({ name: 'XD贵州茅台', code: '' })])])

    const row = buildImportPlan(state, draft).groups[0].rows[0]

    expect(row.stock).toEqual({ status: 'needsCreate', name: '贵州茅台', code: '' })
  })

  it('别的账户里的同名股票不算命中', () => {
    const { state, accountId } = account()
    const withOther = addAccount(state, '另一个账户', T0)
    const otherAccountId = withOther.accounts[1].id
    const seeded = addStock(withOther, { accountId: otherAccountId, name: '贵州茅台', code: '' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed()])])

    const row = buildImportPlan(seeded, draft).groups[0].rows[0]

    expect(row.stock.status).toBe('needsCreate')
  })

  it('组统计：需新建股票数按名称去重', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [
      image([
        parsed({ name: '贵州茅台', date: '2026-01-02' }),
        parsed({ name: 'XD贵州茅台', date: '2026-01-03' }),
        parsed({ name: '宁德时代', code: '300750', date: '2026-01-04' }),
      ]),
    ])

    const plan = buildImportPlan(state, draft)

    expect(plan.groups[0].createStockCount).toBe(2)
  })
})

describe('导入计划：两层去重', () => {
  it('与库内已有流水撞键：标「疑似已导入」，默认不勾但可勾回', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      {
        stockId: seeded.stocks[0].id,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 5,
        type: '买入',
      },
      T0,
    )
    const draft = createPlanDraft(accountId, [image([parsed()])])

    const row = buildImportPlan(withTrade, draft).groups[0].rows[0]

    expect(row.duplicate).toBe('existing')
    expect(row.selectable).toBe(true)
    expect(row.defaultSelected).toBe(false)
    expect(row.selected).toBe(false)
  })

  it('同批两图撞键：后一张的那笔合并掉，前一张组头标注重复来源', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([parsed()], 'hash-1'),
      image([parsed({ rowIndex: 5 })], 'hash-2'),
    ])

    const plan = buildImportPlan(seeded, draft)

    expect(plan.groups[0].rows).toHaveLength(1)
    expect(plan.groups[1].rows).toHaveLength(0)
    expect(plan.groups[1].mergedCount).toBe(1)
    expect(plan.groups[1].recognizedCount).toBe(1)
    expect(plan.groups[1].notes).toEqual(['与第 1 张重复，已合并 1 笔'])
    expect(plan.selectedCount).toBe(1)
  })

  it('同批两张图都与库内重复：只留一行「疑似已导入」，后一张合并到它', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      {
        stockId: seeded.stocks[0].id,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 5,
        type: '买入',
      },
      T0,
    )
    const draft = createPlanDraft(accountId, [image([parsed()], 'hash-1'), image([parsed()], 'hash-2')])

    const plan = buildImportPlan(withTrade, draft)

    expect(plan.groups[0].rows).toHaveLength(1)
    expect(plan.groups[0].rows[0].duplicate).toBe('existing')
    expect(plan.groups[1].rows).toHaveLength(0)
    expect(plan.groups[1].notes).toEqual(['与第 1 张重复，已合并 1 笔'])
    expect(plan.selectedCount).toBe(0)
  })

  it('手续费不影响身份：同批两行只有手续费不同也算截图重叠，合并到同一行', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([parsed({ commission: 0 })], 'hash-1'),
      image([parsed({ commission: 5.12, rowIndex: 5 })], 'hash-2'),
    ])

    const plan = buildImportPlan(seeded, draft)

    expect(plan.groups[0].rows).toHaveLength(1)
    expect(plan.groups[1].mergedCount).toBe(1)
    expect(plan.groups[1].notes).toEqual(['与第 1 张重复，已合并 1 笔'])
  })

  it('库内那笔手续费与截图不同，仍标「疑似已导入」', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      {
        stockId: seeded.stocks[0].id,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 5,
        type: '买入',
      },
      T0,
    )
    const draft = createPlanDraft(accountId, [image([parsed({ commission: 0 })])])

    const row = buildImportPlan(withTrade, draft).groups[0].rows[0]

    expect(row.duplicate).toBe('existing')
    expect(row.selectable).toBe(true)
    expect(row.selected).toBe(false)
  })

  it('判重只在本账户：另一个账户里的同笔不算重复', () => {
    const { state, accountId } = account()
    const withOther = addAccount(state, '另一个账户', T0)
    const otherAccountId = withOther.accounts[1].id
    const seeded = addStock(withOther, { accountId: otherAccountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      {
        stockId: seeded.stocks[0].id,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 5,
        type: '买入',
      },
      T0,
    )
    const draft = createPlanDraft(accountId, [image([parsed()])])

    const row = buildImportPlan(withTrade, draft).groups[0].rows[0]

    expect(row.duplicate).toBe('none')
  })

  it('已写墓碑的流水不参与判重', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      {
        stockId: seeded.stocks[0].id,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 5,
        type: '买入',
      },
      T0,
    )
    const deleted = {
      ...withTrade,
      transactions: withTrade.transactions.map((trade) => ({ ...trade, deletedAt: T0 })),
    }
    const draft = createPlanDraft(accountId, [image([parsed()])])

    expect(buildImportPlan(deleted, draft).groups[0].rows[0].duplicate).toBe('none')
  })

  it('两只都没有代码的不同股票，同一天同价同量不算重复', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [
      image([
        parsed({ name: '工商银行', code: '' }),
        parsed({ name: '建设银行', code: '' }),
      ]),
    ])

    const plan = buildImportPlan(state, draft)

    expect(plan.groups[0].rows).toHaveLength(2)
    expect(plan.groups[0].mergedCount).toBe(0)
  })
})

describe('导入计划：默认勾选', () => {
  it('无警告 + 字段齐全 + 股票已匹配 → 默认勾上', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed()])])

    const row = buildImportPlan(seeded, draft).groups[0].rows[0]

    expect(row.defaultSelected).toBe(true)
    expect(row.selected).toBe(true)
  })

  it('有解析警告 → 默认不勾，但仍可勾', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([parsed({ warnings: ['费用列读到负数，请确认'] })]),
    ])

    const row = buildImportPlan(seeded, draft).groups[0].rows[0]

    expect(row.defaultSelected).toBe(false)
    expect(row.selectable).toBe(true)
    expect(row.warnings).toContain('费用列读到负数，请确认')
  })

  it('手续费缺失：`--` 说「券商尚未更新」、空白说「没读到」，默认不勾但仍可勾', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([
        parsed({ date: '2026-01-02', commission: 0, amount: undefined, feeMissing: 'pending' }),
        parsed({ date: '2026-01-03', commission: 0, amount: undefined, feeMissing: 'unread' }),
      ]),
    ])

    const [pending, unread] = buildImportPlan(seeded, draft).groups[0].rows

    expect(pending.commission).toBe(0)
    expect(pending.warnings).toEqual(['券商尚未更新手续费，暂按 0 记账，请确认或填写'])
    expect(pending.selectable).toBe(true)
    expect(pending.defaultSelected).toBe(false)

    expect(unread.warnings).toEqual(['手续费没读到，暂按 0 记账，请确认或填写'])
    expect(unread.selectable).toBe(true)
    expect(unread.defaultSelected).toBe(false)
  })

  it('逐笔改填好手续费后，警告消失、默认勾上', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([parsed({ commission: 0, amount: undefined, feeMissing: 'pending' })]),
    ])
    const before = buildImportPlan(seeded, draft).groups[0].rows[0]
    expect(before.warnings).toHaveLength(1)
    expect(before.defaultSelected).toBe(false)

    const { plan } = applyPlanEdit(seeded, draft, draft.rows[0].id, { kind: 'commission', value: 5 })

    const after = plan.groups[0].rows[0]
    expect(after.commission).toBe(5)
    expect(after.warnings).toEqual([])
    expect(after.defaultSelected).toBe(true)
  })

  it('填手续费不改「截图表里没费用」这个事实：填 0 不算填过，警告仍在', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([parsed({ commission: 0, amount: undefined, feeMissing: 'pending' })]),
    ])

    const { plan } = applyPlanEdit(seeded, draft, draft.rows[0].id, { kind: 'commission', value: 0 })

    const row = plan.groups[0].rows[0]
    expect(row.warnings).toEqual(['券商尚未更新手续费，暂按 0 记账，请确认或填写'])
    expect(row.selectable).toBe(true)
    expect(row.defaultSelected).toBe(false)
  })

  it('补上的手续费不会被自己判成金额对不上：截图金额本来就没扣费', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    // 336 元的成交、5 元手续费占 1.5%：按含费比对必然超 0.5%
    const draft = createPlanDraft(accountId, [
      image([parsed({ price: 3.36, shares: 100, commission: 0, amount: 336, feeMissing: 'pending' })]),
    ])

    const { plan } = applyPlanEdit(seeded, draft, draft.rows[0].id, { kind: 'commission', value: 5 })

    const row = plan.groups[0].rows[0]
    expect(row.blockers).toEqual([])
    expect(row.warnings).toEqual([])
    expect(row.defaultSelected).toBe(true)
  })

  it('审计当日三张截图：手续费 `--` 的成交按 0 记账、警告、默认不勾', () => {
    const { state, accountId } = account()
    const withStocks = addStock(
      addStock(state, { accountId, name: '比亚迪', code: '002594' }, T0),
      { accountId, name: '工商银行', code: '601398' },
      T0,
    )
    const parsedResult = parseThsStatement(wanlianFixture(), { imageWidth: 1260, today: '2026-12-04' })
    const draft = createPlanDraft(accountId, [{ imageHash: 'hash-11', rows: parsedResult.candidates }])

    const sameDay = buildImportPlan(withStocks, draft, '2026-12-04').groups[0].rows.filter(
      (row) => row.date === '2026-12-04',
    )

    // 三笔当日成交的手续费都不猜：一律 0，且不是「读到了 0」，是「还没到」
    expect(sameDay.map((row) => [row.stockName, row.commission, row.defaultSelected])).toEqual([
      ['工商银行', 0, false],
      ['工商银行', 0, false],
      ['比亚迪', 0, false],
    ])
    expect(sameDay.every((row) => row.warnings.join().includes('券商尚未更新手续费'))).toBe(true)
    expect(sameDay.every((row) => row.selectable)).toBe(true)
  })

  it('同一批截图里费用格整列空白：说法换成「手续费没读到」', () => {
    const { state, accountId } = account()
    const withStocks = addStock(
      addStock(state, { accountId, name: '比亚迪', code: '002594' }, T0),
      { accountId, name: '工商银行', code: '601398' },
      T0,
    )
    const parsedResult = parseThsStatement(wanlianBlankFeeFixture(), { imageWidth: 1260, today: '2026-12-04' })
    const draft = createPlanDraft(accountId, [{ imageHash: 'hash-12', rows: parsedResult.candidates }])

    const sameDay = buildImportPlan(withStocks, draft, '2026-12-04').groups[0].rows.filter(
      (row) => row.date === '2026-12-04',
    )

    expect(sameDay).toHaveLength(3)
    expect(sameDay.every((row) => row.commission === 0)).toBe(true)
    expect(sameDay.every((row) => row.warnings.join().includes('手续费没读到'))).toBe(true)
  })

  it('成交金额与价格×股数±费用相差超过 0.5% → 阻断，勾不上并写明原因', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed({ amount: 1200 })])])

    const row = buildImportPlan(seeded, draft).groups[0].rows[0]

    expect(row.warnings).toEqual([])
    expect(row.blockers.join()).toContain('相差超过 0.5%')
    expect(row.blockers.join()).toContain('1005.00')
    expect(row.blockers.join()).toContain('1200.00')
    expect(row.selectable).toBe(false)
    expect(row.defaultSelected).toBe(false)
  })

  it('金额差异在 0.5% 以内不算对不上', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    // 按字段算 1005，截图 1009：差 0.4%
    const draft = createPlanDraft(accountId, [image([parsed({ amount: 1009 })])])

    const row = buildImportPlan(seeded, draft).groups[0].rows[0]

    expect(row.blockers).toEqual([])
    expect(row.selectable).toBe(true)
    expect(row.defaultSelected).toBe(true)
  })

  it('截图金额与字段对不上：从解析结果建出的计划行勾不上', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '工商银行', code: '601398' }, T0)
    const parsedResult = parseThsStatement(amountMismatchFixture(), {
      imageWidth: 400,
      today: '2026-10-25',
    })
    const draft = createPlanDraft(accountId, [
      { imageHash: 'hash-1', rows: parsedResult.candidates },
    ])

    const row = buildImportPlan(seeded, draft, '2026-10-25').groups[0].rows[0]

    // 金额保留截图值 8,600，手续费保留截图上的 5.09，但净额对不上 → 阻断
    expect(row.amount).toBe(8600)
    expect(row.commission).toBe(5.09)
    expect(row.blockers.join()).toContain('相差超过 0.5%')
    expect(row.selectable).toBe(false)
  })

  it('卖出按「价格×股数 − 费用」校验', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([parsed({ type: '卖出', shares: -100, commission: 5, amount: 995 })]),
    ])

    const row = buildImportPlan(seeded, draft).groups[0].rows[0]

    expect(row.warnings).toEqual([])
    expect(row.blockers).toEqual([])
    expect(row.defaultSelected).toBe(true)
  })

  it('提示不影响默认勾选，警告默认不勾，阻断勾不上', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([
        parsed({ date: '2026-01-02', hints: ['列位按流水行推断，已核对'] }),
        parsed({ date: '2026-01-03', warnings: ['费用列读到负数，请确认'] }),
        parsed({ date: '2026-01-04', amount: 1200 }),
      ]),
    ])

    const rows = buildImportPlan(seeded, draft).groups[0].rows
    const [hinted, warned, blocked] = [rows[0], rows[1], rows[2]]

    expect(hinted.hints).toEqual(['列位按流水行推断，已核对'])
    expect(hinted.warnings).toEqual([])
    expect(hinted.defaultSelected).toBe(true)

    expect(warned.warnings).toEqual(['费用列读到负数，请确认'])
    expect(warned.selectable).toBe(true)
    expect(warned.defaultSelected).toBe(false)

    expect(blocked.blockers.join()).toContain('相差超过 0.5%')
    expect(blocked.selectable).toBe(false)
  })

  it('字段非法（价格 0、股数 0、日期不合法）→ 不可勾选并写清原因', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([
        parsed({ price: 0, date: '2026-01-02' }),
        parsed({ shares: 0, date: '2026-01-03' }),
        parsed({ date: '2026-02-31' }),
      ]),
    ])

    const rows = buildImportPlan(seeded, draft).groups[0].rows

    expect(rows.every((row) => row.selectable === false)).toBe(true)
    expect(rows[0].blockers.join()).toContain('价格')
    expect(rows[1].blockers.join()).toContain('股数')
    expect(rows[2].blockers.join()).toContain('日期')
  })

  it('股票未匹配 → 不可勾选，等用户指定股票', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [image([parsed()])])

    const row = buildImportPlan(state, draft).groups[0].rows[0]

    expect(row.stock.status).toBe('needsCreate')
    expect(row.selectable).toBe(false)
    expect(row.defaultSelected).toBe(false)
  })

  it('整图的列位不可信 → 所有行默认不勾，但仍可手动勾回', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      { imageHash: 'hash-1', rows: [parsed()], columnsTrusted: false },
    ])

    const plan = buildImportPlan(seeded, draft)
    const row = plan.groups[0].rows[0]

    expect(row.selectable).toBe(true)
    expect(row.defaultSelected).toBe(false)
    expect(row.selected).toBe(false)
    // 人核对过之后能勾：只是不默认勾，不是阻断
    const picked = applyPlanEdit(seeded, draft, row.id, { kind: 'select', selected: true })
    expect(picked.plan.groups[0].rows[0].selected).toBe(true)
  })

  it('没标记列位不可信的图仍按默认勾选规则走', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed()])])

    const plan = buildImportPlan(seeded, draft)

    expect(plan.groups[0].rows[0].defaultSelected).toBe(true)
  })

  it('整批统计：勾选数与跳过数相加等于待核对笔数', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([parsed({ date: '2026-01-02' }), parsed({ date: '2026-01-03', amount: 1200 })]),
    ])

    const plan = buildImportPlan(seeded, draft)

    expect(plan.groups[0].reviewCount).toBe(2)
    expect(plan.groups[0].selectedCount).toBe(1)
    expect(plan.selectedCount).toBe(1)
    expect(plan.skippedCount).toBe(1)
    expect(plan.createStockCount).toBe(0)
  })

  it('组内勾选数随勾选变化（组头统计不靠页面自己数）', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([parsed({ date: '2026-01-02' }), parsed({ date: '2026-01-03' })]),
    ])
    expect(buildImportPlan(seeded, draft).groups[0].selectedCount).toBe(2)

    const unchecked = applyPlanEdit(seeded, draft, draft.rows[0].id, {
      kind: 'select',
      selected: false,
    })

    expect(unchecked.plan.groups[0].selectedCount).toBe(1)
    expect(unchecked.plan.selectedCount).toBe(1)
  })
})

describe('导入计划：组头账目', () => {
  it('识别 N 行 = 采用 M 行 + 丢弃 K 行，只有一种原因时只写原因', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [
      {
        imageHash: 'hash-1',
        rows: [parsed(), parsed({ rowIndex: 2 })],
        skipped: [
          { rowIndex: 8, kind: '无法识别', raw: '股息红利税补缴 06-30', reason: '缺少可识别的日期' },
          { rowIndex: 9, kind: '无法识别', raw: '股息红利税补缴 06-30', reason: '缺少可识别的日期' },
        ],
      },
    ])

    const group = buildImportPlan(state, draft).groups[0]

    expect(group.droppedCount).toBe(2)
    expect(group.drops).toEqual([{ label: '缺少可识别的日期', count: 2 }])
    expect(planGroupLedger(group)).toBe('识别 4 行 · 采用 2 行 · 丢弃 2 行（缺少可识别的日期）')
  })

  it('多种原因各带行数；银证转账与申购配号单列，不混进「没能识别」', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [
      {
        imageHash: 'hash-1',
        rows: [],
        skipped: [
          { rowIndex: 1, kind: '无法识别', raw: '某行', reason: '价格或数量缺失' },
          { rowIndex: 2, kind: '未归属行', raw: '融资利息-工商银行', reason: '含日期或金额，但没被任何一笔用掉' },
          { rowIndex: 3, kind: '银证转账', raw: '银行转存', reason: '银证转账不计入交易' },
          { rowIndex: 4, kind: '申购配号', raw: '申购配号', reason: '新股申购不计入交易' },
          { rowIndex: 5, kind: '页脚', raw: '更多数据请调整时间范围', reason: '非交易行' },
        ],
      },
    ])

    const group = buildImportPlan(state, draft).groups[0]

    // 页脚不是流水行，不进分母：N = 0 + 4
    expect(group.droppedCount).toBe(4)
    expect(planGroupLedger(group)).toBe(
      '识别 4 行 · 采用 0 行 · 丢弃 4 行（价格或数量缺失 1 行、未归属行 1 行、银证转账 1 行、申购配号 1 行）',
    )
  })
  it('逆回购与银证转账同级：计入丢弃，不混进「没能识别」', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [
      {
        imageHash: 'hash-1',
        rows: [parsed()],
        skipped: [
          { rowIndex: 1, kind: '逆回购', raw: '卖出-GC001', reason: '逆回购不计入交易' },
          { rowIndex: 2, kind: '逆回购', raw: '卖出-GC001', reason: '逆回购不计入交易' },
          { rowIndex: 3, kind: '申购配号', raw: '申购配号', reason: '新股申购不计入交易' },
        ],
      },
    ])

    const group = buildImportPlan(state, draft).groups[0]

    expect(group.drops).toEqual([
      { label: '逆回购', count: 2 },
      { label: '申购配号', count: 1 },
    ])
    expect(planGroupLedger(group)).toBe('识别 4 行 · 采用 1 行 · 丢弃 3 行（逆回购 2 行、申购配号 1 行）')
  })
})

describe('导入计划：日期与股票名的校验', () => {
  it('日期晚于今天 → 不可勾选，并写清原因', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed({ date: '2026-01-11' })])])

    const row = buildImportPlan(seeded, draft, '2026-01-10').groups[0].rows[0]

    expect(row.selectable).toBe(false)
    expect(row.blockers.join()).toContain('晚于今天')
  })

  it('今天当天不算晚于今天', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed({ date: '2026-01-10' })])])

    const row = buildImportPlan(seeded, draft, '2026-01-10').groups[0].rows[0]

    expect(row.warnings).toEqual([])
    expect(row.selectable).toBe(true)
  })

  it('确认新建但股票名为空 → 仍不可勾选', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [image([parsed({ name: '   ' })])])
    const rowId = draft.rows[0].id

    const edited = applyPlanEdit(state, draft, rowId, { kind: 'newStock', name: '  ', code: '' })
    const row = edited.plan.groups[0].rows[0]

    expect(row.stock.status).toBe('needsCreate')
    expect(row.selectable).toBe(false)
    expect(row.blockers.join()).toContain('股票名称为空')
  })

  it('新建股票：名称与代码写进计划，代码可空', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [image([parsed({ name: '茅台', code: '' })])])
    const rowId = draft.rows[0].id

    const named = applyPlanEdit(state, draft, rowId, {
      kind: 'newStock',
      name: ' 贵州茅台 ',
      code: '600519',
    })
    const row = named.plan.groups[0].rows[0]

    expect(row.stock).toEqual({ status: 'needsCreate', name: '贵州茅台', code: '600519' })
    expect(row.selectable).toBe(true)
    // 可勾但不默认勾：新建股票有副作用，等用户自己点一下
    expect(row.defaultSelected).toBe(false)
    expect(row.selected).toBe(false)

    const noCode = applyPlanEdit(state, named.draft, rowId, {
      kind: 'newStock',
      name: '贵州茅台',
      code: '',
    })
    expect(noCode.plan.groups[0].rows[0].stock).toEqual({
      status: 'needsCreate',
      name: '贵州茅台',
      code: '',
    })
  })

  it('新建之后又指定了已有股票：新建意图被清掉', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const stockId = seeded.stocks[0].id
    const draft = createPlanDraft(accountId, [image([parsed({ name: '茅台' })])])
    const rowId = draft.rows[0].id

    const created = applyPlanEdit(seeded, draft, rowId, {
      kind: 'newStock',
      name: '茅台',
      code: '',
    })
    const picked = applyPlanEdit(seeded, created.draft, rowId, { kind: 'stock', stockId })

    expect(picked.draft.rows[0].confirmCreate).toBe(false)
    expect(picked.plan.groups[0].rows[0].stock).toEqual({
      status: 'matched',
      stockId,
      name: '贵州茅台',
      code: '600519',
    })
  })
})

describe('导入计划：编辑', () => {
  function rowOf(plan: ReturnType<typeof buildImportPlan>, rowId: string) {
    const row = plan.groups.flatMap((group) => group.rows).find((item) => item.id === rowId)
    if (!row) throw new Error('用例准备失败：计划里没有这一行')
    return row
  }

  it('切到股息：价格、股数、手续费清零，股息金额未填前不可勾', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed()])])
    const rowId = draft.rows[0].id

    const { plan } = applyPlanEdit(seeded, draft, rowId, { kind: 'type', value: '股息' })
    const row = rowOf(plan, rowId)

    expect(row.type).toBe('股息')
    expect(row.price).toBe(0)
    expect(row.shares).toBe(0)
    expect(row.commission).toBe(0)
    expect(row.selectable).toBe(false)
    expect(row.blockers.join()).toContain('股息金额')
  })

  it('股息填了金额就可勾；切回买入时股息金额清空、价格与股数归零待填', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed()])])
    const rowId = draft.rows[0].id

    const asDividend = applyPlanEdit(seeded, draft, rowId, { kind: 'type', value: '股息' })
    const withDividend = applyPlanEdit(seeded, asDividend.draft, rowId, {
      kind: 'dividend',
      value: 50,
    })
    expect(rowOf(withDividend.plan, rowId).selectable).toBe(true)

    const back = applyPlanEdit(seeded, withDividend.draft, rowId, { kind: 'type', value: '买入' })
    const row = rowOf(back.plan, rowId)

    expect(row.dividend).toBeUndefined()
    expect(row.price).toBe(0)
    expect(row.shares).toBe(0)
    expect(row.selectable).toBe(false)
  })

  it('股数符号跟方向走：卖出填 100 存成 -100', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed({ type: '卖出', shares: -100 })])])
    const rowId = draft.rows[0].id

    const flipped = applyPlanEdit(seeded, draft, rowId, { kind: 'type', value: '买入' })
    expect(rowOf(flipped.plan, rowId).shares).toBe(100)

    const edited = applyPlanEdit(seeded, flipped.draft, rowId, { kind: 'shares', value: 250 })
    expect(rowOf(edited.plan, rowId).shares).toBe(250)

    const sold = applyPlanEdit(seeded, edited.draft, rowId, { kind: 'type', value: '卖出' })
    expect(rowOf(sold.plan, rowId).shares).toBe(-250)
  })

  it('改价格后重跑交叉校验：对不上变阻断、勾不上，手续费不被重算', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed()])])
    const rowId = draft.rows[0].id

    const edited = applyPlanEdit(seeded, draft, rowId, { kind: 'price', value: 12 })
    const row = rowOf(edited.plan, rowId)

    expect(row.commission).toBe(5)
    expect(row.blockers.join()).toContain('相差超过 0.5%')
    expect(row.selectable).toBe(false)
  })

  it('改回一致的值后阻断消失、重新默认勾上', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed({ amount: 1200 })])])
    const rowId = draft.rows[0].id
    expect(rowOf(buildImportPlan(seeded, draft), rowId).selectable).toBe(false)

    const edited = applyPlanEdit(seeded, draft, rowId, { kind: 'price', value: 11.95 })
    const row = rowOf(edited.plan, rowId)

    expect(row.blockers).toEqual([])
    expect(row.defaultSelected).toBe(true)
  })

  it('手工指定股票后该行变为可勾，并沿用该股票的代码去重', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const stockId = seeded.stocks[0].id
    const draft = createPlanDraft(accountId, [image([parsed({ name: '茅台' })])])
    const rowId = draft.rows[0].id
    expect(rowOf(buildImportPlan(seeded, draft), rowId).selectable).toBe(false)

    const edited = applyPlanEdit(seeded, draft, rowId, { kind: 'stock', stockId })
    const row = rowOf(edited.plan, rowId)

    expect(row.stock).toEqual({ status: 'matched', stockId, name: '贵州茅台', code: '600519' })
    expect(row.selectable).toBe(true)
    expect(row.defaultSelected).toBe(true)
  })

  it('「疑似已导入」可以手工勾回，也可以取消勾选', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      {
        stockId: seeded.stocks[0].id,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 5,
        type: '买入',
      },
      T0,
    )
    const draft = createPlanDraft(accountId, [image([parsed()])])
    const rowId = draft.rows[0].id

    const checked = applyPlanEdit(withTrade, draft, rowId, { kind: 'select', selected: true })
    expect(rowOf(checked.plan, rowId).selected).toBe(true)
    expect(checked.plan.selectedCount).toBe(1)

    const unchecked = applyPlanEdit(withTrade, checked.draft, rowId, {
      kind: 'select',
      selected: false,
    })
    expect(rowOf(unchecked.plan, rowId).selected).toBe(false)
    expect(unchecked.plan.selectedCount).toBe(0)
  })

  it('改完价格后不再与库内撞键，重复标注随之消失', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      {
        stockId: seeded.stocks[0].id,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 5,
        type: '买入',
      },
      T0,
    )
    const draft = createPlanDraft(accountId, [image([parsed()])])
    const rowId = draft.rows[0].id

    const edited = applyPlanEdit(withTrade, draft, rowId, { kind: 'price', value: 10.5 })
    const row = rowOf(edited.plan, rowId)

    expect(row.duplicate).toBe('none')
  })

  it('非法行不能被勾上：即使传了勾选请求也保持未勾', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed({ price: 0 })])])
    const rowId = draft.rows[0].id

    const edited = applyPlanEdit(seeded, draft, rowId, { kind: 'select', selected: true })

    expect(rowOf(edited.plan, rowId).selected).toBe(false)
  })

  it('负价格、负手续费：原值保留并明确拦下，不被悄悄改成 0', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed()])])
    const rowId = draft.rows[0].id

    const negativePrice = applyPlanEdit(seeded, draft, rowId, { kind: 'price', value: -5 })
    const priceRow = rowOf(negativePrice.plan, rowId)
    expect(priceRow.price).toBe(-5)
    expect(priceRow.selectable).toBe(false)
    expect(priceRow.blockers.join()).toContain('价格')

    const negativeFee = applyPlanEdit(seeded, negativePrice.draft, rowId, {
      kind: 'commission',
      value: -3,
    })
    const feeRow = rowOf(negativeFee.plan, rowId)
    expect(feeRow.commission).toBe(-3)
    expect(feeRow.blockers.join()).toContain('手续费')
  })

  it('编辑不存在的行会报错，而不是悄悄无操作', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [image([parsed()])])
    expect(() => applyPlanEdit(state, draft, 'nope', { kind: 'date', value: '2026-01-05' })).toThrow()
  })
})

describe('导入计划：换账户', () => {
  /** 两个账户：A 里已有贵州茅台，B 里一只股票都没有 */
  function twoAccounts() {
    const withA = addAccount(createEmptyState('device-1', T0), '华泰', T0)
    const accountA = withA.accounts[0].id
    const withStock = addStock(withA, { accountId: accountA, name: '贵州茅台', code: '600519' }, T0)
    const withB = addAccount(withStock, '浙商', T0)
    const accountB = withB.accounts[1].id
    return { state: withB, accountA, accountB }
  }

  it('换到另一个账户：股票匹配按新账户重算，改过的字段与勾选作废', () => {
    const { state, accountA, accountB } = twoAccounts()
    const images = [image([parsed()])]
    const draft = createPlanDraft(accountA, images)
    const edited = applyPlanEdit(state, draft, draft.rows[0].id, { kind: 'price', value: 11.5 })
    const unchecked = applyPlanEdit(state, edited.draft, draft.rows[0].id, {
      kind: 'select',
      selected: false,
    })

    const switched = switchDraftAccount(unchecked.draft, accountB, images)
    const row = buildImportPlan(state, switched).groups[0].rows[0]

    expect(switched.accountId).toBe(accountB)
    // 价格回到截图原值：确认页那句「已做的修改将丢弃」说的就是这个
    expect(row.price).toBe(10)
    // 旧账户里匹配到的股票不能带过去：同一只股票在两个账户是两笔独立实体
    expect(switched.rows[0].stockId).toBeUndefined()
    expect(row.stock.status).toBe('needsCreate')
    // 没匹配上股票的行不可勾，旧账户的「取消勾选」也就不再有意义
    expect(row.selected).toBe(false)
  })

  it('选回原账户不重建：点开选择器又点回来，改动应当还在', () => {
    const { state, accountA } = twoAccounts()
    const images = [image([parsed()])]
    const draft = createPlanDraft(accountA, images)
    const edited = applyPlanEdit(state, draft, draft.rows[0].id, { kind: 'price', value: 11.5 })

    const same = switchDraftAccount(edited.draft, accountA, images)

    expect(same).toBe(edited.draft)
    expect(same.rows[0].price).toBe(11.5)
  })
})

describe('导入计划：边界', () => {
  it('没有任何图时给出空计划，统计全为 0', () => {
    const { state, accountId } = account()
    const plan = buildImportPlan(state, createPlanDraft(accountId, []))

    expect(plan.groups).toEqual([])
    expect(plan.selectedCount).toBe(0)
    expect(plan.skippedCount).toBe(0)
    expect(plan.createStockCount).toBe(0)
  })

  it('整批都与库内重复：全部标「疑似已导入」，一笔都不勾', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      {
        stockId: seeded.stocks[0].id,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 5,
        type: '买入',
      },
      T0,
    )
    const draft = createPlanDraft(accountId, [image([parsed()])])

    const plan = buildImportPlan(withTrade, draft)

    expect(plan.selectedCount).toBe(0)
    expect(plan.skippedCount).toBe(1)
    expect(plan.groups[0].rows[0].duplicate).toBe('existing')
  })

  it('整批都是新股票：没有可勾行，需新建数按名称去重', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [
      image([
        parsed({ name: '贵州茅台', date: '2026-01-02' }),
        parsed({ name: 'XD贵州茅台', code: '', date: '2026-01-03' }),
      ]),
    ])

    const plan = buildImportPlan(state, draft)

    expect(plan.selectedCount).toBe(0)
    expect(plan.skippedCount).toBe(2)
    expect(plan.createStockCount).toBe(1)
    expect(plan.groups[0].createStockCount).toBe(1)
  })
})

describe('导入计划：与批量入库的接缝', () => {
  it('同图内撞键写「同图内重复」，不再指回自己那一张', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed(), parsed({ rowIndex: 9 })])])

    const plan = buildImportPlan(seeded, draft)

    expect(plan.groups[0].mergedCount).toBe(1)
    expect(plan.groups[0].notes).toEqual(['同图内重复，已合并 1 笔'])
  })

  it('确认新建后未匹配的行变为可勾，指定已有股票则不再需要新建', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed({ name: '茅台' })])])
    const rowId = draft.rows[0].id

    const created = applyPlanEdit(seeded, draft, rowId, { kind: 'createStock' })
    expect(created.plan.groups[0].rows[0].selectable).toBe(true)
    expect(created.plan.groups[0].rows[0].stock.status).toBe('needsCreate')

    const picked = applyPlanEdit(seeded, created.draft, rowId, {
      kind: 'stock',
      stockId: seeded.stocks[0].id,
    })
    expect(picked.draft.rows[0].confirmCreate).toBe(false)
    expect(picked.plan.groups[0].rows[0].stock.status).toBe('matched')
  })

  it('默认不勾的行写出可读原因（未匹配、疑似已导入）', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      {
        stockId: seeded.stocks[0].id,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 5,
        type: '买入',
      },
      T0,
    )
    const unseen = buildImportPlan(withTrade, createPlanDraft(accountId, [image([parsed({ name: '茅台' })])]))
    const existing = buildImportPlan(withTrade, createPlanDraft(accountId, [image([parsed()])]))

    expect(unseen.groups[0].rows[0].blockers.join()).toContain('股票未匹配')
    expect(existing.groups[0].rows[0].warnings.join()).toContain('疑似已导入')
  })

  it('编辑日期后组内重新按时间排序', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([parsed({ date: '2026-01-02' }), parsed({ date: '2026-01-05', time: '10:00' })]),
    ])

    const edited = applyPlanEdit(seeded, draft, draft.rows[0].id, {
      kind: 'date',
      value: '2026-01-09',
    })

    expect(edited.plan.groups[0].rows.map((row) => row.date)).toEqual(['2026-01-05', '2026-01-09'])
  })

  it('勾选行转成入库输入：带图片哈希、模板与行号；疑似已导入带强制入库开关', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      {
        stockId: seeded.stocks[0].id,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 5,
        type: '买入',
      },
      T0,
    )
    const draft = createPlanDraft(accountId, [
      image([parsed({ rowIndex: 4, templateId: 'ths_statement_v1' })], 'hash-9'),
    ])
    const rowId = draft.rows[0].id
    const checked = applyPlanEdit(withTrade, draft, rowId, { kind: 'select', selected: true })

    const trades = selectedBatchTrades(checked.plan)

    expect(trades).toHaveLength(1)
    expect(trades[0].sourceRef).toEqual({
      imageHash: 'hash-9',
      templateId: 'ths_statement_v1',
      lineNo: 4,
    })
    expect(trades[0].allowDuplicate).toBe(true)
  })

  it('勾回的「疑似已导入」真的能入库：计划 → 批量入库走通', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      {
        stockId: seeded.stocks[0].id,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 5,
        type: '买入',
      },
      T0,
    )
    const draft = createPlanDraft(accountId, [image([parsed()])])
    const checked = applyPlanEdit(withTrade, draft, draft.rows[0].id, {
      kind: 'select',
      selected: true,
    })

    const result = ingestBatch(withTrade, { accountId, trades: selectedBatchTrades(checked.plan) }, T0)

    expect(result.inserted).toHaveLength(1)
    expect(result.skipped).toEqual([])
    expect(result.state.transactions).toHaveLength(2)
  })

  it('没勾的行不会进入库输入', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([parsed({ date: '2026-01-02' }), parsed({ date: '2026-01-03', amount: 1200 })]),
    ])

    const trades = selectedBatchTrades(buildImportPlan(seeded, draft))

    expect(trades).toHaveLength(1)
    expect(trades[0].date).toBe('2026-01-02')
  })
})
