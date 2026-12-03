import { describe, expect, it } from 'vitest'

import {
  addAccount,
  addTransfer,
  addTTrade,
  addTransaction,
  deleteAccount,
  deleteStock,
  deleteTransaction,
  deleteTransfer,
  saveFeeConfig,
  updateStock,
  updateTransfer,
} from '../state'
import type { TradeState } from '../types'
import { diffState, isNoopChange } from './diff'
import { sampleState } from './fixtures'

const NOW = '2026-12-01T00:00:00.000Z'

function clone(state: TradeState): TradeState {
  return JSON.parse(JSON.stringify(state)) as TradeState
}

describe('diffState：能便宜就便宜', () => {
  it('什么都没改时返回空变更集', () => {
    const state = sampleState()
    expect(isNoopChange(diffState(state, state))).toBe(true)
  })

  it('集合引用未变时整张表跳过', () => {
    const state = sampleState()
    const same = { ...state }
    const change = diffState(state, same)
    expect(isNoopChange(change)).toBe(true)
  })

  it('重建过的等价集合（引用全变但内容相同）也不产生变更', () => {
    const state = sampleState()
    const rebuilt = clone(state)
    const change = diffState(state, rebuilt)
    // 内容一致 → 没有 insert/update/delete；只有 updatedAt 等元信息相同也不写 meta
    expect(isNoopChange(change)).toBe(true)
  })
})

describe('diffState：改动落在哪张表', () => {
  it('加一笔流水只产生 1 条 insert，其余三张表零变更', () => {
    const state = sampleState()
    const next = addTransaction(
      state,
      {
        stockId: 'stk-1',
        date: '2026-12-01',
        price: 100,
        shares: 200,
        commission: 1,
        type: '买入',
      },
      NOW,
    )

    const change = diffState(state, next)

    expect(change.transactions.inserts).toHaveLength(1)
    expect(change.transactions.updates).toHaveLength(0)
    expect(change.transactions.deletes).toHaveLength(0)
    expect(change.accounts).toEqual({ inserts: [], updates: [], deletes: [] })
    expect(change.stocks).toEqual({ inserts: [], updates: [], deletes: [] })
    expect(change.tTrades).toEqual({ inserts: [], updates: [], deletes: [] })
    expect(change.meta).not.toBeNull()
  })

  it('改股票名只产生 1 条 update', () => {
    const state = sampleState()
    const stock = state.stocks[0]
    const next = updateStock(state, { ...stock, name: '改名了' }, NOW)

    const change = diffState(state, next)

    expect(change.stocks.updates).toHaveLength(1)
    expect(change.stocks.updates[0]?.name).toBe('改名了')
    expect(change.transactions.inserts).toHaveLength(0)
    expect(change.transactions.updates).toHaveLength(0)
  })

  it('墓碑是 update 而不是 delete，关联的做T一并写墓碑', () => {
    const state = sampleState()
    const next = deleteTransaction(state, 'tx-1', NOW)

    const change = diffState(state, next)

    expect(change.transactions.updates.map((item) => item.id)).toEqual(['tx-1'])
    expect(change.transactions.updates[0]?.deletedAt).toBe(NOW)
    expect(change.transactions.deletes).toEqual([])
    // tt-1 的买入端是 tx-1，应被写墓碑
    expect(change.tTrades.updates.map((item) => item.id)).toEqual(['tt-1'])
    expect(change.tTrades.updates[0]?.deletedAt).toBe(NOW)
  })

  it('级联删除会命中多张表，做T关联一并写墓碑', () => {
    const state = sampleState()
    const next = deleteStock(state, 'stk-1', NOW)

    const change = diffState(state, next)

    expect(change.stocks.updates.map((item) => item.id)).toContain('stk-1')
    // stk-1 下有两笔流水 tx-1 / tx-2
    expect(change.transactions.updates.map((item) => item.id).sort()).toEqual(['tx-1', 'tx-2'])
    // tt-1 关联了 tx-1，应被写墓碑
    expect(change.tTrades.updates.map((item) => item.id)).toEqual(['tt-1'])
  })

  it('加账户只产生 1 条 insert', () => {
    const state = sampleState()
    const next = addAccount(state, '新账户', NOW)

    const change = diffState(state, next)

    expect(change.accounts.inserts).toHaveLength(1)
    expect(change.accounts.inserts[0]?.name).toBe('新账户')
    expect(change.stocks.inserts).toHaveLength(0)
    expect(change.transactions.inserts).toHaveLength(0)
  })

  it('加做T只产生 1 条 insert', () => {
    const state = sampleState()
    const next = addTTrade(
      state,
      { buyTransactionId: 'tx-1', sellTransactionId: 'tx-3', shares: 20 },
      NOW,
    )

    const change = diffState(state, next)

    expect(change.tTrades.inserts).toHaveLength(1)
    expect(change.tTrades.inserts[0]?.shares).toBe(20)
    expect(change.transactions.inserts).toHaveLength(0)
    expect(change.transactions.updates).toHaveLength(0)
  })

  it('保存费率只产生 1 条 update，其他表零变更', () => {
    const state = sampleState()
    const next = saveFeeConfig(
      state,
      {
        accountId: 'acc-1',
        commissionIncludesRegFee: true,
        buy: { commissionRateBp: 1.2, minCommission: 5, transferFee: true },
        sell: { commissionRateBp: 1.2, minCommission: 5, transferFee: true, stampDuty: true },
      },
      NOW,
    )

    const change = diffState(state, next)

    expect(change.feeConfigs.updates.map((item) => item.id)).toEqual(['fee-1'])
    expect(change.feeConfigs.inserts).toHaveLength(0)
    expect(change.accounts.updates).toHaveLength(0)
    expect(change.transactions.updates).toHaveLength(0)
  })

  it('只改嵌套里的一个开关也算改动', () => {
    const state = sampleState()
    const next = clone(state)
    const fee = (next.feeConfigs ?? [])[0]
    next.feeConfigs = [{ ...fee, sell: { ...fee.sell, stampDuty: false } }]

    const change = diffState(state, next)

    expect(change.feeConfigs.updates).toHaveLength(1)
    expect(change.feeConfigs.updates[0]?.sell.stampDuty).toBe(false)
  })

  it('实体从 state 里消失时产生 delete', () => {
    const state = sampleState()
    const next: TradeState = {
      ...state,
      tTrades: [],
      transactions: state.transactions.slice(0, 1),
    }

    const change = diffState(state, next)

    expect(change.tTrades.deletes).toEqual(['tt-1'])
    expect(change.transactions.deletes.sort()).toEqual(['tx-2', 'tx-3'])
  })

  it('加一笔转账只产生 1 条 insert，其余表零变更', () => {
    const state = sampleState()
    const next = addTransfer(
      state,
      { accountId: 'acc-1', direction: 'in', amount: 50000, date: '2026-12-01' },
      NOW,
    )

    const change = diffState(state, next)

    expect(change.transfers.inserts).toHaveLength(1)
    expect(change.transfers.inserts[0]?.amount).toBe(50000)
    expect(change.transfers.updates).toHaveLength(0)
    expect(change.transfers.deletes).toHaveLength(0)
    expect(change.transactions).toEqual({ inserts: [], updates: [], deletes: [] })
    expect(change.stocks).toEqual({ inserts: [], updates: [], deletes: [] })
    expect(change.meta).not.toBeNull()
  })

  it('删除账户时转账走 update（墓碑），不是 delete', () => {
    const state = sampleState()
    const next = deleteAccount(state, 'acc-1', NOW)

    const change = diffState(state, next)

    expect(change.transfers.updates.map((item) => item.id)).toEqual(['tr-1'])
    expect(change.transfers.updates[0]?.deletedAt).toBe(NOW)
    expect(change.transfers.deletes).toEqual([])
  })

  it('改一笔转账的金额只产生 1 条 update，其它转账不动', () => {
    const state = sampleState()
    const target = state.transfers?.[0]
    if (!target) throw new Error('用例准备失败：样例数据里没有转账')

    const next = updateTransfer(state, { ...target, amount: 66666.66 }, NOW)

    const change = diffState(state, next)

    expect(change.transfers.updates).toHaveLength(1)
    expect(change.transfers.updates[0]?.amount).toBe(66666.66)
    expect(change.transfers.updates[0]?.updatedAt).toBe(NOW)
    expect(change.transfers.inserts).toHaveLength(0)
    expect(change.transfers.deletes).toEqual([])
  })

  it('删除单笔转账走 update（墓碑），不是 delete', () => {
    const state = sampleState()
    const target = state.transfers?.[0]
    if (!target) throw new Error('用例准备失败：样例数据里没有转账')

    const change = diffState(state, deleteTransfer(state, target.id, NOW))

    expect(change.transfers.updates.map((item) => item.id)).toEqual(['tr-1'])
    expect(change.transfers.updates[0]?.deletedAt).toBe(NOW)
    expect(change.transfers.deletes).toEqual([])
  })

  it('state 里没有 transfers 键时按空集合处理，不产生假变更', () => {
    const base = sampleState()
    const withoutKey: TradeState = { ...base }
    delete withoutKey.transfers
    const withoutKeyCopy: TradeState = { ...base }
    delete withoutKeyCopy.transfers

    expect(isNoopChange(diffState(withoutKey, withoutKeyCopy))).toBe(true)
    // 键缺失与空数组等价
    expect(isNoopChange(diffState(withoutKey, { ...withoutKey, transfers: [] }))).toBe(true)
  })
})

describe('diffState：不制造假变更', () => {
  it('undefined 与键缺失等价', () => {
    const state = sampleState()
    const next = clone(state)
    // 显式写 undefined，与不写这个键应当判等
    next.transactions[1] = { ...next.transactions[1], note: undefined }

    const change = diffState(state, next)

    expect(change.transactions.updates).toHaveLength(0)
  })

  it('sourceRef 内容相同但对象不同，不算改动', () => {
    const state = sampleState()
    const next = clone(state)
    const trade = next.transactions[0]
    next.transactions[0] = {
      ...trade,
      sourceRef: { ...(trade.sourceRef ?? { imageHash: '', templateId: '' }) },
    }

    const change = diffState(state, next)

    expect(change.transactions.updates).toHaveLength(0)
  })

  it('sourceRef 内容变了才算改动', () => {
    const state = sampleState()
    const next = clone(state)
    next.transactions[0] = {
      ...next.transactions[0],
      sourceRef: { imageHash: 'hash-2', templateId: 'ths-default', lineNo: 3 },
    }

    const change = diffState(state, next)

    expect(change.transactions.updates).toHaveLength(1)
  })

  it('只有 revision / updatedAt 变化时不碰任何实体，只写 meta', () => {
    const state = sampleState()
    const next: TradeState = { ...state, revision: state.revision + 1, updatedAt: NOW }

    const change = diffState(state, next)

    expect(change.meta).toEqual({ deviceId: state.deviceId, revision: next.revision, updatedAt: NOW })
    expect(change.accounts.inserts).toHaveLength(0)
    expect(change.transactions.updates).toHaveLength(0)
  })
})
