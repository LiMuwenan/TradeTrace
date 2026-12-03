import type { TradeState } from '../types'
import {
  accountFeeFromRow,
  accountFromRow,
  stockFromRow,
  transferFromRow,
  tTradeFromRow,
  transactionFromRow,
} from './mappers'
import type { Row } from './mappers'
import type { Db } from './types'

/** `meta` 表里与同步、增量演进相关的元数据 */
export interface StoredMeta {
  deviceId: string
  revision: number
  updatedAt: string
}

export async function readStoredMeta(db: Db): Promise<StoredMeta | null> {
  const rows = await db.getAllAsync<{ device_id: string; revision: number; updated_at: string }>(
    'SELECT device_id, revision, updated_at FROM meta WHERE id = 1',
  )
  const row = rows[0]
  if (!row) return null
  return { deviceId: row.device_id, revision: row.revision, updatedAt: row.updated_at }
}

/**
 * 五张表组装回 `TradeState`；`meta` 不存在时返回 `null`（表示还没迁移过）。
 *
 * `ORDER BY rowid` 是刻意的：写入按数组顺序插入，upsert 不改变既有行的 rowid，
 * 所以 rowid 顺序还原出来的就是原来的数组顺序。账户/股票页面的展示顺序依赖它。
 *
 * `schemaVersion` 固定为 2 是**数据模型**版本（v1 数字 ID → v2 UUID），与
 * `PRAGMA user_version` 的**表结构**版本是两个东西，不要混用。
 */
export async function readTradeState(db: Db): Promise<TradeState | null> {
  const meta = await readStoredMeta(db)
  if (!meta) return null

  const accounts = await db.getAllAsync<Row>('SELECT * FROM accounts ORDER BY rowid')
  const stocks = await db.getAllAsync<Row>('SELECT * FROM stocks ORDER BY rowid')
  const transactions = await db.getAllAsync<Row>('SELECT * FROM transactions ORDER BY rowid')
  const tTrades = await db.getAllAsync<Row>('SELECT * FROM t_trades ORDER BY rowid')
  const transfers = await db.getAllAsync<Row>('SELECT * FROM transfers ORDER BY rowid')
  const feeConfigs = await db.getAllAsync<Row>('SELECT * FROM account_fees ORDER BY rowid')

  return {
    schemaVersion: 2,
    deviceId: meta.deviceId,
    revision: meta.revision,
    updatedAt: meta.updatedAt,
    accounts: accounts.map(accountFromRow),
    stocks: stocks.map(stockFromRow),
    transactions: transactions.map(transactionFromRow),
    tTrades: tTrades.map(tTradeFromRow),
    transfers: transfers.map(transferFromRow),
    feeConfigs: feeConfigs.map(accountFeeFromRow),
  }
}
