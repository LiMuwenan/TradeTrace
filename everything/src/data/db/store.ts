import type { LoadStateResult } from '../repository'
import { loadState } from '../repository'
import { File } from 'expo-file-system'

import type { TradeState } from '../types'
import type { Db } from './types'
import { dropBackup, shouldRetireBackup, swapDatabaseFile } from './database-file'
import type { FileOps } from './database-file'
import { diffState, isNoopChange } from './diff'
import { closeDatabase, getDatabase, getDatabasePath } from './expo'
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
 * 原生文件系统，注入给 `database-file` 的替换逻辑。
 *
 * `move` 的源与目标都包成 `File`：走的是同盘改名，不复制字节。
 */
const nativeFileOps: FileOps = {
  exists: (path) => new File(path).exists,
  remove: (path) => {
    const file = new File(path)
    if (file.exists) file.delete()
  },
  move: (from, to) => {
    new File(from).move(new File(to))
  },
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
  const targetPath = getDatabasePath()
  if (!targetPath) return
  try {
    if (dropBackup(targetPath, nativeFileOps)) {
      console.log('[TradeTrace] 上次覆盖的备份已确认无用，已清理')
    }
  } catch (error) {
    // 清不掉只是占一份空间，不该让启动失败
    console.warn('[TradeTrace] 清理覆盖备份失败', error)
  }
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
 * 用一份新的库文件整体替换本机库，替换后重新加载并返回新的状态。
 *
 * 顺序不能变：
 * 1. 排空写队列——否则未落盘的变更会随着旧连接一起消失；
 * 2. 关闭连接——SQLite 打开着文件时替换会失败或坏库；
 * 3. 把旧库改名成 `.bak` 留作回滚点（同盘改名，不删），移入新文件；
 * 4. 清空增量基线并重新加载——库整个换了，旧的 diff 基线和内存状态都失效了。
 *
 * 回滚点不在这一步删除：覆盖是不可逆动作，要等下一次成功启动才退休它。
 */
export async function adoptDatabaseFile(sourcePath: string): Promise<LoadStateResult> {
  const targetPath = getDatabasePath()
  if (!targetPath) throw new Error('数据库尚未打开，无法替换文件')

  await flushWrites()
  await closeDatabase()

  keepBackupUntilNextBoot = true
  try {
    swapDatabaseFile(targetPath, sourcePath, nativeFileOps)
  } catch (error) {
    // 换入失败时 swap 已经把旧库换回来了，这次没有回滚点需要保留
    keepBackupUntilNextBoot = false
    persisted = null
    booting = null
    throw error
  }

  persisted = null
  booting = null
  return bootstrapStore()
}
