import { createId } from './ids'
import { computeDedupeKey } from './types'
import type {
  Account,
  AccountFeeConfig,
  AccountFeeInput,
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
    dedupeKey: input.dedupeKey ?? computeDedupeKey(stock?.code ?? '', input),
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
    dedupeKey: computeDedupeKey(stock?.code ?? '', trade),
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
