import * as SQLite from 'expo-sqlite'

import { ensureSchema } from './schema'
import type { Db, SqlParam } from './types'

/**
 * 生产环境的 `Db` 实现（`expo-sqlite`）。
 *
 * 本文件是唯一直接依赖原生模块的存储文件，测试不得 import 它——
 * 单测走 `node-adapter.ts`。这种隔离是 `Db` 接口存在的全部理由。
 */

const DATABASE_NAME = 'tradetrace.db'

let opening: Promise<Db> | null = null
/** 当前打开的连接与其磁盘路径。`null` 表示还没打开或已关闭 */
let handle: { database: SQLite.SQLiteDatabase; path: string } | null = null

/** 进程内单例：同一时刻只应有一个写连接，避免 `database is locked` */
export function getDatabase(): Promise<Db> {
  if (!opening) {
    opening = openDatabase().catch((error: unknown) => {
      opening = null // 打开失败允许下次重试，否则整个进程都卡在 rejected promise 上
      throw error
    })
  }
  return opening
}

async function openDatabase(): Promise<Db> {
  const database = await SQLite.openDatabaseAsync(DATABASE_NAME)
  handle = { database, path: database.databasePath }

  // 不启用 WAL：单文件即完整真相，上传备份不需要先 checkpoint
  await database.execAsync('PRAGMA journal_mode = DELETE')
  await database.execAsync('PRAGMA foreign_keys = ON')

  const db: Db = {
    execAsync: (sql) => database.execAsync(sql),
    runAsync: async (sql, params = []) => {
      await database.runAsync(sql, params)
    },
    getAllAsync: <T>(sql: string, params: SqlParam[] = []) => database.getAllAsync<T>(sql, params),
    withTransactionAsync: (work) => database.withTransactionAsync(work),
  }

  await ensureSchema(db)
  return db
}

/** 库文件在磁盘上的绝对路径；未打开时返回 `null`（同步上传备份要用） */
export function getDatabasePath(): string | null {
  return handle?.path ?? null
}

/**
 * 关闭连接并清空单例。
 *
 * 只在「整个库文件要被替换」时用（同步下载）。关闭前必须确保写队列已排空，
 * 否则未落盘的事务会随连接一起消失。
 */
export async function closeDatabase(): Promise<void> {
  const current = handle
  handle = null
  opening = null
  if (!current) return
  try {
    await current.database.closeAsync()
  } catch (error) {
    console.warn('[TradeTrace] 关闭数据库失败', error)
  }
}
