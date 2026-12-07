import { describe, expect, it } from 'vitest'

import { addAccount, addStock, addTransaction, ingestBatch } from '../state'
import { createEmptyState } from '../types'
import type { TradeState } from '../types'
import { applyPlanEdit, buildImportPlan, createPlanDraft, selectedBatchTrades } from './plan'
import type { ImportImage } from './plan'
import {
  decodeOutcomeCounts,
  encodeOutcomeCounts,
  importedTrades,
  outcomeSkipLines,
  skippedTotal,
  summarizeImport,
} from './result'
import type { ParsedRow } from './types'

const T0 = '2026-01-01T00:00:00.000Z'
const TODAY = '2026-01-10'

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

function account(name = '浙商'): { state: TradeState; accountId: string } {
  const state = addAccount(createEmptyState('device-1', T0), name, T0)
  return { state, accountId: state.accounts[0].id }
}

describe('导入结果：数字口径', () => {
  it('全成功：入库笔数与新建股票数如实给出，其余归零', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([
        parsed({ rowIndex: 1, date: '2026-01-02' }),
        parsed({ rowIndex: 2, date: '2026-01-03', name: '宁德时代', code: '300750' }),
      ]),
    ])
    const waiting = applyPlanEdit(seeded, draft, draft.rows[1].id, { kind: 'createStock' }, TODAY)
    const checked = applyPlanEdit(
      seeded,
      waiting.draft,
      draft.rows[1].id,
      { kind: 'select', selected: true },
      TODAY,
    )
    const plan = checked.plan

    const outcome = summarizeImport(plan, ingestBatch(seeded, { accountId, trades: selectedBatchTrades(plan) }, T0))

    expect(outcome.inserted).toBe(2)
    expect(outcome.createdStocks).toBe(1)
    expect(outcome.suspectedDuplicate).toBe(0)
    expect(outcome.invalidFields).toBe(0)
    expect(outcome.needsStock).toBe(0)
    expect(outcome.uncheckedOther).toBe(0)
    expect(outcome.mergedDuplicates).toBe(0)
  })

  it('疑似已导入的行没勾回来：算「疑似重复」，不算自己取消', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      { stockId: seeded.stocks[0].id, date: '2026-01-02', price: 10, shares: 100, commission: 5, type: '买入' },
      T0,
    )
    const draft = createPlanDraft(accountId, [image([parsed()])])
    const plan = buildImportPlan(withTrade, draft, TODAY)

    const outcome = summarizeImport(plan, ingestBatch(withTrade, { accountId, trades: [] }, T0))

    expect(outcome.inserted).toBe(0)
    expect(plan.groups[0].rows[0].duplicate).toBe('existing')
    expect(outcome.suspectedDuplicate).toBe(1)
    expect(outcome.uncheckedOther).toBe(0)
  })

  it('字段非法勾不上：算「字段不合法」', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed({ price: 0 })])])
    const plan = buildImportPlan(seeded, draft, TODAY)

    const outcome = summarizeImport(plan, ingestBatch(seeded, { accountId, trades: [] }, T0))

    expect(plan.groups[0].rows[0].selectable).toBe(false)
    expect(outcome.invalidFields).toBe(1)
  })

  it('股票还没指定：单独算一类，提示「待指定」而不是笼统的未勾选', () => {
    const { state, accountId } = account()
    const draft = createPlanDraft(accountId, [image([parsed({ name: '某新股' })])])
    const plan = buildImportPlan(state, draft, TODAY)

    const outcome = summarizeImport(plan, ingestBatch(state, { accountId, trades: [] }, T0))

    expect(plan.groups[0].rows[0].stock.status).toBe('needsCreate')
    expect(outcome.needsStock).toBe(1)
    expect(outcome.invalidFields).toBe(0)
  })

  it('用户自己取消的勾：算「自己取消」', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed()])])
    const plan = buildImportPlan(seeded, draft, TODAY)
    expect(plan.groups[0].rows[0].selected).toBe(true)

    const unchecked = applyPlanEdit(seeded, draft, draft.rows[0].id, { kind: 'select', selected: false }, TODAY)
    const outcome = summarizeImport(
      unchecked.plan,
      ingestBatch(seeded, { accountId, trades: [] }, T0),
    )

    expect(outcome.uncheckedOther).toBe(1)
  })

  it('入库阶段撞库被拒：计入「疑似重复」', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const withTrade = addTransaction(
      seeded,
      { stockId: seeded.stocks[0].id, date: '2026-01-02', price: 10, shares: 100, commission: 5, type: '买入' },
      T0,
    )
    const draft = createPlanDraft(accountId, [image([parsed()])])
    const checked = applyPlanEdit(withTrade, draft, draft.rows[0].id, { kind: 'select', selected: true }, TODAY)
    const trades = selectedBatchTrades(checked.plan).map((trade) => ({ ...trade, allowDuplicate: false }))

    const outcome = summarizeImport(checked.plan, ingestBatch(withTrade, { accountId, trades }, T0))

    expect(outcome.inserted).toBe(0)
    expect(outcome.suspectedDuplicate).toBe(1)
  })

  it('同一批里两笔撞键：计入「合并」而不是跳过', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const trades = [
      {
        stockId: seeded.stocks[0].id,
        stockName: '贵州茅台',
        stockCode: '600519',
        date: '2026-01-02',
        type: '买入' as const,
        price: 10,
        shares: 100,
        commission: 5,
        sourceRef: { imageHash: 'a', templateId: 'ths_statement_v1', lineNo: 1 },
      },
      {
        stockId: seeded.stocks[0].id,
        stockName: '贵州茅台',
        stockCode: '600519',
        date: '2026-01-02',
        type: '买入' as const,
        price: 10,
        shares: 100,
        commission: 5,
        sourceRef: { imageHash: 'b', templateId: 'ths_statement_v1', lineNo: 2 },
      },
    ]
    const draft = createPlanDraft(accountId, [image([parsed()])])
    const plan = buildImportPlan(seeded, draft, TODAY)

    const outcome = summarizeImport(plan, ingestBatch(seeded, { accountId, trades }, T0))

    expect(outcome.inserted).toBe(1)
    expect(outcome.mergedDuplicates).toBe(1)
  })

  it('确认页就合并掉的截图重叠：计入「合并」', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [
      image([parsed({ rowIndex: 1, date: '2026-01-02' })], 'hash-1'),
      image([parsed({ rowIndex: 2, date: '2026-01-02' })], 'hash-2'),
    ])
    const plan = buildImportPlan(seeded, draft, TODAY)

    const outcome = summarizeImport(plan, ingestBatch(seeded, { accountId, trades: selectedBatchTrades(plan) }, T0))

    expect(plan.groups[1].mergedCount).toBe(1)
    expect(outcome.mergedDuplicates).toBe(1)
    expect(outcome.inserted).toBe(1)
  })

  it('手动改过的字段以改后的值为准：入库的就是新值', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const draft = createPlanDraft(accountId, [image([parsed({ amount: 1155 })])])
    const rowId = draft.rows[0].id
    const edited = applyPlanEdit(seeded, draft, rowId, { kind: 'price', value: 11.5 }, TODAY)
    const checked = applyPlanEdit(seeded, edited.draft, rowId, { kind: 'select', selected: true }, TODAY)

    const result = ingestBatch(seeded, { accountId, trades: selectedBatchTrades(checked.plan) }, T0)

    expect(result.inserted[0].price).toBe(11.5)
    expect(summarizeImport(checked.plan, result).inserted).toBe(1)
  })
})

describe('导入结果：跳过分类文案', () => {
  it('只列非 0 的分类，顺序固定', () => {
    const lines = outcomeSkipLines({
      suspectedDuplicate: 2,
      invalidFields: 0,
      needsStock: 1,
      uncheckedOther: 0,
    })

    expect(lines).toEqual([
      { label: '疑似重复，没有勾回', count: 2 },
      { label: '库里还没有这只股票，待指定', count: 1 },
    ])
  })

  it('全 0 时不出现任何一行', () => {
    expect(
      outcomeSkipLines({ suspectedDuplicate: 0, invalidFields: 0, needsStock: 0, uncheckedOther: 0 }),
    ).toEqual([])
  })

  it('跳过合计只算四类「为什么没入」，截图重叠合并不计入', () => {
    expect(
      skippedTotal({ suspectedDuplicate: 2, invalidFields: 3, needsStock: 1, uncheckedOther: 4 }),
    ).toBe(10)
    expect(
      skippedTotal({ suspectedDuplicate: 0, invalidFields: 0, needsStock: 0, uncheckedOther: 0 }),
    ).toBe(0)
  })
})

describe('导入结果：路由参数编解码', () => {
  it('六个计数原样往返', () => {
    const counts = {
      createdStocks: 2,
      suspectedDuplicate: 1,
      invalidFields: 3,
      needsStock: 4,
      uncheckedOther: 5,
      mergedDuplicates: 6,
    }

    expect(decodeOutcomeCounts(encodeOutcomeCounts(counts))).toEqual(counts)
  })

  it('缺参数、脏参数一律按 0 处理，不抛错', () => {
    expect(decodeOutcomeCounts({})).toEqual({
      createdStocks: 0,
      suspectedDuplicate: 0,
      invalidFields: 0,
      needsStock: 0,
      uncheckedOther: 0,
      mergedDuplicates: 0,
    })
    expect(decodeOutcomeCounts({ created: 'abc', invalidFields: '-2' }).invalidFields).toBe(0)
  })
})

describe('导入结果：按批次回查流水', () => {
  it('只取本批次、未删除的流水', () => {
    const { state, accountId } = account()
    const seeded = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
    const trades = [parsed({ rowIndex: 1 }), parsed({ rowIndex: 2, date: '2026-01-03' })]
    const result = ingestBatch(
      seeded,
      {
        accountId,
        batchId: 'batch-1',
        trades: trades.map((row) => ({
          stockId: seeded.stocks[0].id,
          stockName: row.name,
          stockCode: '600519',
          date: row.date,
          type: row.type,
          price: row.price,
          shares: row.shares,
          commission: row.commission,
          sourceRef: { imageHash: 'h', templateId: row.templateId, lineNo: row.rowIndex },
        })),
      },
      T0,
    )

    expect(importedTrades(result.state, 'batch-1')).toHaveLength(2)
    expect(importedTrades(result.state, 'batch-2')).toEqual([])
    expect(importedTrades(result.state, '')).toEqual([])

    const deleted = {
      ...result.state,
      transactions: result.state.transactions.map((trade) => ({ ...trade, deletedAt: T0 })),
    }
    expect(importedTrades(deleted, 'batch-1')).toEqual([])
  })
})
