import type { SqlParam } from './types'
import type {
  Account,
  AccountFeeConfig,
  EntityMeta,
  SourceRef,
  Stock,
  TransactionTrade,
  Transfer,
  TTrade,
} from '../types'

/**
 * 行 ↔ 实体的双向映射。
 *
 * 两条固定规则，任何一侧破坏都会导致「读回来和写进去不一样」：
 * - SQLite 只有 `NULL`，TS 只有 `undefined`。读：`NULL` → `undefined`；写：`undefined` → `NULL`。
 *   用 `null` 混进来会让往返比较产生假差异。
 * - 列名 `snake_case`，字段 `camelCase`，映射手写不反射——类型安全且改动可见。
 */

export type Row = Record<string, unknown>

export const ACCOUNT_COLUMNS = [
  'id',
  'name',
  'created_at',
  'updated_at',
  'deleted_at',
  'legacy_id',
] as const

export const STOCK_COLUMNS = [
  'id',
  'account_id',
  'name',
  'code',
  'created_at',
  'updated_at',
  'deleted_at',
  'legacy_id',
] as const

export const TRANSACTION_COLUMNS = [
  'id',
  'stock_id',
  'date',
  'time',
  'price',
  'shares',
  'commission',
  'type',
  'dividend',
  'source',
  'source_ref',
  'dedupe_key',
  'expected_range',
  'expected_buy_low',
  'expected_buy_high',
  'expected_sell_low',
  'expected_sell_high',
  'note',
  'created_at',
  'updated_at',
  'deleted_at',
  'legacy_id',
] as const

export const TTRADE_COLUMNS = [
  'id',
  'buy_transaction_id',
  'sell_transaction_id',
  'shares',
  'created_at',
  'updated_at',
  'deleted_at',
  'legacy_id',
] as const

export const ACCOUNT_FEE_COLUMNS = [
  'id',
  'account_id',
  'commission_includes_reg_fee',
  'buy_commission_bp',
  'buy_min_commission',
  'buy_transfer_fee',
  'sell_commission_bp',
  'sell_min_commission',
  'sell_transfer_fee',
  'sell_stamp_duty',
  'created_at',
  'updated_at',
  'deleted_at',
  'legacy_id',
] as const

export const TRANSFER_COLUMNS = [
  'id',
  'account_id',
  'direction',
  'amount',
  'date',
  'note',
  'created_at',
  'updated_at',
  'deleted_at',
  'legacy_id',
] as const

/** 必填文本：库里是 NOT NULL，读到 null 说明数据被外部改坏了，报错而不是兜成空串 */
function requiredText(value: unknown, column: string): string {
  if (typeof value !== 'string') throw new Error(`列 ${column} 缺失或不是文本：${String(value)}`)
  return value
}

/** 可选文本：`NULL` → `undefined` */
function optionalText(value: unknown): string | undefined {
  return typeof value === 'string' ? value : undefined
}

/** 类型与来源是有取值域的枚举，读回时校验而不是直接断言——脏数据宁可报错也不要污染统计 */
function parseKind(value: unknown): TransactionTrade['type'] {
  if (value === '买入' || value === '卖出' || value === '股息') return value
  throw new Error(`列 type 取值非法：${String(value)}`)
}

function parseSource(value: unknown): TransactionTrade['source'] {
  if (value === 'manual' || value === 'ocr' || value === 'import') return value
  throw new Error(`列 source 取值非法：${String(value)}`)
}

function parseDirection(value: unknown): Transfer['direction'] {
  if (value === 'in' || value === 'out') return value
  throw new Error(`列 direction 取值非法：${String(value)}`)
}

function requiredNumber(value: unknown, column: string): number {
  // 注意 `Number(null)` 是 0、`Number('')` 也是 0——不显式拦下来会静默把脏数据变成 0
  if (value === null || value === undefined || value === '') {
    throw new Error(`列 ${column} 缺失，无法转换为数值`)
  }
  const parsed = typeof value === 'number' ? value : Number(value)
  if (!Number.isFinite(parsed)) throw new Error(`列 ${column} 不是有效数值：${String(value)}`)
  return parsed
}

/** 可选数值：`NULL` → `undefined` */
function optionalNumber(value: unknown, column: string): number | undefined {
  if (value === null || value === undefined) return undefined
  return requiredNumber(value, column)
}

/** 可选整数：`NULL` → `undefined` */
function optionalInteger(value: unknown): number | undefined {
  if (value === null || value === undefined) return undefined
  const parsed = Number(value)
  return Number.isInteger(parsed) ? parsed : undefined
}

/** 可选写入值：`undefined` → `NULL` */
function textOrNull(value: string | undefined): SqlParam {
  return value === undefined ? null : value
}

function numberOrNull(value: number | undefined): SqlParam {
  return value === undefined ? null : value
}

/** 布尔落库为 0/1：SQLite 没有布尔类型，CHECK 约束替我们把取值域钉住 */
function flag(value: boolean): SqlParam {
  return value ? 1 : 0
}

/**
 * 0/1 → 布尔。读到别的值说明数据被外部改坏了，报错而不是猜一个真假——
 * 费率的开关猜错会直接算错钱。
 */
function requiredFlag(value: unknown, column: string): boolean {
  if (value === 1 || value === true) return true
  if (value === 0 || value === false) return false
  throw new Error(`列 ${column} 不是布尔标志：${String(value)}`)
}

/** OCR 溯源信息存 JSON 文本列：只回填展示、不参与查询，拆列没有收益 */
function sourceRefToJson(value: SourceRef | undefined): SqlParam {
  return value === undefined ? null : JSON.stringify(value)
}

function sourceRefFromJson(value: unknown): SourceRef | undefined {
  const text = optionalText(value)
  if (!text) return undefined
  try {
    const parsed: unknown = JSON.parse(text)
    if (typeof parsed !== 'object' || parsed === null) return undefined
    const record = parsed as Partial<Record<keyof SourceRef, unknown>>
    if (typeof record.imageHash !== 'string' || typeof record.templateId !== 'string') {
      return undefined
    }
    const ref: SourceRef = { imageHash: record.imageHash, templateId: record.templateId }
    if (typeof record.lineNo === 'number') ref.lineNo = record.lineNo
    if (typeof record.batchId === 'string') ref.batchId = record.batchId
    return ref
  } catch {
    // 溯源信息坏了不该让整条流水读不出来，降级为「无溯源信息」
    return undefined
  }
}

/** 各类实体的公共尾部字段，统一在这里收口，避免每张表抄一遍 */
function applyOptionalFields<T extends EntityMeta>(row: Row, entity: T): T {
  const deletedAt = optionalText(row.deleted_at)
  if (deletedAt !== undefined) entity.deletedAt = deletedAt
  const legacyId = optionalInteger(row.legacy_id)
  if (legacyId !== undefined) entity.legacyId = legacyId
  return entity
}

export function accountParams(account: Account): SqlParam[] {
  return [
    account.id,
    account.name,
    account.createdAt,
    account.updatedAt,
    textOrNull(account.deletedAt),
    numberOrNull(account.legacyId),
  ]
}

export function accountFromRow(row: Row): Account {
  const account: Account = {
    id: requiredText(row.id, 'id'),
    name: requiredText(row.name, 'name'),
    createdAt: requiredText(row.created_at, 'created_at'),
    updatedAt: requiredText(row.updated_at, 'updated_at'),
  }
  return applyOptionalFields(row, account)
}

export function stockParams(stock: Stock): SqlParam[] {
  return [
    stock.id,
    stock.accountId,
    stock.name,
    stock.code,
    stock.createdAt,
    stock.updatedAt,
    textOrNull(stock.deletedAt),
    numberOrNull(stock.legacyId),
  ]
}

export function stockFromRow(row: Row): Stock {
  const stock: Stock = {
    id: requiredText(row.id, 'id'),
    accountId: requiredText(row.account_id, 'account_id'),
    name: requiredText(row.name, 'name'),
    code: requiredText(row.code, 'code'),
    createdAt: requiredText(row.created_at, 'created_at'),
    updatedAt: requiredText(row.updated_at, 'updated_at'),
  }
  return applyOptionalFields(row, stock)
}

export function transactionParams(trade: TransactionTrade): SqlParam[] {
  return [
    trade.id,
    trade.stockId,
    trade.date,
    textOrNull(trade.time),
    trade.price,
    trade.shares,
    trade.commission,
    trade.type,
    numberOrNull(trade.dividend),
    trade.source,
    sourceRefToJson(trade.sourceRef),
    trade.dedupeKey,
    textOrNull(trade.expectedRange),
    numberOrNull(trade.expectedBuyLow),
    numberOrNull(trade.expectedBuyHigh),
    numberOrNull(trade.expectedSellLow),
    numberOrNull(trade.expectedSellHigh),
    textOrNull(trade.note),
    trade.createdAt,
    trade.updatedAt,
    textOrNull(trade.deletedAt),
    numberOrNull(trade.legacyId),
  ]
}

export function transactionFromRow(row: Row): TransactionTrade {
  const trade: TransactionTrade = {
    id: requiredText(row.id, 'id'),
    stockId: requiredText(row.stock_id, 'stock_id'),
    date: requiredText(row.date, 'date'),
    price: requiredNumber(row.price, 'price'),
    shares: requiredNumber(row.shares, 'shares'),
    commission: requiredNumber(row.commission, 'commission'),
    type: parseKind(row.type),
    source: parseSource(row.source),
    dedupeKey: requiredText(row.dedupe_key, 'dedupe_key'),
    createdAt: requiredText(row.created_at, 'created_at'),
    updatedAt: requiredText(row.updated_at, 'updated_at'),
  }
  const time = optionalText(row.time)
  if (time !== undefined) trade.time = time
  const dividend = optionalNumber(row.dividend, 'dividend')
  if (dividend !== undefined) trade.dividend = dividend
  const sourceRef = sourceRefFromJson(row.source_ref)
  if (sourceRef !== undefined) trade.sourceRef = sourceRef
  const expectedRange = optionalText(row.expected_range)
  if (expectedRange !== undefined) trade.expectedRange = expectedRange
  const expectedBuyLow = optionalNumber(row.expected_buy_low, 'expected_buy_low')
  if (expectedBuyLow !== undefined) trade.expectedBuyLow = expectedBuyLow
  const expectedBuyHigh = optionalNumber(row.expected_buy_high, 'expected_buy_high')
  if (expectedBuyHigh !== undefined) trade.expectedBuyHigh = expectedBuyHigh
  const expectedSellLow = optionalNumber(row.expected_sell_low, 'expected_sell_low')
  if (expectedSellLow !== undefined) trade.expectedSellLow = expectedSellLow
  const expectedSellHigh = optionalNumber(row.expected_sell_high, 'expected_sell_high')
  if (expectedSellHigh !== undefined) trade.expectedSellHigh = expectedSellHigh
  const note = optionalText(row.note)
  if (note !== undefined) trade.note = note
  return applyOptionalFields(row, trade)
}

export function tTradeParams(tTrade: TTrade): SqlParam[] {
  return [
    tTrade.id,
    tTrade.buyTransactionId,
    tTrade.sellTransactionId,
    tTrade.shares,
    tTrade.createdAt,
    tTrade.updatedAt,
    textOrNull(tTrade.deletedAt),
    numberOrNull(tTrade.legacyId),
  ]
}

export function tTradeFromRow(row: Row): TTrade {
  const tTrade: TTrade = {
    id: requiredText(row.id, 'id'),
    buyTransactionId: requiredText(row.buy_transaction_id, 'buy_transaction_id'),
    sellTransactionId: requiredText(row.sell_transaction_id, 'sell_transaction_id'),
    shares: requiredNumber(row.shares, 'shares'),
    createdAt: requiredText(row.created_at, 'created_at'),
    updatedAt: requiredText(row.updated_at, 'updated_at'),
  }
  return applyOptionalFields(row, tTrade)
}

export function accountFeeParams(fee: AccountFeeConfig): SqlParam[] {
  return [
    fee.id,
    fee.accountId,
    flag(fee.commissionIncludesRegFee),
    fee.buy.commissionRateBp,
    fee.buy.minCommission,
    flag(fee.buy.transferFee),
    fee.sell.commissionRateBp,
    fee.sell.minCommission,
    flag(fee.sell.transferFee),
    flag(fee.sell.stampDuty),
    fee.createdAt,
    fee.updatedAt,
    textOrNull(fee.deletedAt),
    numberOrNull(fee.legacyId),
  ]
}

export function accountFeeFromRow(row: Row): AccountFeeConfig {
  const fee: AccountFeeConfig = {
    id: requiredText(row.id, 'id'),
    accountId: requiredText(row.account_id, 'account_id'),
    commissionIncludesRegFee: requiredFlag(
      row.commission_includes_reg_fee,
      'commission_includes_reg_fee',
    ),
    buy: {
      commissionRateBp: requiredNumber(row.buy_commission_bp, 'buy_commission_bp'),
      minCommission: requiredNumber(row.buy_min_commission, 'buy_min_commission'),
      transferFee: requiredFlag(row.buy_transfer_fee, 'buy_transfer_fee'),
    },
    sell: {
      commissionRateBp: requiredNumber(row.sell_commission_bp, 'sell_commission_bp'),
      minCommission: requiredNumber(row.sell_min_commission, 'sell_min_commission'),
      transferFee: requiredFlag(row.sell_transfer_fee, 'sell_transfer_fee'),
      stampDuty: requiredFlag(row.sell_stamp_duty, 'sell_stamp_duty'),
    },
    createdAt: requiredText(row.created_at, 'created_at'),
    updatedAt: requiredText(row.updated_at, 'updated_at'),
  }
  return applyOptionalFields(row, fee)
}

export function transferParams(transfer: Transfer): SqlParam[] {
  return [
    transfer.id,
    transfer.accountId,
    transfer.direction,
    transfer.amount,
    transfer.date,
    textOrNull(transfer.note),
    transfer.createdAt,
    transfer.updatedAt,
    textOrNull(transfer.deletedAt),
    numberOrNull(transfer.legacyId),
  ]
}

export function transferFromRow(row: Row): Transfer {
  const transfer: Transfer = {
    id: requiredText(row.id, 'id'),
    accountId: requiredText(row.account_id, 'account_id'),
    direction: parseDirection(row.direction),
    amount: requiredNumber(row.amount, 'amount'),
    date: requiredText(row.date, 'date'),
    createdAt: requiredText(row.created_at, 'created_at'),
    updatedAt: requiredText(row.updated_at, 'updated_at'),
  }
  const note = optionalText(row.note)
  if (note !== undefined) transfer.note = note
  return applyOptionalFields(row, transfer)
}
