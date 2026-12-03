import type { Db, SqlParam } from './types'
import type { CollectionChange, TradeChangeSet } from './diff'
import type { TradeState } from '../types'
import {
  ACCOUNT_COLUMNS,
  ACCOUNT_FEE_COLUMNS,
  STOCK_COLUMNS,
  TRANSACTION_COLUMNS,
  TRANSFER_COLUMNS,
  TTRADE_COLUMNS,
  accountFeeParams,
  accountParams,
  stockParams,
  transactionParams,
  transferParams,
  tTradeParams,
} from './mappers'

/**
 * 全量写入（影子库阶段）。
 *
 * 每条语句都是 `ON CONFLICT(id) DO UPDATE` 的幂等 upsert，而不是裸 INSERT：
 * 同一批数据重复执行的结果与执行一次完全相同，因此对重试、重复调用免疫。
 */

function buildUpsert(table: string, columns: readonly string[]): string {
  const placeholders = columns.map(() => '?').join(', ')
  const assignments = columns
    .filter((column) => column !== 'id')
    .map((column) => `${column} = excluded.${column}`)
    .join(', ')
  return `INSERT INTO ${table} (${columns.join(', ')}) VALUES (${placeholders}) ON CONFLICT(id) DO UPDATE SET ${assignments}`
}

export const UPSERT_ACCOUNT = buildUpsert('accounts', ACCOUNT_COLUMNS)
export const UPSERT_STOCK = buildUpsert('stocks', STOCK_COLUMNS)
export const UPSERT_TRANSACTION = buildUpsert('transactions', TRANSACTION_COLUMNS)
export const UPSERT_TTRADE = buildUpsert('t_trades', TTRADE_COLUMNS)
export const UPSERT_TRANSFER = buildUpsert('transfers', TRANSFER_COLUMNS)
export const UPSERT_ACCOUNT_FEE = buildUpsert('account_fees', ACCOUNT_FEE_COLUMNS)

export const UPSERT_META = `INSERT INTO meta (id, device_id, revision, updated_at) VALUES (1, ?, ?, ?)
ON CONFLICT(id) DO UPDATE SET
  device_id  = excluded.device_id,
  revision   = excluded.revision,
  updated_at = excluded.updated_at`

/**
 * 把变更集写进库：单事务，任一语句失败则整批回滚。
 *
 * 顺序是刻意的：
 * - 删除按 **子表 → 父表**（先清 `t_trades`、`transfers`、费率再清流水、股票、账户），否则外键会拦；
 * - 写入按 **父表 → 子表**（先账户再股票、流水、做T、转账、费率），新行的外键才找得到目标。
 */
export async function applyChangeSet(db: Db, change: TradeChangeSet): Promise<void> {
  // 关外键的原因与全量写入相同：库里可能残留历史孤儿行，被更新时外键会拒绝整批写入
  await withForeignKeysDisabled(db, () =>
    db.withTransactionAsync(async () => {
      await deleteMany(db, 't_trades', change.tTrades.deletes)
      await deleteMany(db, 'transfers', change.transfers.deletes)
      await deleteMany(db, 'account_fees', change.feeConfigs.deletes)
      await deleteMany(db, 'transactions', change.transactions.deletes)
      await deleteMany(db, 'stocks', change.stocks.deletes)
      await deleteMany(db, 'accounts', change.accounts.deletes)

      await upsertAll(db, UPSERT_ACCOUNT, accountParams, change.accounts)
      await upsertAll(db, UPSERT_STOCK, stockParams, change.stocks)
      await upsertAll(db, UPSERT_TRANSACTION, transactionParams, change.transactions)
      await upsertAll(db, UPSERT_TTRADE, tTradeParams, change.tTrades)
      await upsertAll(db, UPSERT_TRANSFER, transferParams, change.transfers)
      await upsertAll(db, UPSERT_ACCOUNT_FEE, accountFeeParams, change.feeConfigs)

      if (change.meta) {
        await db.runAsync(UPSERT_META, [
          change.meta.deviceId,
          change.meta.revision,
          change.meta.updatedAt,
        ])
      }
    }),
  )
}

type SqlTable =
  | 'accounts'
  | 'stocks'
  | 'transactions'
  | 't_trades'
  | 'transfers'
  | 'account_fees'

async function deleteMany(db: Db, table: SqlTable, ids: string[]): Promise<void> {
  for (const id of ids) {
    await db.runAsync(`DELETE FROM ${table} WHERE id = ?`, [id])
  }
}

/**
 * 新增与修改都走同一条 upsert。
 *
 * 为什么修改不用裸 `UPDATE`：`UPDATE ... WHERE id = ?` 在行不存在时会静默成功（0 行受影响），
 * 变更就此丢失且没有任何信号。upsert 遇到缺行会补上，等于自带自愈。
 * `inserts` / `updates` 的区分因此只用于「变更集是否算得对」的验证，不影响落库语句。
 */
async function upsertAll<T>(
  db: Db,
  upsertSql: string,
  toParams: (item: T) => SqlParam[],
  change: CollectionChange<T>,
): Promise<void> {
  for (const item of [...change.inserts, ...change.updates]) {
    await db.runAsync(upsertSql, toParams(item))
  }
}

/** 按外键依赖顺序写入；调用方负责开事务 */
async function writeAll(db: Db, state: TradeState): Promise<void> {
  for (const account of state.accounts) {
    await db.runAsync(UPSERT_ACCOUNT, accountParams(account))
  }
  for (const stock of state.stocks) {
    await db.runAsync(UPSERT_STOCK, stockParams(stock))
  }
  for (const trade of state.transactions) {
    await db.runAsync(UPSERT_TRANSACTION, transactionParams(trade))
  }
  for (const tTrade of state.tTrades) {
    await db.runAsync(UPSERT_TTRADE, tTradeParams(tTrade))
  }
  for (const transfer of state.transfers ?? []) {
    await db.runAsync(UPSERT_TRANSFER, transferParams(transfer))
  }
  for (const fee of state.feeConfigs ?? []) {
    await db.runAsync(UPSERT_ACCOUNT_FEE, accountFeeParams(fee))
  }
  await db.runAsync(UPSERT_META, [state.deviceId, state.revision, state.updatedAt] as SqlParam[])
  await pruneMissing(db, state)
}

/**
 * 删除库里存在但 state 里已经没有的行。
 *
 * 墓碑机制下业务删除只是写 `deletedAt`，不会让实体消失；但 `replaceState`
 * （同步下载后整体替换）会让整批实体凭空少掉。不做清理的话这些行会留在库里，
 * 下次读库又被读回来——「库是真相源」就不成立了。
 *
 * 子表先于父表删除，避免外键报错。
 */
async function pruneMissing(db: Db, state: TradeState): Promise<void> {
  const plan: [string, Set<string>][] = [
    ['t_trades', new Set(state.tTrades.map((item) => item.id))],
    ['transfers', new Set((state.transfers ?? []).map((item) => item.id))],
    ['account_fees', new Set((state.feeConfigs ?? []).map((item) => item.id))],
    ['transactions', new Set(state.transactions.map((item) => item.id))],
    ['stocks', new Set(state.stocks.map((item) => item.id))],
    ['accounts', new Set(state.accounts.map((item) => item.id))],
  ]
  for (const [table, keep] of plan) {
    const rows = await db.getAllAsync<{ id: string }>(`SELECT id FROM ${table}`)
    for (const row of rows) {
      if (!keep.has(row.id)) await db.runAsync(`DELETE FROM ${table} WHERE id = ?`, [row.id])
    }
  }
}

/**
 * 关外键执行一段写入，结束后恢复。
 *
 * 为什么全量写入必须关外键（两个原因叠加）：
 * 1. 历史数据可能有孤儿行（`stocks.account_id` 指向已不存在的账户），导入时放行是「不阻塞
 *    用户升级」的前提。
 * 2. SQLite 对 `ON CONFLICT(id) DO UPDATE` **即使外键列的值没变也会重新校验外键**——
 *    意味着只要库里有一行孤儿，之后每一次全量重写都会失败（已实测复现）。
 *
 * 代价是写入路径失去外键兜底，改由导入时的 `countOrphans` 做数据质量报告。
 * ticket 03 把写入改成增量后，未被改动的孤儿行不再进 UPDATE，届时可以恢复强制。
 */
async function withForeignKeysDisabled(db: Db, work: () => Promise<void>): Promise<void> {
  await db.execAsync('PRAGMA foreign_keys = OFF')
  try {
    await work()
  } finally {
    await db.execAsync('PRAGMA foreign_keys = ON')
  }
}

/** 写入入口：单事务内把整份 state 覆盖进库。任一语句失败则整批回滚 */
export async function writeTradeState(db: Db, state: TradeState): Promise<void> {
  await withForeignKeysDisabled(db, () => db.withTransactionAsync(() => writeAll(db, state)))
}

export interface OrphanSummary {
  /** `stocks.account_id` 指向不存在的账户 */
  stocks: number
  /** `transactions.stock_id` 指向不存在的股票 */
  transactions: number
  /** `t_trades` 任一端指向不存在的交易 */
  tTrades: number
  /** `transfers.account_id` 指向不存在的账户 */
  transfers: number
}

const ORPHAN_QUERIES: [keyof OrphanSummary, string][] = [
  ['stocks', 'SELECT COUNT(*) AS n FROM stocks WHERE account_id NOT IN (SELECT id FROM accounts)'],
  [
    'transactions',
    'SELECT COUNT(*) AS n FROM transactions WHERE stock_id NOT IN (SELECT id FROM stocks)',
  ],
  [
    'tTrades',
    `SELECT COUNT(*) AS n FROM t_trades
     WHERE buy_transaction_id NOT IN (SELECT id FROM transactions)
        OR sell_transaction_id NOT IN (SELECT id FROM transactions)`,
  ],
  [
    'transfers',
    'SELECT COUNT(*) AS n FROM transfers WHERE account_id NOT IN (SELECT id FROM accounts)',
  ],
]

/**
 * 统计悬空外键。历史数据可能有孤儿行（某只股票的账户已不存在），
 * 这类数据不该让用户升不上来——导入时关外键放行，事后报数。
 */
export async function countOrphans(db: Db): Promise<OrphanSummary> {
  const summary: OrphanSummary = { stocks: 0, transactions: 0, tTrades: 0, transfers: 0 }
  for (const [key, sql] of ORPHAN_QUERIES) {
    const rows = await db.getAllAsync<{ n: number }>(sql)
    summary[key] = rows[0]?.n ?? 0
  }
  return summary
}

/**
 * 首次导入：关外键 → 单事务全量写入 → 恢复外键 → 报孤儿数。
 *
 * `PRAGMA foreign_keys` 在事务内无效，所以必须在事务外切换；
 * 回滚时也要恢复，故由 `withForeignKeysDisabled` 用 `finally` 保证。
 */
export async function importFullState(db: Db, state: TradeState): Promise<OrphanSummary> {
  await withForeignKeysDisabled(db, () => db.withTransactionAsync(() => writeAll(db, state)))
  return countOrphans(db)
}

/**
 * 库为空时才导入。判据是 `meta` 行是否存在——与旧 JSON 是否存在无关，
 * 这样用户清空业务数据后不会触发重复导入。
 *
 * @returns 实际导入时返回孤儿统计；已迁移过则返回 `null`
 */
export async function importIfEmpty(
  db: Db,
  state: TradeState,
): Promise<OrphanSummary | null> {
  const rows = await db.getAllAsync<{ n: number }>('SELECT COUNT(*) AS n FROM meta')
  if ((rows[0]?.n ?? 0) > 0) return null
  return importFullState(db, state)
}
