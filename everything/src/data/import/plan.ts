import {
  accountLiveDedupeKeys,
  computeDedupeKey,
  normalizeStockName,
  stockDedupeKey,
  tradeFieldIssues,
} from '../types'
import { isValidDateString, todayString } from '../../utils/format'
import { amountMismatchIssue } from './amount-check'
import { resolveStockId } from './normalize'
import type { BatchTradeDraft, Stock, TradeState, TransactionKind } from '../types'
import type { FeeMissing, ParsedRow, SkippedRow } from './types'

/** 一张截图与它上面解析出的待确认笔 */
export interface ImportImage {
  imageHash: string
  rows: ParsedRow[]
  /** 这张图被丢掉的行：组头「识别 N 行 · 采用 M 行 · 丢弃 K 行」里的 K */
  skipped?: SkippedRow[]
  /** 这张图的列位是否可信；false 时其下所有行默认不勾（仍可手动勾选） */
  columnsTrusted?: boolean
}

/** 一张图丢弃的行按原因聚合后的一条 */
export interface PlanDrop {
  label: string
  count: number
}

/**
 * 页脚、空状态、月份分组行不是流水行：它们不进「识别 N 行」的分母，
 * 否则表头与筛选横幅都会算进去，出现「识别 73 行、采用 7 行」这种吓人的数字。
 *
 * 导出给审计跑批用：那边要独立按同一口径算「应该丢弃多少行」再与组头对账。
 */
export const NON_STATEMENT_KINDS: SkippedRow['kind'][] = ['月份分组', '空状态', '页脚']

/** 「没能识别」按具体原因聚合；银证转账、申购配号、逆回购、未归属行按类别单列 */
function dropLabel(row: SkippedRow): string {
  return row.kind === '无法识别' ? row.reason : row.kind
}

/** 流水行类跳过按原因聚合，保持首次出现的顺序 */
export function droppedRows(skipped: SkippedRow[] = []): PlanDrop[] {
  const byLabel = new Map<string, PlanDrop>()
  for (const row of skipped) {
    if (NON_STATEMENT_KINDS.includes(row.kind)) continue
    const label = dropLabel(row)
    const found = byLabel.get(label)
    if (found) found.count += 1
    else byLabel.set(label, { label, count: 1 })
  }
  return [...byLabel.values()]
}

/**
 * 手续费缺失的两种说法：`--` 是券商还没结算（等明天重导），空白是没读到（可能图没拍全）。
 *
 * 两种情况都先按 0 记账、默认不勾，但下一步不一样，所以文案必须分开（ADR 0020）。
 */
const FEE_MISSING_WARNING: Record<FeeMissing, string> = {
  pending: '券商尚未更新手续费，暂按 0 记账，请确认或填写',
  unread: '手续费没读到，暂按 0 记账，请确认或填写',
}

/**
 * 计划里的可编辑行：确认页改的就是这些字段。
 *
 * `amount` 是**截图上读到的成交金额**，不随改价格/股数变化——它是交叉校验的参照物，
 * 一旦被编辑覆盖，「金额与价格×数量±费用不一致」就永远查不出来了。
 */
export interface PlanDraftRow {
  /** 跨重建稳定的标识：图序号 + 行序号 */
  id: string
  imageIndex: number
  rowIndex: number
  /** 解析用的模板标识：入库时写进溯源，换模板后可回溯是哪一版读出来的 */
  templateId: string
  type: TransactionKind
  /** 用户在确认页指定的股票；空表示按名称匹配 */
  stockId?: string
  /** 归一后的股票名称 */
  stockName: string
  /** 截图（或行情字典）给出的代码，可为空 */
  stockCode: string
  date: string
  time: string
  price: number
  shares: number
  commission: number
  /**
   * 截图没给出手续费时的形态。这是截图事实，不随人输入清除：
   * 它既决定警告文案（`commission` 为 0 时才显示），也决定金额校验换基准。
   */
  feeMissing?: FeeMissing
  dividend?: number
  /** 截图上的成交金额（股息为带符号金额）；没有参照时为 undefined */
  amount?: number
  /** 解析层给出的提示（只说明情况，不影响默认勾选），重建时保留 */
  sourceHints?: string[]
  /** 解析层给出的警告（默认不勾但仍可勾），重建时保留 */
  sourceWarnings: string[]
  /** 用户手动勾选/取消；未设置则按建议 */
  selectedOverride?: boolean
  /** 用户确认「按截图上的名称新建这只股票」：未匹配的行只有确认后才可勾 */
  confirmCreate?: boolean
  note?: string
}

export interface PlanDraft {
  accountId: string
  /** 只留组头要用的信息：图序号由数组下标决定，哈希用来对回原图，列位标记决定默认勾选，drops 填账目 */
  images: { imageHash: string; columnsTrusted?: boolean; drops: PlanDrop[] }[]
  rows: PlanDraftRow[]
}

export type StockMatch =
  | { status: 'matched'; stockId: string; name: string; code: string }
  | { status: 'needsCreate'; name: string; code: string }

/**
 * 重复分类。只有页面看得见的行才需要这个字段：
 * 与本批前面某张图撞键的行已经被合并掉（见组头 `notes`），不会出现在行上。
 */
export type DuplicateKind = 'none' | 'existing'

export interface PlanRow extends Omit<PlanDraftRow, 'selectedOverride'> {
  stock: StockMatch
  /** 提示：只说明情况，照常默认勾选 */
  hints: string[]
  /** 警告：默认不勾，但仍可勾选 */
  warnings: string[]
  /** 阻断：勾不上，必须先改 */
  blockers: string[]
  duplicate: DuplicateKind
  /** 能否被勾选：有阻断时为 false */
  selectable: boolean
  /** 建议是否默认勾上（用户可覆盖） */
  defaultSelected: boolean
  selected: boolean
}

export interface PlanGroup {
  imageIndex: number
  imageHash: string
  /** 该图识别到的笔数（合并前） */
  recognizedCount: number
  /** 被合并掉的笔数 */
  mergedCount: number
  /** 待核对笔数（页面上呈现的行数） */
  reviewCount: number
  /** 该图当前勾选、可入库的笔数 */
  selectedCount: number
  /** 该图需要新建的股票数（按名称去重） */
  createStockCount: number
  /** 组头标注，如「与第 1 张重复，已合并 1 笔」 */
  notes: string[]
  /** 这张图被丢掉、没进待确认笔的流水行数（含银证转账、申购配号、逆回购、未归属行） */
  droppedCount: number
  /** 丢弃原因按类别聚合，组头账目用 */
  drops: PlanDrop[]
  rows: PlanRow[]
}

export interface ImportPlan {
  accountId: string
  groups: PlanGroup[]
  /** 当前勾选、可入库的笔数 */
  selectedCount: number
  /** 未勾选（含疑似已导入、非法、需指定股票）的笔数；被合并掉的行不计入 */
  skippedCount: number
  /** 整批需要新建的股票数（按名称去重） */
  createStockCount: number
}

/** 建草稿：把每张图的待确认笔摊平成可编辑行，按图顺序编号 */
export function createPlanDraft(accountId: string, images: ImportImage[]): PlanDraft {
  const rows = images.flatMap((item, imageIndex) =>
    item.rows.map((row, index) => toDraftRow(row, imageIndex, `${imageIndex}-${index}`)),
  )
  return {
    accountId,
    images: images.map((item) => ({
      imageHash: item.imageHash,
      columnsTrusted: item.columnsTrusted,
      drops: droppedRows(item.skipped ?? []),
    })),
    rows,
  }
}

/**
 * 把这一批截图改投到另一个账户。
 *
 * 账户决定股票实体：同一只股票在两个账户里是不同的 `stockId`，幂等键里也带着股票与账户，
 * 所以不能只换 `draft.accountId` 一个字段——匹配结果、去重分类、勾选建议必须整批按新账户重算。
 * 重建用的是识别结果本身，因此改过的字段、指定过的股票、勾选过的行都会回到初始状态：
 * 确认页在换账户前提示的「已做的修改将丢弃」，兑现的就是这条。
 *
 * 选回原账户直接返回原草稿：什么都没变，不该因为点开选择器又点回来就丢掉编辑。
 */
export function switchDraftAccount(
  draft: PlanDraft,
  accountId: string,
  images: ImportImage[],
): PlanDraft {
  if (draft.accountId === accountId) return draft
  return createPlanDraft(accountId, images)
}

function toDraftRow(row: ParsedRow, imageIndex: number, id: string): PlanDraftRow {
  return {
    id,
    imageIndex,
    rowIndex: row.rowIndex,
    templateId: row.templateId,
    type: row.type,
    stockName: normalizeStockName(row.name) || row.name,
    stockCode: (row.code ?? '').trim(),
    date: row.date,
    time: row.time,
    price: row.price,
    shares: row.shares,
    commission: row.commission,
    ...(row.feeMissing ? { feeMissing: row.feeMissing } : {}),
    ...(row.dividend !== undefined ? { dividend: row.dividend } : {}),
    amount: row.amount,
    sourceHints: [...(row.hints ?? [])],
    sourceWarnings: [...row.warnings],
    ...(row.note ? { note: row.note } : {}),
  }
}

/** 账户内未删除的股票 */
function accountStocks(state: TradeState, accountId: string): Stock[] {
  return state.stocks.filter((item) => item.accountId === accountId && !item.deletedAt)
}

/** 按 id、精确名称、归一名称依次找股票；找不到返回 null */
function matchStock(
  stocks: Stock[],
  row: Pick<PlanDraftRow, 'stockId' | 'stockName' | 'stockCode'>,
): StockMatch {
  const pickedId = row.stockId ?? resolveStockId(row.stockName, stocks)
  const picked = pickedId ? stocks.find((item) => item.id === pickedId) : undefined
  if (picked) {
    return { status: 'matched', stockId: picked.id, name: picked.name, code: picked.code }
  }
  return { status: 'needsCreate', name: row.stockName, code: row.stockCode }
}

function sortByTime<T extends { date: string; time: string }>(rows: T[]): T[] {
  return [...rows].sort((a, b) => {
    if (a.date !== b.date) return a.date.localeCompare(b.date)
    return a.time.localeCompare(b.time)
  })
}

/**
 * 一行不能被勾选的原因：字段不合法、日期晚于今天、截图金额与字段对不上。
 *
 * 金额对不上判阻断而不是警告：放行就是让人把错的数写进库，
 * 所以「金额保留截图值、这一行勾不上、必须人改」。
 */
function rowBlockers(row: PlanDraftRow, today: string): string[] {
  const blockers = tradeFieldIssues(row)

  // 解析层会挡掉晚于今天的日期，但确认页可以手改，改完还得再挡一次
  if (isValidDateString(row.date) && row.date > today) {
    blockers.push('交易日期不能晚于今天')
  }

  // 手续费缺失的截图，金额也还没扣费：按「价格×股数」比，而不是按含费净额比
  const amountIssue = amountMismatchIssue({ ...row, feeIncluded: !row.feeMissing })
  if (amountIssue) blockers.push(amountIssue)
  return blockers
}

/** 幂等键的股票键：已匹配用库里的股票，未匹配用截图上的名称与代码（与入库时的建股票口径一致） */
function stockKeyOf(row: PlanDraftRow, stock: StockMatch): string {
  return stock.status === 'matched'
    ? stockDedupeKey({ name: stock.name, code: stock.code })
    : stockDedupeKey({ name: row.stockName, code: row.stockCode })
}

/** 按图分组、组内按时间正序，算出重复分类、勾选建议、组级与整批统计 */
export function buildImportPlan(
  state: TradeState,
  draft: PlanDraft,
  today: string = todayString(),
): ImportPlan {
  const stocks = accountStocks(state, draft.accountId)
  const existingKeys = accountLiveDedupeKeys(state, draft.accountId)

  const byImage = new Map<number, PlanRow[]>()
  const mergedFrom = new Map<number, Map<number, number>>()
  /** 本批里首次出现某个键的那一行（记它的图序号）：后面撞键的行合并到它 */
  const firstRowByKey = new Map<string, number>()

  for (const draftRow of draft.rows) {
    const stock = matchStock(stocks, draftRow)
    const blockers = rowBlockers(draftRow, today)
    const nameMissing = stock.status === 'needsCreate' && stock.name.trim() === ''
    const canCreate = stock.status === 'matched' || (draftRow.confirmCreate === true && !nameMissing)
    if (stock.status === 'needsCreate') {
      if (draftRow.confirmCreate !== true) blockers.push('股票未匹配，需先指定或确认新建')
      else if (nameMissing) blockers.push('股票名称为空，需填写后再新建')
    }
    const key = computeDedupeKey(stockKeyOf(draftRow, stock), draftRow)
    const survivorImage = firstRowByKey.get(key)

    if (survivorImage !== undefined) {
      // 同批次撞键＝截图重叠：不重复呈现，只在组头说明合并来源
      const perSurvivor = mergedFrom.get(draftRow.imageIndex) ?? new Map<number, number>()
      perSurvivor.set(survivorImage, (perSurvivor.get(survivorImage) ?? 0) + 1)
      mergedFrom.set(draftRow.imageIndex, perSurvivor)
      continue
    }
    firstRowByKey.set(key, draftRow.imageIndex)

    const duplicate: DuplicateKind = existingKeys.has(key) ? 'existing' : 'none'
    const warnings = [...draftRow.sourceWarnings]
    // 手续费缺失是截图事实：人填过后（commission 非 0）警告自然消失，但标记要留着——
    // 它同时说明截图金额也没扣费，金额交叉校验据此换基准
    if (draftRow.feeMissing && draftRow.commission === 0 && draftRow.type !== '股息') {
      warnings.push(FEE_MISSING_WARNING[draftRow.feeMissing])
    }
    if (duplicate === 'existing') warnings.push('疑似已导入，默认不勾')
    const selectable = canCreate && blockers.length === 0
    // 列位不可信的图解析出的字段可能整列错位：可勾，但整图默认不勾，等人核对
    const columnsTrusted = draft.images[draftRow.imageIndex]?.columnsTrusted ?? true
    // 默认勾选：无警告、无阻断（由 selectable 保证）、股票已匹配、非疑似已导入。
    // 提示不影响默认勾选；确认新建的行虽然可勾，但新建股票有副作用，默认仍不勾
    const defaultSelected =
      selectable &&
      columnsTrusted &&
      stock.status === 'matched' &&
      duplicate === 'none' &&
      warnings.length === 0
    const selected = selectable && (draftRow.selectedOverride ?? defaultSelected)

    const row: PlanRow = {
      ...stripOverride(draftRow),
      stock,
      hints: [...(draftRow.sourceHints ?? [])],
      warnings,
      blockers,
      duplicate,
      selectable,
      defaultSelected,
      selected,
    }
    const list = byImage.get(draftRow.imageIndex) ?? []
    list.push(row)
    byImage.set(draftRow.imageIndex, list)
  }

  const groups: PlanGroup[] = []
  for (let imageIndex = 0; imageIndex < draft.images.length; imageIndex += 1) {
    const source = draft.rows.filter((row) => row.imageIndex === imageIndex)
    const rows = sortByTime(byImage.get(imageIndex) ?? [])
    const notes = [...(mergedFrom.get(imageIndex) ?? new Map<number, number>()).entries()]
      .sort((a, b) => a[0] - b[0])
      .map(([from, count]) =>
        from === imageIndex
          ? `同图内重复，已合并 ${count} 笔`
          : `与第 ${from + 1} 张重复，已合并 ${count} 笔`,
      )
    const drops = draft.images[imageIndex]?.drops ?? []
    groups.push({
      imageIndex,
      imageHash: draft.images[imageIndex]?.imageHash ?? '',
      recognizedCount: source.length,
      // 被合并掉的笔 = 识别到的 − 页面上留下的
      mergedCount: source.length - rows.length,
      reviewCount: rows.length,
      selectedCount: rows.filter((row) => row.selected).length,
      createStockCount: new Set(
        rows.filter((row) => row.stock.status === 'needsCreate').map((row) => row.stockName),
      ).size,
      notes,
      droppedCount: drops.reduce((sum, drop) => sum + drop.count, 0),
      drops,
      rows,
    })
  }

  const allRows = groups.flatMap((group) => group.rows)
  return {
    accountId: draft.accountId,
    groups,
    selectedCount: allRows.filter((row) => row.selected).length,
    skippedCount: allRows.filter((row) => !row.selected).length,
    createStockCount: new Set(
      allRows.filter((row) => row.stock.status === 'needsCreate').map((row) => row.stockName),
    ).size,
  }
}

/**
 * 一张图的组头账目：「识别 N 行 · 采用 M 行 · 丢弃 K 行（原因）」，N = M + K。
 *
 * 分母是解析层认出的流水行（采用 + 丢弃），不是 OCR 原始行数；原因按类别聚合，
 * 只有一种原因时只写原因，多种原因时各带行数——用户要能看出少了几行、少在哪。
 */
export function planGroupLedger(group: PlanGroup): string {
  const reasons = group.drops.map((drop) =>
    group.drops.length > 1 ? `${drop.label} ${drop.count} 行` : drop.label,
  )
  const detail = reasons.length > 0 ? `（${reasons.join('、')}）` : ''
  return `识别 ${group.recognizedCount + group.droppedCount} 行 · 采用 ${group.recognizedCount} 行 · 丢弃 ${group.droppedCount} 行${detail}`
}

/**
 * 把计划里勾选的行变成批量入库的输入。
 *
 * 规则都留在这里：页面只回传「勾了哪些、改成了什么」，不自己拼溯源与重复开关——
 * 否则页面一改口径，入库那侧就与计划算出的结论分叉。
 */
export function selectedBatchTrades(plan: ImportPlan): BatchTradeDraft[] {
  return plan.groups.flatMap((group) =>
    group.rows
      .filter((row) => row.selected)
      .map((row) => ({
        ...(row.stock.status === 'matched' ? { stockId: row.stock.stockId } : {}),
        stockName: row.stock.name,
        stockCode: row.stock.code,
        date: row.date,
        ...(row.time ? { time: row.time } : {}),
        type: row.type,
        price: row.price,
        shares: row.shares,
        commission: row.commission,
        ...(row.dividend !== undefined ? { dividend: row.dividend } : {}),
        ...(row.note ? { note: row.note } : {}),
        sourceRef: {
          imageHash: group.imageHash,
          templateId: row.templateId,
          lineNo: row.rowIndex,
        },
        // 库内已有同键、用户仍勾上：这一笔必须真的写进去
        ...(row.duplicate === 'existing' ? { allowDuplicate: true } : {}),
      })),
  )
}

/** 确认页能发起的编辑：业务字段 + 勾选 */
export type PlanEdit =
  | { kind: 'type'; value: TransactionKind }
  | { kind: 'price'; value: number }
  | { kind: 'shares'; value: number }
  | { kind: 'commission'; value: number }
  | { kind: 'dividend'; value: number }
  | { kind: 'date'; value: string }
  | { kind: 'time'; value: string }
  /** 手工指定账户内已有股票 */
  | { kind: 'stock'; stockId: string }
  /** 按填写的名称与代码新建股票：名称必填、代码可空 */
  | { kind: 'newStock'; name: string; code: string }
  /** 确认按截图上的名称新建股票（名称必填、代码可空） */
  | { kind: 'createStock' }
  | { kind: 'select'; selected: boolean }

/** 股数的符号由方向决定：买入为正、卖出为负、股息为 0 */
function signedShares(type: TransactionKind, shares: number): number {
  if (type === '股息') return 0
  return type === '卖出' ? -Math.abs(shares) : Math.abs(shares)
}

function editRow(row: PlanDraftRow, edit: PlanEdit): PlanDraftRow {
  switch (edit.kind) {
    case 'type': {
      if (edit.value === '股息') {
        // 股息没有成交价、股数与手续费；只有金额。截图金额仍原样保留作参照
        return { ...row, type: '股息', price: 0, shares: 0, commission: 0 }
      }
      return {
        ...row,
        type: edit.value,
        shares: signedShares(edit.value, row.shares),
        dividend: undefined,
      }
    }
    case 'price':
      // 不在这里夹住负值：夹成 0 会让输入框看到 -5、库里变成 0，
      // 负值该由 tradeFieldIssues 明确报「价格不合法」，而不是被静默改掉
      return { ...row, price: edit.value }
    case 'shares':
      return { ...row, shares: signedShares(row.type, edit.value) }
    case 'commission':
      return { ...row, commission: edit.value }
    case 'dividend':
      return { ...row, dividend: edit.value }
    case 'date':
      return { ...row, date: edit.value }
    case 'time':
      return { ...row, time: edit.value }
    case 'stock':
      // 指定了已有股票，就不再需要「确认新建」
      return { ...row, stockId: edit.stockId, confirmCreate: false }
    case 'newStock':
      // 用户填的名称/代码覆盖截图读到的值；名称是否为空由计划层的校验拦，这里不吞掉
      return {
        ...row,
        stockId: undefined,
        confirmCreate: true,
        stockName: edit.name.trim(),
        stockCode: edit.code.trim(),
      }
    case 'createStock':
      return { ...row, stockId: undefined, confirmCreate: true }
    case 'select':
      return { ...row, selectedOverride: edit.selected }
    default:
      return assertNever(edit)
  }
}

/** 新增 `PlanEdit` 分支却忘了处理时，这里会编译失败而不是运行时返回 undefined */
function assertNever(value: never): never {
  throw new Error(`导入计划：未处理的编辑类型 ${JSON.stringify(value)}`)
}

/**
 * 编辑一行后重新出计划：改动先落到草稿，再整体重建，
 * 这样幂等键、重复分类、组统计都跟着新值走，不会留下按旧值算出的结论。
 */
export function applyPlanEdit(
  state: TradeState,
  draft: PlanDraft,
  rowId: string,
  edit: PlanEdit,
  today: string = todayString(),
): { draft: PlanDraft; plan: ImportPlan } {
  if (!draft.rows.some((row) => row.id === rowId)) {
    throw new Error(`导入计划：找不到行 ${rowId}`)
  }
  const rows = draft.rows.map((row) => (row.id === rowId ? editRow(row, edit) : row))
  const next: PlanDraft = { ...draft, rows }
  return { draft: next, plan: buildImportPlan(state, next, today) }
}

function stripOverride(row: PlanDraftRow): Omit<PlanDraftRow, 'selectedOverride'> {
  const { selectedOverride: _ignored, ...rest } = row
  return rest
}
