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

let bootstrapping: Promise<Db> | null = null

async function bootstrap(state: TradeState): Promise<Db> {
  const db = await getDatabase()
  const orphans = await importIfEmpty(db, state)
  if (orphans) {
    // 孤儿行不影响页面（账户页从账户出发遍历股票），如实报数即可，不删除、不阻塞启动
    const total = orphans.stocks + orphans.transactions + orphans.tTrades
    if (total > 0) {
      console.warn('[TradeTrace] 影子库导入完成，存在悬空外键', orphans)
    } else {
      console.log('[TradeTrace] 影子库已建立')
    }
  }
  return db
}

/** 首次调用时建库并导入，之后复用同一个 promise */
function ensureBootstrapped(state: TradeState): Promise<Db> {
  if (!bootstrapping) {
    bootstrapping = bootstrap(state).catch((error: unknown) => {
      bootstrapping = null // 导入失败下次重试，不让一次失败永久关闭影子库
      throw error
    })
  }
  return bootstrapping
}

/**
 * 写入串行化：`withTransactionAsync` 不是独占的，多个写入交错会产出
 * 「一半变更落在前一个事务」的结果，甚至 `database is locked`。
 * ticket 03 会把这套队列下沉到持久化层，这里先保证不并发。
 */
let queue: Promise<void> = Promise.resolve()

/**
 * 空状态不建库、不写 `meta`。
 *
 * 两个原因：一是全新用户首次启动没有任何数据，没必要先写一个空的「已迁移」标记；
 * 二是更重要的——旧 JSON 损坏时 `loadState` 会返回空状态，如果照写就会伪造
 * 「已迁移」，后续以库为真相源时那道「损坏就不覆盖」的 fail-closed 保护会被绕过。
 * 墓碑机制保证「用户删光数据」不会让集合变空（删除只是写墓碑），所以这里判空是安全的。
 */
function isEmptyState(state: TradeState): boolean {
  return (
    state.accounts.length === 0 &&
    state.stocks.length === 0 &&
    state.transactions.length === 0 &&
    state.tTrades.length === 0
  )
}

/**
 * 把当前 state 镜像进库。永不抛错——它是影子，失败只告警。
 */
export function mirrorTradeState(state: TradeState): Promise<void> {
  if (isEmptyState(state)) return queue
  queue = queue.then(async () => {
    try {
      const db = await ensureBootstrapped(state)
      await mirrorState(db, state)
    } catch (error) {
      console.warn('[TradeTrace] 影子库写入失败，已忽略', error)
    }
  })
  return queue
}
