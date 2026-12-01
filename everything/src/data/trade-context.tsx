import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'

import { commitTradeState, openStore, seedPersistedState } from './db/store'
import type { Db } from './db/types'
import { loadState } from './repository'
import * as mutations from './state'
import { createEmptyState } from './types'
import type { Stock, TradeState, TransactionInput, TransactionTrade, TTrade } from './types'
import { nowIso } from '@/utils/format'

interface TradeActions {
  createAccount: (name: string) => void
  removeAccount: (accountId: string) => void
  createStock: (input: Pick<Stock, 'accountId' | 'name' | 'code'>) => void
  editStock: (stock: Stock) => void
  removeStock: (stockId: string) => void
  createTransaction: (input: TransactionInput) => void
  editTransaction: (trade: TransactionTrade) => void
  removeTransaction: (transactionId: string) => void
  createTTrade: (input: Pick<TTrade, 'buyTransactionId' | 'sellTransactionId' | 'shares'>) => void
  removeTTrade: (ttradeId: string) => void
  removeTTradesBySell: (sellId: string) => void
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

  const replace = useCallback((next: TradeState) => {
    stateRef.current = next
    setState(next)
    void commitTradeState(next)
  }, [])

  useEffect(() => {
    let alive = true
    void (async () => {
      let db: Db | null = null
      try {
        db = await openStore()
      } catch (error) {
        // 库打不开就降级为只读旧数据：让用户还能看到东西，但本轮改动不会落盘
        console.warn('[TradeTrace] 数据库打开失败，本次以只读模式加载旧数据', error)
      }
      const loaded = await loadState(db)
      if (!alive) return
      // 只有确认库里已有这份数据时才建立增量写的基线，否则第一次写入要整份重写
      if (loaded.persisted) seedPersistedState(loaded.state)
      stateRef.current = loaded.state
      setState(loaded.state)
      setReady(true)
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
      editTransaction: (trade) => commit((s, now) => mutations.updateTransaction(s, trade, now)),
      removeTransaction: (transactionId) =>
        commit((s, now) => mutations.deleteTransaction(s, transactionId, now)),
      createTTrade: (input) => commit((s, now) => mutations.addTTrade(s, input, now)),
      removeTTrade: (ttradeId) => commit((s, now) => mutations.deleteTTrade(s, ttradeId, now)),
      removeTTradesBySell: (sellId) =>
        commit((s, now) => mutations.deleteTTradesBySell(s, sellId, now)),
      replaceState: replace,
    }),
    [commit],
  )

  const value = useMemo(() => ({ state, ready, actions }), [state, ready, actions])

  return <TradeContext.Provider value={value}>{children}</TradeContext.Provider>
}

export function useTrade(): TradeContextValue {
  const value = useContext(TradeContext)
  if (!value) throw new Error('useTrade 必须在 TradeProvider 内使用')
  return value
}
