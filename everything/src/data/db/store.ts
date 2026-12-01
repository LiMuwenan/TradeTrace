import type { TradeState } from '../types'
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
