import { openNodeDatabase } from './node-adapter'
import { ensureSchema } from './schema'
import type { Db } from './types'

/** 存储层单测共用的开库与查询工具。**仅供 `*.test.ts` 引用。** */

export type TestDb = ReturnType<typeof openNodeDatabase>

/** 表名收窄成联合类型，避免把任意字符串拼进 SQL */
export type TestTable =
  | 'meta'
  | 'accounts'
  | 'stocks'
  | 'transactions'
  | 't_trades'
  | 'transfers'
  | 'account_fees'

/**
 * 开一个内存库并建表——与生产一致：`getDatabase()` 打开后第一件事就是 `ensureSchema`。
 */
export async function freshDb(): Promise<TestDb> {
  const db = openNodeDatabase()
  await ensureSchema(db)
  return db
}

export async function countRows(db: Db, table: TestTable): Promise<number> {
  const rows = await db.getAllAsync<{ n: number }>(`SELECT COUNT(*) AS n FROM ${table}`)
  return rows[0]?.n ?? 0
}

export async function readUserVersion(db: Db): Promise<number> {
  const rows = await db.getAllAsync<{ user_version: number }>('PRAGMA user_version')
  return rows[0]?.user_version ?? 0
}
