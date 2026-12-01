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
