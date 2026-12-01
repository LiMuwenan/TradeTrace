import type { LoadStateResult } from '../repository'
import { loadState } from '../repository'
import type { TradeState } from '../types'
import type { Db } from './types'
import { diffState, isNoopChange } from './diff'
import { getDatabase } from './expo'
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
  return result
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
