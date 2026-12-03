import type { LoadStateResult } from '../repository'
import { loadState } from '../repository'
import * as SQLite from 'expo-sqlite'

import type { TradeState } from '../types'
import type { Db } from './types'
import { shouldRetireBackup } from './database-file'
import { diffState, isNoopChange } from './diff'
import { closeDatabase, getDatabase, getRawDatabase } from './expo'
import { applyChangeSet, writeTradeState } from './persist'
import { createWriteQueue } from './queue'

/**
 * 存储入口：把业务写入排成一条队列，并按差异只写变化的行。
 *
 * 本文件依赖原生模块，只在 `trade-context` 里引用，测试不碰。
 */

/** 打开库（含建表）。单独起这个名字，是为了让调用方不必知道底层是 `expo-sqlite` */
export const openStore = getDatabase

/**
 * 库内当前内容的可信基线。每次写入成功后推进到刚写进去的那份 state，
 * 下一次写入只跟它求差。
 *
 * `null` 表示「库里没有一份可信的全量数据」（数据库打不开、或首次导入失败）。
 * 此时第一次写入必须整份重写，不能只写差异——否则没变过的行永远进不了库。
 */
let persisted: TradeState | null = null

/** 启动加载成功后调用，把基线设为刚从库里读出来的那份状态 */
export function seedPersistedState(state: TradeState): void {
  persisted = state
}

const enqueue = createWriteQueue()

/**
 * 覆盖前的回滚点：把当前库整页复制到这里。
 *
 * 用 SQLite 自己的备份接口而不是文件改名：复制走的是 `sqlite3_backup`，
 * 不经过 `expo-file-system` 的权限，Expo Go 里也能落盘。
 */
const BACKUP_DB_NAME = 'tradetrace.db.bak'

/** 把 `source` 整页复制进 `dest`，dest 里原有的内容被替换 */
async function copyDatabase(source: SQLite.SQLiteDatabase, dest: SQLite.SQLiteDatabase): Promise<void> {
  await SQLite.backupDatabaseAsync({ sourceDatabase: source, destDatabase: dest })
}

/** 当前库 → 回滚点。失败要抛出去：没有回滚点就不该做覆盖 */
async function snapshotToBackup(live: SQLite.SQLiteDatabase): Promise<void> {
  const backup = await SQLite.openDatabaseAsync(BACKUP_DB_NAME)
  try {
    await copyDatabase(live, backup)
  } finally {
    await backup.closeAsync()
  }
}

/** 回滚点 → 当前库。只在换入失败时调用 */
async function restoreFromBackup(live: SQLite.SQLiteDatabase): Promise<void> {
  const backup = await SQLite.openDatabaseAsync(BACKUP_DB_NAME)
  try {
    await copyDatabase(backup, live)
  } finally {
    await backup.closeAsync()
  }
}

/**
 * 刚被覆盖过：这次启动是覆盖本身触发的，备份必须留到下一次启动。
 *
 * 进程内变量，重启即失效——这正是想要的语义。覆盖后这次启动成功，
 * 只能证明新库是合法的库，证明不了用户没有点错设备。
 */
let keepBackupUntilNextBoot = false

let booting: Promise<LoadStateResult> | null = null

/**
 * 启动加载：单飞，保证同一时刻只有一次「打开库 + 读库 / 导入」在跑。
 *
 * 为什么必须单飞：`withForeignKeysDisabled` 改的是**连接级** PRAGMA，而它在事务之外切换。
 * 两个加载并发时，先结束的那个会在另一个的事务中途把外键重新打开，导致整批写入失败。
 * React StrictMode 下 effect 会挂载两次，这个场景是真会发生的。
 */
export function bootstrapStore(): Promise<LoadStateResult> {
  if (!booting) {
    booting = doBootstrap().catch((error: unknown) => {
      booting = null
      throw error
    })
  }
  return booting
}

async function doBootstrap(): Promise<LoadStateResult> {
  let db: Db | null = null
  try {
    db = await getDatabase()
  } catch (error) {
    // 库打不开就降级为只读旧数据：让用户还能看到东西，但本轮改动不会落盘
    console.warn('[TradeTrace] 数据库打开失败，本次以只读模式加载旧数据', error)
  }

  const result = await loadState(db)
  // 只有确认库里已有这份数据时才建立增量写的基线，否则第一次写入要整份重写
  if (result.persisted) seedPersistedState(result.state)
  retireBackup(db !== null && result.persisted)
  return result
}

/**
 * 启动收尾：该退休的备份退休。
 *
 * 判断全在 `shouldRetireBackup` 里（有测试锁住），这里只负责消费标志位和吞掉删除失败。
 */
function retireBackup(loaded: boolean): void {
  // 标志位只对一次启动有效：无论这次清不清，下一次启动都回到常规路径
  const justAdopted = keepBackupUntilNextBoot
  keepBackupUntilNextBoot = false

  if (!shouldRetireBackup({ loaded, justAdopted })) return
  // 清不掉只是占一份空间，不该让启动失败
  SQLite.deleteDatabaseAsync(BACKUP_DB_NAME)
    .then(() => console.log('[TradeTrace] 上次覆盖的回滚点已确认无用，已清理'))
    .catch((error: unknown) => console.warn('[TradeTrace] 清理覆盖回滚点失败', error))
}

/**
 * 提交一次业务变更。失败只告警不抛错——调用点在页面动作里，抛出去会变成未捕获异常。
 */
export function commitTradeState(next: TradeState): Promise<void> {
  return enqueue(async () => {
    const db = await getDatabase()

    if (!persisted) {
      await writeTradeState(db, next)
      persisted = next
      return
    }

    const change = diffState(persisted, next)
    if (isNoopChange(change)) {
      persisted = next
      return
    }
    await applyChangeSet(db, change)
    persisted = next
  }).catch((error: unknown) => {
    console.warn('[TradeTrace] 数据写入失败', error)
  })
}

/**
 * 等待队列排空。
 *
 * 同步上传或替换库文件之前必须 await，否则队列里还没落盘的变更会被覆盖掉。
 * 不加这个能力，「读库文件上传」拿到的就是旧内容。
 */
export function flushWrites(): Promise<void> {
  return enqueue(async () => {})
}

/**
 * 用云端那份库整体替换本机，替换后重新加载并返回新的状态。
 *
 * 顺序不能变：
 * 1. 排空写队列——否则未落盘的变更会随着覆盖一起消失；
 * 2. 先把现库整页复制成回滚点（`tradetrace.db.bak`），再往里换新内容；
 * 3. 关掉连接重新打开——整库被替换过，旧连接的 schema 缓存不能再用；
 * 4. 清空增量基线——库整个换了，旧的 diff 基线和内存状态都失效了。
 *
 * 这里刻意不删回滚点：覆盖是不可逆动作，要等下一次成功启动才退休它。
 */
export async function adoptDatabaseBytes(bytes: Uint8Array): Promise<LoadStateResult> {
  await flushWrites()
  const live = await getRawDatabase()

  keepBackupUntilNextBoot = true
  let swapped = false
  try {
    await snapshotToBackup(live)
    const remote = await SQLite.deserializeDatabaseAsync(bytes)
    try {
      await copyDatabase(remote, live)
    } finally {
      await remote.closeAsync()
    }
    swapped = true
  } catch (error) {
    // 换入失败：把回滚点换回来，别把用户停在一份换了一半的库上
    try {
      await restoreFromBackup(live)
    } catch (restoreError) {
      console.warn('[TradeTrace] 回滚点恢复失败，本机库可能不完整', restoreError)
    }
    throw error
  } finally {
    // 无论成败都要重开连接；只有换入成功时回滚点才需要留到下次启动
    keepBackupUntilNextBoot = swapped
    await closeDatabase()
    persisted = null
    booting = null
  }

  return bootstrapStore()
}
