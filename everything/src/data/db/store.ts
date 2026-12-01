import type { TradeState } from '../types'
import { getDatabase } from './expo'
import { writeTradeState } from './persist'
import type { Db } from './types'

/**
 * 存储入口：持有数据库连接的进程内单例，并把业务写入排成一条队列。
 *
 * 本文件依赖原生模块，只在 `trade-context` 里引用，测试不碰。
 */

let opening: Promise<Db> | null = null

/** 打开库（含建表）。失败时允许下次重试，不让一次失败永久关闭存储 */
export function openStore(): Promise<Db> {
  if (!opening) {
    opening = getDatabase().catch((error: unknown) => {
      opening = null
      throw error
    })
  }
  return opening
}

/**
 * 写入串行化：`withTransactionAsync` 不是独占的，多个写入交错会产出
 * 「一半变更落在前一个事务」的结果，甚至 `database is locked`。
 * 而 `commit` 里写盘是不 await 的，用户连点两次就会撞上。
 *
 * ticket 03 会把队列下沉到持久化层，这里先保证不并发。
 */
let queue: Promise<void> = Promise.resolve()

/**
 * 把整份 state 写入库。失败只告警不抛错——调用点在 `setState` 的 updater 里，
 * 抛错会炸掉 React 的更新流程。
 */
export function commitTradeState(state: TradeState): Promise<void> {
  queue = queue.then(async () => {
    try {
      const db = await openStore()
      await writeTradeState(db, state)
    } catch (error) {
      console.warn('[TradeTrace] 数据写入失败', error)
    }
  })
  return queue
}
