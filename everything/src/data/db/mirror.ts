import type { TradeState } from '../types'
import type { Db } from './types'

/**
 * 影子库接线：应用启动后把数据镜像进 SQLite，但**读取仍走 JSON**。
 *
 * 这一层的存在意义是「可以安全地做错」——影子库写入失败只告警，不影响 App；
 * 真正切换真相源是后续 ticket 的事。
 *
 * 本文件依赖原生模块，只在 `trade-context` 里引用，测试不碰。
 */

import { getDatabase } from './expo'
import { importIfEmpty, mirrorState } from './persist'

let databasePromise: Promise<Db> | null = null
/** 首次导入是否已经处理过（导入成功，或发现库早已迁移） */
let imported = false

/** 建库 + 建表总是执行，即使当前没有数据——`user_version` 要落到 1 */
function ensureDatabase(): Promise<Db> {
  if (!databasePromise) {
    databasePromise = getDatabase().catch((error: unknown) => {
      databasePromise = null // 打开失败允许下次重试，不让一次失败永久关闭影子库
      throw error
    })
  }
  return databasePromise
}

/**
 * 空状态不写库。
 *
 * 旧 JSON 损坏时 `loadState` 会返回空状态，如果照写就会凭空产生 `meta` 行——等于伪造
 * 「已迁移」，让后续「损坏就不覆盖」的 fail-closed 保护失效。所以建库照常，但没数据就不写。
 * 墓碑机制保证「用户删光数据」不会让集合变空（删除只写墓碑），判空是安全的。
 */
function isEmptyState(state: TradeState): boolean {
  return (
    state.accounts.length === 0 &&
    state.stocks.length === 0 &&
    state.transactions.length === 0 &&
    state.tTrades.length === 0
  )
}

async function importOnce(db: Db, state: TradeState): Promise<void> {
  const orphans = await importIfEmpty(db, state)
  imported = true
  if (!orphans) return // 库早已迁移过
  const total = orphans.stocks + orphans.transactions + orphans.tTrades
  if (total > 0) {
    // 孤儿行不影响页面（账户页从账户出发遍历股票），如实报数即可，不删除、不阻塞启动
    console.warn('[TradeTrace] 影子库导入完成，存在悬空外键', orphans)
  }
}

/**
 * 写入串行化：`withTransactionAsync` 不是独占的，多个写入交错会产出
 * 「一半变更落在前一个事务」的结果，甚至 `database is locked`。
 * ticket 03 会把这套队列下沉到持久化层，这里先保证不并发。
 */
let queue: Promise<void> = Promise.resolve()

/** 把当前 state 镜像进库。永不抛错——它是影子，失败只告警 */
export function mirrorTradeState(state: TradeState): Promise<void> {
  queue = queue.then(async () => {
    try {
      const db = await ensureDatabase()
      if (isEmptyState(state)) return
      if (!imported) await importOnce(db, state)
      await mirrorState(db, state)
    } catch (error) {
      console.warn('[TradeTrace] 影子库写入失败，已忽略', error)
    }
  })
  return queue
}
