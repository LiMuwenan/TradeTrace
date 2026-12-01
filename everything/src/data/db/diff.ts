import type { Account, Stock, TradeState, TransactionTrade, TTrade } from '../types'

/**
 * 前后两份 `TradeState` 求差，产出「要写哪些行」。
 *
 * 之所以能便宜：`state.ts` 的更新全部走不可变路径（`[...arr]`、`.map(item => match ? {...item} : item)`），
 * 因此
 * - 没被改动的**集合**是同一个数组引用 → 整张表直接跳过；
 * - 集合里没被改动的**实体**是同一个对象引用 → 连字段比较都省掉。
 *
 * 成本因此落在「变更条数」上，而不是「数据总量」上。
 */

export type TableName = 'accounts' | 'stocks' | 'transactions' | 'tTrades'

export interface CollectionChange<T> {
  inserts: T[]
  updates: T[]
  /** state 里已经不存在的 id（墓碑机制下通常为空，只有 `replaceState` 整体替换时才会出现） */
  deletes: string[]
}

export interface TradeChangeSet {
  meta: { deviceId: string; revision: number; updatedAt: string } | null
  accounts: CollectionChange<Account>
  stocks: CollectionChange<Stock>
  transactions: CollectionChange<TransactionTrade>
  tTrades: CollectionChange<TTrade>
}

/** 逐字段比较时看哪些键。新增字段必须补进来，否则该字段的修改会被静默漏掉 */
const ACCOUNT_FIELDS = ['id', 'name', 'createdAt', 'updatedAt', 'deletedAt', 'legacyId'] as const
const STOCK_FIELDS = [
  'id',
  'accountId',
  'name',
  'code',
  'createdAt',
  'updatedAt',
  'deletedAt',
  'legacyId',
] as const
const TRANSACTION_FIELDS = [
  'id',
  'stockId',
  'date',
  'time',
  'price',
  'shares',
  'commission',
  'type',
  'dividend',
  'source',
  'sourceRef',
  'dedupeKey',
  'expectedRange',
  'expectedBuyLow',
  'expectedBuyHigh',
  'expectedSellLow',
  'expectedSellHigh',
  'note',
  'createdAt',
  'updatedAt',
  'deletedAt',
  'legacyId',
] as const
const TTRADE_FIELDS = [
  'id',
  'buyTransactionId',
  'sellTransactionId',
  'shares',
  'createdAt',
  'updatedAt',
  'deletedAt',
  'legacyId',
] as const

/** 去掉值为 `undefined` 的键，让 `{ note: undefined }` 与 `{}` 判等 */
function definedKeys(value: object): string[] {
  return Object.keys(value).filter(
    (key) => (value as Record<string, unknown>)[key] !== undefined,
  )
}

/**
 * 结构化判等。`sourceRef` 是对象，不能用 `===`；同时要让 `undefined` 与「键不存在」等价，
 * 否则映射层的 NULL↔undefined 往返会制造假变更。
 */
function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  const keysA = definedKeys(a)
  const keysB = definedKeys(b)
  if (keysA.length !== keysB.length) return false
  return keysA.every((key) =>
    sameValue(
      (a as Record<string, unknown>)[key],
      (b as Record<string, unknown>)[key],
    ),
  )
}

function sameFields(
  before: Record<string, unknown>,
  after: Record<string, unknown>,
  fields: readonly string[],
): boolean {
  return fields.every((field) => sameValue(before[field], after[field]))
}

function diffCollection<T extends { id: string }>(
  prev: T[],
  next: T[],
  fields: readonly string[],
): CollectionChange<T> {
  const change: CollectionChange<T> = { inserts: [], updates: [], deletes: [] }

  // 引用相等 = 集合没被替换过，连遍历都不必
  if (prev === next) return change

  const beforeById = new Map(prev.map((item) => [item.id, item]))
  const keptIds = new Set<string>()

  for (const item of next) {
    const before = beforeById.get(item.id)
    if (before === item) {
      // 同一个对象引用 → 未改动
      keptIds.add(item.id)
      continue
    }
    if (!before) {
      change.inserts.push(item)
    } else if (!sameFields(before, item, fields)) {
      change.updates.push(item)
    }
    keptIds.add(item.id)
  }

  for (const item of prev) {
    if (!keptIds.has(item.id)) change.deletes.push(item.id)
  }
  return change
}

function sameMeta(prev: TradeState, next: TradeState): boolean {
  return (
    prev.deviceId === next.deviceId &&
    prev.revision === next.revision &&
    prev.updatedAt === next.updatedAt
  )
}

export function diffState(prev: TradeState, next: TradeState): TradeChangeSet {
  return {
    meta: sameMeta(prev, next)
      ? null
      : { deviceId: next.deviceId, revision: next.revision, updatedAt: next.updatedAt },
    accounts: diffCollection(prev.accounts, next.accounts, ACCOUNT_FIELDS),
    stocks: diffCollection(prev.stocks, next.stocks, STOCK_FIELDS),
    transactions: diffCollection(prev.transactions, next.transactions, TRANSACTION_FIELDS),
    tTrades: diffCollection(prev.tTrades, next.tTrades, TTRADE_FIELDS),
  }
}

export function isNoopChange(change: TradeChangeSet): boolean {
  const collections = [change.accounts, change.stocks, change.transactions, change.tTrades]
  return (
    change.meta === null &&
    collections.every(
      (item) => item.inserts.length === 0 && item.updates.length === 0 && item.deletes.length === 0,
    )
  )
}
