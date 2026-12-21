import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { AppState } from 'react-native'

import { bootstrapStore, commitTradeState } from './db/store'
import { holdingsSync } from './holdings-sync'
import * as mutations from './state'
import { createEmptyState } from './types'
import type {
  AccountFeeInput,
  BatchIngestInput,
  BatchIngestResult,
  Stock,
  TradeState,
  TransactionInput,
  TransactionTrade,
  Transfer,
  TransferInput,
  TTrade,
} from './types'
import { nowIso } from '@/utils/format'

interface TradeActions {
  createAccount: (name: string) => void
  removeAccount: (accountId: string) => void
  createStock: (input: Pick<Stock, 'accountId' | 'name' | 'code'>) => void
  editStock: (stock: Stock) => void
  removeStock: (stockId: string) => void
  createTransaction: (input: TransactionInput) => void
  /**
   * 截图导入的批量写入：一次产出一份完整状态（不出现部分写入），
   * 并把本批结果（新建股票、写入流水、跳过原因）返回给调用方渲染结果页。
   */
  ingestBatch: (input: BatchIngestInput) => BatchIngestResult
  editTransaction: (trade: TransactionTrade) => void
  removeTransaction: (transactionId: string) => void
  /** 保存账户费率：账户一对一，已有就改写，没有才新建 */
  saveFeeConfig: (input: AccountFeeInput) => void
  createTTrade: (input: Pick<TTrade, 'buyTransactionId' | 'sellTransactionId' | 'shares'>) => void
  removeTTrade: (ttradeId: string) => void
  removeTTradesBySell: (sellId: string) => void
  createTransfer: (input: TransferInput) => void
  /** 编辑一笔转账：按 id 原地改写，只刷新 updatedAt */
  updateTransfer: (transfer: Transfer) => void
  /** 删除一笔转账：写墓碑，不是物理删除 */
  removeTransfer: (transferId: string) => void
  /** 用合并后的状态整体替换本机数据（坚果云合并下载） */
  replaceState: (next: TradeState) => void
}

interface TradeContextValue {
  state: TradeState
  ready: boolean
  actions: TradeActions
}

const TradeContext = createContext<TradeContextValue | null>(null)

export function TradeProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<TradeState>(createEmptyState)
  const [ready, setReady] = useState(false)
  /**
   * 与 `state` 同步的引用，用来在 `setState` 的 updater **之外**算出下一份状态。
   * 写盘副作用绝不能放在 updater 里：React 会重放或丢弃 updater，
   * 那样库里的内容就可能和界面不是同一份。
   */
  const stateRef = useRef<TradeState>(state)

  const setLocal = useCallback((next: TradeState) => {
    stateRef.current = next
    setState(next)
  }, [])

  const replace = useCallback(
    (next: TradeState) => {
      const previous = stateRef.current
      setLocal(next)
      void commitTradeState(next).then(() => {
        // 落库后约 2 秒防抖合并推送持仓快照；零写入（同一份状态）不触发
        if (next !== previous) holdingsSync.schedule(() => stateRef.current)
      })
    },
    [setLocal],
  )

  useEffect(() => {
    let alive = true
    void (async () => {
      try {
        // 单飞：StrictMode 下 effect 会跑两次，不能并发去打开库和导入数据
        const { state: loaded } = await bootstrapStore()
        if (!alive) return
        stateRef.current = loaded
        setState(loaded)
      } catch (error) {
        // 加载彻底失败时也要放行，否则界面永远停在空白加载态
        console.warn('[TradeTrace] 启动加载失败，以空状态继续', error)
      }
      if (alive) setReady(true)
    })()
    return () => {
      alive = false
    }
  }, [])

  const commit = useCallback(
    (mutate: (current: TradeState, now: string) => TradeState) => {
      replace(mutate(stateRef.current, nowIso()))
    },
    [replace],
  )

  const actions = useMemo<TradeActions>(
    () => ({
      createAccount: (name) => commit((s, now) => mutations.addAccount(s, name.trim(), now)),
      removeAccount: (accountId) => commit((s, now) => mutations.deleteAccount(s, accountId, now)),
      createStock: (input) =>
        commit((s, now) =>
          mutations.addStock(
            s,
            { accountId: input.accountId, name: input.name.trim(), code: input.code.trim() },
            now,
          ),
        ),
      editStock: (stock) => commit((s, now) => mutations.updateStock(s, stock, now)),
      removeStock: (stockId) => commit((s, now) => mutations.deleteStock(s, stockId, now)),
      createTransaction: (input) => commit((s, now) => mutations.addTransaction(s, input, now)),
      ingestBatch: (input) => {
        // 不走 commit：入库要把「本批结果」交回给页面，commit 只返回新状态
        const now = nowIso()
        const result = mutations.ingestBatch(stateRef.current, input, now)
        // 一笔都没写进去时 state 原样返回，replace 不会产生多余写盘
        replace(result.state)
        return result
      },
      editTransaction: (trade) => commit((s, now) => mutations.updateTransaction(s, trade, now)),
      removeTransaction: (transactionId) =>
        commit((s, now) => mutations.deleteTransaction(s, transactionId, now)),
      saveFeeConfig: (input) => commit((s, now) => mutations.saveFeeConfig(s, input, now)),
      createTTrade: (input) => commit((s, now) => mutations.addTTrade(s, input, now)),
      removeTTrade: (ttradeId) => commit((s, now) => mutations.deleteTTrade(s, ttradeId, now)),
      removeTTradesBySell: (sellId) =>
        commit((s, now) => mutations.deleteTTradesBySell(s, sellId, now)),
      createTransfer: (input) => commit((s, now) => mutations.addTransfer(s, input, now)),
      updateTransfer: (transfer) => commit((s, now) => mutations.updateTransfer(s, transfer, now)),
      removeTransfer: (transferId) =>
        commit((s, now) => mutations.deleteTransfer(s, transferId, now)),
      // 整体替换不再回写：调用方（同步下载）拿到的状态本来就从新库文件读出来的，回写会把刚下载的内容覆盖掉
      replaceState: (next) => {
        const previous = stateRef.current
        setLocal(next)
        if (next !== previous) holdingsSync.schedule(() => stateRef.current)
      },
    }),
    [commit, replace],
  )

  const value = useMemo(() => ({ state, ready, actions }), [state, ready, actions])

  /** 启动/回前台推送：只在本地上次成功推送后有变化（或上次失败待重发）时推 */
  const startupTriggeredRef = useRef(false)
  useEffect(() => {
    if (!ready) return
    if (!startupTriggeredRef.current) {
      startupTriggeredRef.current = true
      void holdingsSync.push(stateRef.current)
    }
    const subscription = AppState.addEventListener('change', (nextState) => {
      if (nextState === 'active') void holdingsSync.push(stateRef.current)
    })
    return () => {
      subscription.remove()
      holdingsSync.cancel()
    }
  }, [ready])

  return <TradeContext.Provider value={value}>{children}</TradeContext.Provider>
}

export function useTrade(): TradeContextValue {
  const value = useContext(TradeContext)
  if (!value) throw new Error('useTrade 必须在 TradeProvider 内使用')
  return value
}
