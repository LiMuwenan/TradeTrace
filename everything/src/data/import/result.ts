import type { BatchIngestResult, TradeState, TransactionTrade } from '../types'
import type { ImportPlan } from './plan'

/**
 * 一次导入的「结果页数字」：真正写进去的、没提交的、被合并的分开算。
 *
 * 关键在「为什么没入」要说人话。票面要的是重复/非法/未勾选三分类，但如果只按
 * `ingestBatch` 的跳过原因统计，正常流程里几乎全是 0——确认页本来就把重复与非法行
 * 默认挡住、勾不上，于是所有真实跳过都挤进「未勾选」一项，结果页等于没说。
 * 所以这里按「下一步该做什么」给未提交的行归类：去勾回重复、去改非法字段、去指定股票。
 */

/** 结果页需要的计数（入库笔数由库内回查，不在参数里） */
export interface ImportOutcomeCounts {
  createdStocks: number
  /** 疑似重复：确认页没勾回的，加上入库时撞库的 */
  suspectedDuplicate: number
  /** 字段不合法：校对没通过勾不上的，加上入库时被拒的 */
  invalidFields: number
  /** 库里没有同名股票、还没指定或新建 */
  needsStock: number
  /** 用户自己取消的勾 */
  uncheckedOther: number
  /** 截图重叠被合并：确认页合并的，加上入库时撞键合并的 */
  mergedDuplicates: number
}

export interface ImportOutcome extends ImportOutcomeCounts {
  inserted: number
}

/** 未提交的行按「下一步该做什么」归类 */
function classifyUnselected(plan: ImportPlan): Pick<
  ImportOutcomeCounts,
  'suspectedDuplicate' | 'invalidFields' | 'needsStock' | 'uncheckedOther'
> {
  const counts = { suspectedDuplicate: 0, invalidFields: 0, needsStock: 0, uncheckedOther: 0 }
  for (const group of plan.groups) {
    for (const row of group.rows) {
      if (row.selected) continue
      if (row.stock.status === 'needsCreate' && row.confirmCreate !== true) counts.needsStock += 1
      else if (!row.selectable) counts.invalidFields += 1
      else if (row.duplicate === 'existing') counts.suspectedDuplicate += 1
      else counts.uncheckedOther += 1
    }
  }
  return counts
}

export function summarizeImport(
  plan: ImportPlan,
  result: Pick<BatchIngestResult, 'inserted' | 'createdStocks' | 'skipped'>,
): ImportOutcome {
  const byIngest = { merged: 0, duplicate: 0, invalid: 0 }
  for (const skip of result.skipped) byIngest[skip.reason] += 1

  const unselected = classifyUnselected(plan)
  return {
    inserted: result.inserted.length,
    createdStocks: result.createdStocks.length,
    suspectedDuplicate: unselected.suspectedDuplicate + byIngest.duplicate,
    invalidFields: unselected.invalidFields + byIngest.invalid,
    needsStock: unselected.needsStock,
    uncheckedOther: unselected.uncheckedOther,
    mergedDuplicates:
      plan.groups.reduce((sum, group) => sum + group.mergedCount, 0) + byIngest.merged,
  }
}

/** 结果页要列的跳过分类（顺序固定，只留非 0 行）；文案与口径一起维护 */
export function outcomeSkipLines(
  counts: Pick<
    ImportOutcomeCounts,
    'suspectedDuplicate' | 'invalidFields' | 'needsStock' | 'uncheckedOther'
  >,
): { label: string; count: number }[] {
  return [
    { label: '疑似重复，没有勾回', count: counts.suspectedDuplicate },
    { label: '字段不合法或校对没通过', count: counts.invalidFields },
    { label: '库里还没有这只股票，待指定', count: counts.needsStock },
    { label: '自己取消的勾选', count: counts.uncheckedOther },
  ].filter((line) => line.count > 0)
}

/**
 * 跳过合计：四类「为什么没入」之和，不含截图重叠合并（那些本就和另一笔是同一条）。
 * 口径放在这里而不是页面里累加，页面只负责展示。
 */
export function skippedTotal(
  counts: Pick<
    ImportOutcomeCounts,
    'suspectedDuplicate' | 'invalidFields' | 'needsStock' | 'uncheckedOther'
  >,
): number {
  return outcomeSkipLines(counts).reduce((sum, line) => sum + line.count, 0)
}

/**
 * 结果页的跳过数只能靠路由参数传：库里不会给「跳过」留痕，只有入库那一刻知道。
 * 字段名集中在这里编解码，避免跳转与读取两处各写一遍 key、改一个忘一个。
 */
export function encodeOutcomeCounts(counts: ImportOutcomeCounts): Record<string, string> {
  return {
    created: String(counts.createdStocks),
    suspectedDuplicate: String(counts.suspectedDuplicate),
    invalidFields: String(counts.invalidFields),
    needsStock: String(counts.needsStock),
    uncheckedOther: String(counts.uncheckedOther),
    mergedDuplicates: String(counts.mergedDuplicates),
  }
}

function toCount(value: string | string[] | undefined): number {
  const raw = Array.isArray(value) ? value[0] : value
  const parsed = Number(raw)
  return Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : 0
}

export function decodeOutcomeCounts(
  params: Record<string, string | string[] | undefined>,
): ImportOutcomeCounts {
  return {
    createdStocks: toCount(params.created),
    suspectedDuplicate: toCount(params.suspectedDuplicate),
    invalidFields: toCount(params.invalidFields),
    needsStock: toCount(params.needsStock),
    uncheckedOther: toCount(params.uncheckedOther),
    mergedDuplicates: toCount(params.mergedDuplicates),
  }
}

/** 结果页的「入了多少笔」回查库内流水：参数可能过期，库里的才算数 */
export function importedTrades(
  state: Pick<TradeState, 'transactions'>,
  batchId: string,
): TransactionTrade[] {
  if (!batchId) return []
  return state.transactions.filter(
    (trade) => !trade.deletedAt && trade.sourceRef?.batchId === batchId,
  )
}
