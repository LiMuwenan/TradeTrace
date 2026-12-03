import { isValidDateString } from '../utils/format'

import { createId } from './ids'
import { computeDedupeKey, normalizeStockName, stockDedupeKey } from './types'
import type {
  Account,
  AccountFeeConfig,
  AccountFeeInput,
  BatchIngestInput,
  BatchIngestResult,
  BatchSkip,
  BatchTradeDraft,
  EntityMeta,
  Stock,
  StockInput,
  TradeState,
  TransactionInput,
  TransactionTrade,
  Transfer,
  TransferInput,
  TTrade,
  TTradeInput,
} from './types'

type MutableLists = Pick<
  TradeState,
  'accounts' | 'stocks' | 'transactions' | 'tTrades' | 'transfers' | 'feeConfigs'
>

/** 任何变更都推进快照版本，供同步合并判断新旧 */
function touch(state: TradeState, now: string, patch: Partial<MutableLists>): TradeState {
  return { ...state, ...patch, revision: state.revision + 1, updatedAt: now }
}

/** 软删除：只写墓碑，不物理移除，保证另一台设备上的旧副本不会复活数据 */
function tombstone<T extends EntityMeta>(
  items: T[],
  match: (item: T) => boolean,
  now: string,
): T[] {
  return items.map((item) =>
    match(item) && !item.deletedAt ? { ...item, deletedAt: now, updatedAt: now } : item,
  )
}

export function addAccount(state: TradeState, name: string, now: string): TradeState {
  const account: Account = {
    id: createId(),
    name,
    createdAt: now,
    updatedAt: now,
  }
  return touch(state, now, { accounts: [...state.accounts, account] })
}

export function deleteAccount(state: TradeState, accountId: string, now: string): TradeState {
  const stockIds = new Set(
    state.stocks.filter((item) => item.accountId === accountId && !item.deletedAt).map((item) => item.id),
  )
  const transactionIds = new Set(
    state.transactions
      .filter((item) => stockIds.has(item.stockId) && !item.deletedAt)
      .map((item) => item.id),
  )
  return touch(state, now, {
    accounts: tombstone(state.accounts, (item) => item.id === accountId, now),
    stocks: tombstone(state.stocks, (item) => stockIds.has(item.id), now),
    transactions: tombstone(state.transactions, (item) => transactionIds.has(item.id), now),
    tTrades: tombstone(
      state.tTrades,
      (item) =>
        transactionIds.has(item.buyTransactionId) || transactionIds.has(item.sellTransactionId),
      now,
    ),
    // 费率跟着账户走：账户删了，这份配置也不该再参与任何计算
    feeConfigs: tombstone(state.feeConfigs ?? [], (item) => item.accountId === accountId, now),
    // 转账归属账户：账户删了，这些钱也就不该再出现在任何视图里
    transfers: tombstone(state.transfers ?? [], (item) => item.accountId === accountId, now),
  })
}

/** 删除账户会连带影响的规模，供删除前确认框展示 */
export interface AccountDeleteImpact {
  /** 将连带删除的股票数（不含已写墓碑的） */
  stockCount: number
  /** 这些股票下将连带删除的流水数（不含已写墓碑的） */
  transactionCount: number
}

/**
 * 统计删除某账户会连带删掉多少股票与流水。
 *
 * 与 `deleteAccount` 的级联口径对齐：只数「未写墓碑」的股票与流水，
 * 已删除的墓碑不进入计数，否则确认框会把历史坟头也算成人头。
 */
export function accountDeleteImpact(state: TradeState, accountId: string): AccountDeleteImpact {
  const stockIds = new Set(
    state.stocks
      .filter((item) => item.accountId === accountId && !item.deletedAt)
      .map((item) => item.id),
  )
  const transactionCount = state.transactions.filter(
    (item) => stockIds.has(item.stockId) && !item.deletedAt,
  ).length
  return { stockCount: stockIds.size, transactionCount }
}

/**
 * 保存账户费率：与账户一对一，存在就改写那一行，没有才新增。
 *
 * 墓碑过的那份会被「复活」成同一行（保留 id）而不是再插一条，
 * 否则同一个账户会读出两份配置，谁生效全靠运气。
 */
export function saveFeeConfig(
  state: TradeState,
  input: AccountFeeInput,
  now: string,
): TradeState {
  const feeConfigs = state.feeConfigs ?? []
  const existing = feeConfigs.find((item) => item.accountId === input.accountId)
  const next: AccountFeeConfig = {
    id: existing?.id ?? createId(),
    createdAt: existing?.createdAt ?? now,
    updatedAt: now,
    accountId: input.accountId,
    commissionIncludesRegFee: input.commissionIncludesRegFee,
    buy: { ...input.buy },
    sell: { ...input.sell },
  }
  return touch(state, now, {
    feeConfigs: existing
      ? feeConfigs.map((item) => (item.id === existing.id ? next : item))
      : [...feeConfigs, next],
  })
}

export function addTransfer(state: TradeState, input: TransferInput, now: string): TradeState {
  const transfer: Transfer = {
    ...input,
    id: createId(),
    createdAt: now,
    updatedAt: now,
  }
  return touch(state, now, { transfers: [...(state.transfers ?? []), transfer] })
}

/**
 * 编辑转账：按 id 原地替换那一行，只刷新 `updatedAt`。
 * 转账可以改账户、方向、金额、日期与备注——它不参与任何收益计算，改哪一项都不牵连别的表。
 */
export function updateTransfer(state: TradeState, transfer: Transfer, now: string): TradeState {
  const updated: Transfer = { ...transfer, updatedAt: now }
  return touch(state, now, {
    transfers: (state.transfers ?? []).map((item) => (item.id === updated.id ? updated : item)),
  })
}

/** 删除转账：只写墓碑，不物理移除，另一台设备上的旧副本不会把这一笔复活 */
export function deleteTransfer(state: TradeState, transferId: string, now: string): TradeState {
  return touch(state, now, {
    transfers: tombstone(state.transfers ?? [], (item) => item.id === transferId, now),
  })
}

export function addStock(state: TradeState, input: StockInput, now: string): TradeState {
  const stock: Stock = {
    ...input,
    id: createId(),
    createdAt: now,
    updatedAt: now,
  }
  return touch(state, now, { stocks: [...state.stocks, stock] })
}

export function updateStock(state: TradeState, stock: Stock, now: string): TradeState {
  return touch(state, now, {
    stocks: state.stocks.map((item) =>
      item.id === stock.id ? { ...stock, updatedAt: now } : item,
    ),
  })
}

export function deleteStock(state: TradeState, stockId: string, now: string): TradeState {
  const transactionIds = new Set(
    state.transactions
      .filter((item) => item.stockId === stockId && !item.deletedAt)
      .map((item) => item.id),
  )
  return touch(state, now, {
    stocks: tombstone(state.stocks, (item) => item.id === stockId, now),
    transactions: tombstone(state.transactions, (item) => transactionIds.has(item.id), now),
    tTrades: tombstone(
      state.tTrades,
      (item) =>
        transactionIds.has(item.buyTransactionId) || transactionIds.has(item.sellTransactionId),
      now,
    ),
  })
}

export function addTransaction(
  state: TradeState,
  input: TransactionInput,
  now: string,
): TradeState {
  const stock = state.stocks.find((item) => item.id === input.stockId)
  const trade: TransactionTrade = {
    ...input,
    id: createId(),
    createdAt: now,
    updatedAt: now,
    source: input.source ?? 'manual',
    dedupeKey: input.dedupeKey ?? dedupeKeyFor(stock, input),
  }
  return touch(state, now, { transactions: [...state.transactions, trade] })
}

export function updateTransaction(
  state: TradeState,
  trade: TransactionTrade,
  now: string,
): TradeState {
  const stock = state.stocks.find((item) => item.id === trade.stockId)
  const updated: TransactionTrade = {
    ...trade,
    updatedAt: now,
    dedupeKey: dedupeKeyFor(stock, trade),
  }
  return touch(state, now, {
    transactions: state.transactions.map((item) => (item.id === updated.id ? updated : item)),
  })
}

export function deleteTransaction(
  state: TradeState,
  transactionId: string,
  now: string,
): TradeState {
  return touch(state, now, {
    transactions: tombstone(state.transactions, (item) => item.id === transactionId, now),
    tTrades: tombstone(
      state.tTrades,
      (item) =>
        item.buyTransactionId === transactionId || item.sellTransactionId === transactionId,
      now,
    ),
  })
}

export function addTTrade(state: TradeState, input: TTradeInput, now: string): TradeState {
  const ttrade: TTrade = {
    ...input,
    id: createId(),
    createdAt: now,
    updatedAt: now,
  }
  return touch(state, now, { tTrades: [...state.tTrades, ttrade] })
}

export function deleteTTrade(state: TradeState, ttradeId: string, now: string): TradeState {
  return touch(state, now, {
    tTrades: tombstone(state.tTrades, (item) => item.id === ttradeId, now),
  })
}

export function deleteTTradesBySell(state: TradeState, sellId: string, now: string): TradeState {
  return touch(state, now, {
    tTrades: tombstone(state.tTrades, (item) => item.sellTransactionId === sellId, now),
  })
}

/**
 * 幂等键的唯一计算入口：股票键取 `stockDedupeKey`（代码优先、名称兜底）。
 * 股票不存在时退化为空键——这是数据本身有问题的信号，键仍然稳定可比。
 */
function dedupeKeyFor(
  stock: Stock | undefined,
  input: Pick<TransactionTrade, 'date' | 'type' | 'shares' | 'price' | 'commission' | 'dividend'>,
): string {
  return computeDedupeKey(stock ? stockDedupeKey(stock) : '', input)
}

/**
 * 入库前的结构性兜底校验：确认页应已挡住这些情况，这里再挡一次，
 * 避免一条脏数据把整批流水写坏。返回原因文字，合法则返回 null。
 */
function invalidDraftReason(draft: BatchTradeDraft): string | null {
  if (!draft.stockId && draft.stockName.trim() === '') return '股票名称为空'
  if (!isValidDateString(draft.date)) return '交易日期缺失或不合法'
  if (!Number.isFinite(draft.price) || draft.price < 0) return '价格不合法'
  if (!Number.isFinite(draft.commission) || draft.commission < 0) return '手续费不合法'
  if (!Number.isFinite(draft.shares)) return '股数不合法'
  if (draft.type === '股息') {
    if (draft.shares !== 0) return '股息行的股数必须为 0'
    if (!Number.isFinite(draft.dividend ?? NaN)) return '股息金额缺失'
    return null
  }
  if (draft.shares === 0) return '股数不能为 0'
  if (draft.type === '买入' && draft.shares < 0) return '买入的股数必须为正'
  if (draft.type === '卖出' && draft.shares > 0) return '卖出的股数必须为负'
  return null
}

interface ResolvedStock {
  stock: Stock
  /** 处理后的股票集合：新建或补代码时与入参不同 */
  stocks: Stock[]
  created: boolean
}

/**
 * 在账户内找股票：已指定 id 就用它，否则先按精确名称、再按归一名称复用。
 * 都找不到就新建一只——名称用归一后的值，避免把「XD」这类当日标记存进股票名。
 *
 * 纯函数：返回新的股票集合，不改入参数组。
 */
function resolveBatchStock(
  stocks: Stock[],
  accountId: string,
  draft: BatchTradeDraft,
  now: string,
): ResolvedStock | null {
  const live = stocks.filter((item) => item.accountId === accountId && !item.deletedAt)
  const code = (draft.stockCode ?? '').trim()

  const picked = draft.stockId
    ? live.find((item) => item.id === draft.stockId)
    : (live.find((item) => item.name === draft.stockName) ??
      live.find((item) => normalizeStockName(item.name) === normalizeStockName(draft.stockName)))
  if (picked) return fillCode(stocks, picked, code, now)
  if (draft.stockId) return null

  const name = normalizeStockName(draft.stockName)
  const created: Stock = {
    id: createId(),
    accountId,
    name: name === '' ? draft.stockName.trim() : name,
    code,
    createdAt: now,
    updatedAt: now,
  }
  return { stock: created, stocks: [...stocks, created], created: true }
}

/** 截图读到代码而库里这只股票没有代码时补上；读到空代码绝不覆盖已有代码 */
function fillCode(stocks: Stock[], stock: Stock, code: string, now: string): ResolvedStock {
  if (code === '' || stock.code.trim() !== '') return { stock, stocks, created: false }
  const filled: Stock = { ...stock, code, updatedAt: now }
  return {
    stock: filled,
    stocks: stocks.map((item) => (item.id === stock.id ? filled : item)),
    created: false,
  }
}

/**
 * 批量入库：把一批已确认的待确认笔一次写成流水。
 *
 * 三条不变量：
 * 1. 一次调用只产出**一份**新状态，不出现「写了一半」的中间态（写盘由调用方统一提交）；
 * 2. 同一只股票在本批内只建一条，账户内已有同名（含 XD/ST 等前缀）的直接复用；
 * 3. 与库内已有流水撞幂等键的笔跳过不入库，并回报下标与原因。
 *
 * 幂等键按 `stockDedupeKey` 生成（代码优先、归一名称兜底），与单笔新增同一套口径。
 * 已写墓碑的流水不参与判重：删掉再导入应当能重新入账。
 */
export function ingestBatch(
  state: TradeState,
  input: BatchIngestInput,
  now: string,
): BatchIngestResult {
  const batchId = input.batchId ?? createId()
  const account = state.accounts.find(
    (item) => item.id === input.accountId && !item.deletedAt,
  )
  if (!account) {
    throw new Error(`批量入库失败：账户 ${input.accountId} 不存在或已删除`)
  }

  let stocks = [...state.stocks]
  const transactions = [...state.transactions]
  // 判重只看**本账户**的活流水：同一只股票挂在两个账户下是两条独立记录，
  // 拿全库判重会把另一个账户里的同价同量成交误当成本次的重复。
  const accountStockIds = new Set(
    state.stocks.filter((item) => item.accountId === input.accountId).map((item) => item.id),
  )
  const seenKeys = new Set(
    transactions
      .filter((item) => !item.deletedAt && accountStockIds.has(item.stockId))
      .map((item) => item.dedupeKey),
  )
  /** 本批内首次出现该键的下标：用于把「截图重叠」与「库里已有」区分开 */
  const firstIndexByKey = new Map<string, number>()
  const inserted: TransactionTrade[] = []
  const createdStocks: Stock[] = []
  const skipped: BatchSkip[] = []

  input.trades.forEach((draft, index) => {
    const invalid = invalidDraftReason(draft)
    if (invalid !== null) {
      skipped.push({ index, reason: 'invalid', detail: invalid })
      return
    }

    const resolved = resolveBatchStock(stocks, input.accountId, draft, now)
    if (resolved === null) {
      skipped.push({ index, reason: 'invalid', detail: '指定的股票不在该账户内' })
      return
    }
    const stock = resolved.stock

    // 先判重、再落股票：撞键的笔跳过时不能留下一条零流水的空股票
    const dedupeKey = dedupeKeyFor(stock, draft)
    const firstIndex = firstIndexByKey.get(dedupeKey)
    if (firstIndex !== undefined) {
      skipped.push({ index, reason: 'merged', detail: `与本次第 ${firstIndex + 1} 笔重复，已合并` })
      return
    }
    if (seenKeys.has(dedupeKey)) {
      skipped.push({ index, reason: 'duplicate', detail: `${stock.name} 同一笔已在库中，疑似已导入` })
      return
    }
    firstIndexByKey.set(dedupeKey, index)
    seenKeys.add(dedupeKey)
    stocks = resolved.stocks
    if (resolved.created) createdStocks.push(stock)

    const trade: TransactionTrade = {
      id: createId(),
      createdAt: now,
      updatedAt: now,
      stockId: stock.id,
      date: draft.date,
      price: draft.price,
      shares: draft.shares,
      commission: draft.commission,
      type: draft.type,
      source: draft.source ?? 'ocr',
      dedupeKey,
      ...(draft.time ? { time: draft.time } : {}),
      ...(draft.dividend !== undefined ? { dividend: draft.dividend } : {}),
      ...(draft.note ? { note: draft.note } : {}),
      sourceRef: { ...draft.sourceRef, batchId },
    }
    inserted.push(trade)
    transactions.push(trade)
  })

  if (inserted.length === 0) {
    return { state, batchId, inserted, createdStocks, skipped }
  }

  return {
    state: touch(state, now, { stocks, transactions }),
    batchId,
    inserted,
    createdStocks,
    skipped,
  }
}
