import type { TradeState } from '../types'
import { getDatabase } from './expo'
import { writeTradeState } from './persist'

/**
 * 存储入口：把业务写入排成一条队列。
 *
 * 本文件依赖原生模块，只在 `trade-context` 里引用，测试不碰。
 */

/** 打开库（含建表）。单独起这个名字，是为了让调用方不必知道底层是 `expo-sqlite` */
export const openStore = getDatabase

/**
 * 写入串行化：`withTransactionAsync` 不是独占的，多个写入交错会产出
 * 「一半变更落在前一个事务」的结果，甚至 `database is locked`。
 * ticket 03 会把队列下沉到持久化层，这里先保证不并发。
 */
let queue: Promise<void> = Promise.resolve()

/**
 * 把整份 state 写入库。失败只告警不抛错——调用点在页面动作里，
 * 抛出去会冒泡成未捕获异常。
 */
export function commitTradeState(state: TradeState): Promise<void> {
  queue = queue.then(async () => {
    try {
      const db = await getDatabase()
      await writeTradeState(db, state)
    } catch (error) {
      console.warn('[TradeTrace] 数据写入失败', error)
    }
  })
  return queue
}
