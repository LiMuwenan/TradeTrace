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
/** 当前打开的连接。`null` 表示还没打开或已关闭 */
let handle: { database: SQLite.SQLiteDatabase } | null = null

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
  handle = { database }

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

/**
 * 当前连接的原生句柄。
 *
 * 普通读写一律走 `Db` 接口；只有「整库」级别的操作（序列化、备份）才需要句柄，
 * 因为这两件事在 SQL 层面无法表达。
 */
export async function getRawDatabase(): Promise<SQLite.SQLiteDatabase> {
  await getDatabase()
  if (!handle) throw new Error('数据库尚未就绪')
  return handle.database
}

/**
 * 把整个库序列化成字节，用作上传内容。
 *
 * 这是同步链路唯一取「完整库」的方式：读盘文件要过 expo-file-system 的权限，
 * 而 Expo Go 里 SQLite 库在宿主的沙盒中、文件 API 访问不到（`missing read permission`）。
 * 走 SQLite 自己的 serialize 不涉及任何文件权限。
 */
export async function serializeDatabase(): Promise<Uint8Array> {
  const database = await getRawDatabase()
  return database.serializeAsync()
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
  // 关不掉就把错误抛出去：调用方接下来要删库文件，连接还开着时删会留下一份坏库
  await current.database.closeAsync()
}
