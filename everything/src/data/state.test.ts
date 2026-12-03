import { describe, expect, it } from 'vitest'

import {
  addAccount,
  addStock,
  addTransaction,
  addTransfer,
  addTTrade,
  accountDeleteImpact,
  deleteAccount,
  deleteStock,
  deleteTransfer,
  deleteTTrade,
  deleteTTradesBySell,
  deleteTransaction,
  saveFeeConfig,
  updateStock,
  updateTransaction,
  updateTransfer,
} from './state'
import { createEmptyState } from './types'
import type { AccountFeeInput, TradeState } from './types'

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
const T0 = '2026-01-01T00:00:00.000Z'
const T1 = '2026-01-02T00:00:00.000Z'
const T2 = '2026-01-03T00:00:00.000Z'
const T3 = '2026-01-04T00:00:00.000Z'
const T4 = '2026-01-05T00:00:00.000Z'
const T5 = '2026-01-06T00:00:00.000Z'

function buildState(): TradeState {
  const base = createEmptyState('device-1', T0)
  let state = addAccount(base, '华泰', T0)
  const accountId = state.accounts[0].id
  state = addStock(state, { accountId, name: '贵州茅台', code: '600519' }, T0)
  const stockId = state.stocks[0].id
  state = addTransaction(
    state,
    { stockId, date: '2026-01-02', price: 10, shares: 100, commission: 5, type: '买入' },
    T1,
  )
  state = addTransaction(
    state,
    { stockId, date: '2026-01-03', price: 12, shares: -100, commission: 5, type: '卖出' },
    T2,
  )
  const [buy, sell] = state.transactions
  return addTTrade(
    state,
    { buyTransactionId: buy.id, sellTransactionId: sell.id, shares: 50 },
    T3,
  )
}

describe('新增实体', () => {
  const state = buildState()

  it('账户使用 UUID 并推进 revision 与 updatedAt', () => {
    const base = createEmptyState('device-1', T0)
    const next = addAccount(base, '华泰', T1)
    expect(next.accounts[0].id).toMatch(UUID_V4)
    expect(next.accounts[0].createdAt).toBe(T1)
    expect(next.accounts[0].updatedAt).toBe(T1)
    expect(next.revision).toBe(base.revision + 1)
    expect(next.updatedAt).toBe(T1)
  })

  it('股票与做T使用 UUID', () => {
    expect(state.stocks[0].id).toMatch(UUID_V4)
    expect(state.tTrades[0].id).toMatch(UUID_V4)
  })

  it('交易自动补齐来源、幂等键与审计字段', () => {
    const buy = state.transactions[0]
    expect(buy.source).toBe('manual')
    expect(buy.dedupeKey).toBe('600519|2026-01-02|买入|100|10.00|5.00')
    expect(buy.createdAt).toBe(T1)
    expect(buy.updatedAt).toBe(T1)
    expect(buy.deletedAt).toBeUndefined()
  })

  it('股票没有代码时，单笔新增的幂等键用归一名称兜底', () => {
    const base = addAccount(createEmptyState('device-1', T0), '华泰', T0)
    const withStock = addStock(base, { accountId: base.accounts[0].id, name: 'XD工商银行', code: '' }, T0)
    const next = addTransaction(
      withStock,
      {
        stockId: withStock.stocks[0].id,
        date: '2026-01-02',
        price: 5,
        shares: 100,
        commission: 1,
        type: '买入',
      },
      T1,
    )
    expect(next.transactions[0].dedupeKey).toBe('工商银行|2026-01-02|买入|100|5.00|1.00')
  })

  it('修改交易时按当前股票键重算幂等键，改到无代码股票上也不会留空键', () => {
    const base = addAccount(createEmptyState('device-1', T0), '华泰', T0)
    const withStock = addStock(base, { accountId: base.accounts[0].id, name: '工商银行', code: '' }, T0)
    const withTrade = addTransaction(
      withStock,
      { stockId: withStock.stocks[0].id, date: '2026-01-02', price: 5, shares: 100, commission: 1, type: '买入' },
      T1,
    )
    const next = updateTransaction(withTrade, { ...withTrade.transactions[0], price: 6 }, T2)
    expect(next.transactions[0].dedupeKey).toBe('工商银行|2026-01-02|买入|100|6.00|1.00')
  })
})

describe('软删除', () => {
  it('删除交易只写墓碑，并级联删除做T', () => {
    const state = buildState()
    const buyId = state.transactions[0].id
    const next = deleteTransaction(state, buyId, T4)

    expect(next.transactions).toHaveLength(2)
    expect(next.transactions[0].deletedAt).toBe(T4)
    expect(next.transactions[0].updatedAt).toBe(T4)
    expect(next.transactions[1].deletedAt).toBeUndefined()
    expect(next.tTrades).toHaveLength(1)
    expect(next.tTrades[0].deletedAt).toBe(T4)
    expect(next.revision).toBe(state.revision + 1)
  })

  it('删除股票级联删除交易与做T', () => {
    const state = buildState()
    const next = deleteStock(state, state.stocks[0].id, T4)

    expect(next.stocks).toHaveLength(1)
    expect(next.stocks[0].deletedAt).toBe(T4)
    expect(next.transactions.every((item) => item.deletedAt === T4)).toBe(true)
    expect(next.tTrades.every((item) => item.deletedAt === T4)).toBe(true)
  })

  it('删除账户级联删除其下所有数据', () => {
    const state = buildState()
    const next = deleteAccount(state, state.accounts[0].id, T4)

    expect(next.accounts).toHaveLength(1)
    expect(next.accounts[0].deletedAt).toBe(T4)
    expect(next.stocks.every((item) => item.deletedAt === T4)).toBe(true)
    expect(next.transactions.every((item) => item.deletedAt === T4)).toBe(true)
    expect(next.tTrades.every((item) => item.deletedAt === T4)).toBe(true)
  })

  it('重复删除不覆盖首次墓碑时间', () => {
    const state = buildState()
    const buyId = state.transactions[0].id
    const once = deleteTransaction(state, buyId, T4)
    const twice = deleteTransaction(once, buyId, T5)
    expect(twice.transactions[0].deletedAt).toBe(T4)
    expect(twice.transactions[0].updatedAt).toBe(T4)
  })

  it('删除做T与按卖出删除', () => {
    const state = buildState()
    const saleId = state.transactions[1].id
    const bySell = deleteTTradesBySell(state, saleId, T4)
    expect(bySell.tTrades).toHaveLength(1)
    expect(bySell.tTrades[0].deletedAt).toBe(T4)

    const byId = deleteTTrade(state, state.tTrades[0].id, T4)
    expect(byId.tTrades[0].deletedAt).toBe(T4)
  })
})

describe('删除影响计数', () => {
  it('空账户：0 只股票、0 笔流水', () => {
    const state = addAccount(createEmptyState('device-1', T0), '空账户', T0)
    const impact = accountDeleteImpact(state, state.accounts[0].id)
    expect(impact).toEqual({ stockCount: 0, transactionCount: 0 })
  })

  it('只有墓碑时不计数（已删股票与已删流水都排除）', () => {
    const state = buildState()
    const accountId = state.accounts[0].id
    const stockId = state.stocks[0].id
    // 先单独删一笔流水（写墓碑），再删股票（级联把剩余流水写墓碑）
    const afterTx = deleteTransaction(state, state.transactions[0].id, T4)
    const allTombstoned = deleteStock(afterTx, stockId, T4)
    expect(allTombstoned.stocks.every((item) => item.deletedAt === T4)).toBe(true)
    expect(accountDeleteImpact(allTombstoned, accountId)).toEqual({
      stockCount: 0,
      transactionCount: 0,
    })
  })

  it('多股票合计流水，且排除已删流水与其它账户', () => {
    let state = addAccount(createEmptyState('device-1', T0), '华泰', T0)
    const accountId = state.accounts[0].id
    state = addStock(state, { accountId, name: 'A', code: '000001' }, T0)
    state = addStock(state, { accountId, name: 'B', code: '000002' }, T0)
    const [stockA, stockB] = state.stocks
    state = addTransaction(
      state,
      { stockId: stockA.id, date: '2026-01-02', price: 10, shares: 100, commission: 5, type: '买入' },
      T1,
    )
    state = addTransaction(
      state,
      { stockId: stockA.id, date: '2026-01-03', price: 11, shares: -100, commission: 5, type: '卖出' },
      T2,
    )
    state = addTransaction(
      state,
      { stockId: stockB.id, date: '2026-01-04', price: 20, shares: 200, commission: 5, type: '买入' },
      T3,
    )
    // 另起一个账户，带上自己的股票与流水，验证不串味
    state = addAccount(state, '别的账户', T3)
    const otherAccountId = state.accounts[1].id
    state = addStock(state, { accountId: otherAccountId, name: 'C', code: '000003' }, T3)
    const otherStock = state.stocks[2]
    state = addTransaction(
      state,
      { stockId: otherStock.id, date: '2026-01-05', price: 5, shares: 100, commission: 5, type: '买入' },
      T4,
    )
    // 目标账户一只活股票下删掉一笔流水，计数应随之减一
    const beforeDelete = accountDeleteImpact(state, accountId)
    expect(beforeDelete).toEqual({ stockCount: 2, transactionCount: 3 })

    const withTombstone = deleteTransaction(state, state.transactions[1].id, T4)
    expect(accountDeleteImpact(withTombstone, accountId)).toEqual({
      stockCount: 2,
      transactionCount: 2,
    })
  })
})

describe('更新实体', () => {
  it('更新股票刷新 updatedAt 并推进 revision', () => {
    const state = buildState()
    const stock = state.stocks[0]
    const next = updateStock(state, { ...stock, name: '茅台' }, T4)
    expect(next.stocks[0].name).toBe('茅台')
    expect(next.stocks[0].updatedAt).toBe(T4)
    expect(next.stocks[0].createdAt).toBe(stock.createdAt)
    expect(next.revision).toBe(state.revision + 1)
  })

  it('更新交易刷新 updatedAt', () => {
    const state = buildState()
    const trade = state.transactions[0]
    const next = updateTransaction(state, { ...trade, note: '补录' }, T4)
    expect(next.transactions[0].note).toBe('补录')
    expect(next.transactions[0].updatedAt).toBe(T4)
    expect(next.transactions[0].createdAt).toBe(trade.createdAt)
  })
})

describe('银证转账', () => {
  it('新增转账补齐 UUID 与审计字段，不动其它集合', () => {
    const state = buildState()
    const next = addTransfer(
      state,
      { accountId: state.accounts[0].id, direction: 'in', amount: 50000, date: '2026-01-05' },
      T4,
    )

    expect(next.transfers).toHaveLength(1)
    const transfer = next.transfers?.[0]
    expect(transfer?.id).toMatch(UUID_V4)
    expect(transfer?.amount).toBe(50000)
    expect(transfer?.direction).toBe('in')
    expect(transfer?.createdAt).toBe(T4)
    expect(transfer?.updatedAt).toBe(T4)
    expect(transfer?.deletedAt).toBeUndefined()
    // 转账与交易互不影响
    expect(next.transactions).toBe(state.transactions)
    expect(next.revision).toBe(state.revision + 1)
  })

  it('连续两笔同额转账是两条独立记录，不合并', () => {
    const state = buildState()
    const accountId = state.accounts[0].id
    const once = addTransfer(state, { accountId, direction: 'in', amount: 100, date: '2026-01-05' }, T4)
    const twice = addTransfer(once, { accountId, direction: 'in', amount: 100, date: '2026-01-05' }, T5)

    expect(twice.transfers).toHaveLength(2)
    expect(twice.transfers?.[0].id).not.toBe(twice.transfers?.[1].id)
  })

  it('删除账户时该账户的转账一并软删除', () => {
    const state = buildState()
    const accountId = state.accounts[0].id
    const withTransfer = addTransfer(
      state,
      { accountId, direction: 'out', amount: 800, date: '2026-01-05', note: '转回银行' },
      T4,
    )

    const next = deleteAccount(withTransfer, accountId, T5)

    expect(next.transfers).toHaveLength(1)
    expect(next.transfers?.[0].deletedAt).toBe(T5)
    expect(next.transfers?.[0].updatedAt).toBe(T5)
    expect(next.transfers?.[0].note).toBe('转回银行')
  })

  it('删除股票不碰转账：转账只归属账户', () => {
    const state = buildState()
    const withTransfer = addTransfer(
      state,
      { accountId: state.accounts[0].id, direction: 'in', amount: 1000, date: '2026-01-05' },
      T4,
    )

    const next = deleteStock(withTransfer, state.stocks[0].id, T5)

    expect(next.transfers?.[0]).toBe(withTransfer.transfers?.[0])
    expect(next.transfers?.[0].deletedAt).toBeUndefined()
  })

  it('编辑转账写回同一行：保留 id 与 createdAt，刷新 updatedAt', () => {
    const state = buildState()
    const withTransfer = addTransfer(
      state,
      { accountId: state.accounts[0].id, direction: 'in', amount: 1000, date: '2026-01-05' },
      T4,
    )
    const original = withTransfer.transfers?.[0]
    if (!original) throw new Error('用例准备失败：没有转账')

    const next = updateTransfer(
      withTransfer,
      { ...original, direction: 'out', amount: 800.5, note: '转回银行' },
      T5,
    )

    expect(next.transfers).toHaveLength(1)
    const updated = next.transfers?.[0]
    expect(updated?.id).toBe(original.id)
    expect(updated?.createdAt).toBe(T4)
    expect(updated?.updatedAt).toBe(T5)
    expect(updated?.direction).toBe('out')
    expect(updated?.amount).toBe(800.5)
    expect(updated?.note).toBe('转回银行')
    expect(next.revision).toBe(withTransfer.revision + 1)
    // 交易与做T完全不受影响
    expect(next.transactions).toBe(withTransfer.transactions)
    expect(next.tTrades).toBe(withTransfer.tTrades)
  })

  it('编辑一笔转账不碰同账户的其它转账', () => {
    const state = buildState()
    const accountId = state.accounts[0].id
    const first = addTransfer(state, { accountId, direction: 'in', amount: 100, date: '2026-01-05' }, T4)
    const second = addTransfer(first, { accountId, direction: 'in', amount: 200, date: '2026-01-05' }, T4)
    const target = second.transfers?.[0]
    if (!target) throw new Error('用例准备失败：没有转账')

    const next = updateTransfer(second, { ...target, amount: 150 }, T5)

    expect(next.transfers?.[0].amount).toBe(150)
    expect(next.transfers?.[1]).toBe(second.transfers?.[1])
  })

  it('删除转账只写墓碑，不物理移除，也不动交易', () => {
    const state = buildState()
    const withTransfer = addTransfer(
      state,
      { accountId: state.accounts[0].id, direction: 'out', amount: 600, date: '2026-01-05' },
      T4,
    )
    const transferId = withTransfer.transfers?.[0].id ?? ''

    const next = deleteTransfer(withTransfer, transferId, T5)

    expect(next.transfers).toHaveLength(1)
    expect(next.transfers?.[0].deletedAt).toBe(T5)
    expect(next.transfers?.[0].updatedAt).toBe(T5)
    expect(next.transfers?.[0].amount).toBe(600)
    expect(next.transactions).toBe(withTransfer.transactions)
    expect(next.revision).toBe(withTransfer.revision + 1)
  })

  it('重复删除转账不覆盖首次墓碑时间', () => {
    const state = buildState()
    const withTransfer = addTransfer(
      state,
      { accountId: state.accounts[0].id, direction: 'in', amount: 600, date: '2026-01-05' },
      T4,
    )
    const transferId = withTransfer.transfers?.[0].id ?? ''

    const once = deleteTransfer(withTransfer, transferId, T4)
    const twice = deleteTransfer(once, transferId, T5)

    expect(twice.transfers?.[0].deletedAt).toBe(T4)
    expect(twice.transfers?.[0].updatedAt).toBe(T4)
  })
})

describe('账户费率', () => {
  /** 可选集合：用例里一律当数组读，省掉每处 `?? []` */
  function feeList(state: TradeState) {
    return state.feeConfigs ?? []
  }

  function feeInput(accountId: string): AccountFeeInput {
    return {
      accountId,
      commissionIncludesRegFee: true,
      buy: { commissionRateBp: 2.5, minCommission: 5, transferFee: true },
      sell: { commissionRateBp: 2.5, minCommission: 5, transferFee: true, stampDuty: true },
    }
  }

  it('保存后写入一份配置：UUID、审计字段、revision 前进', () => {
    const state = buildState()
    const accountId = state.accounts[0].id
    const next = saveFeeConfig(state, feeInput(accountId), T4)

    expect(feeList(next)).toHaveLength(1)
    expect(feeList(next)[0].id).toMatch(UUID_V4)
    expect(feeList(next)[0].accountId).toBe(accountId)
    expect(feeList(next)[0].createdAt).toBe(T4)
    expect(feeList(next)[0].buy.minCommission).toBe(5)
    expect(feeList(next)[0].sell.stampDuty).toBe(true)
    expect(next.revision).toBe(state.revision + 1)
  })

  it('同一账户再存一次是改写那一份，不会变成两份', () => {
    const state = buildState()
    const accountId = state.accounts[0].id
    const once = saveFeeConfig(state, feeInput(accountId), T4)
    const id = feeList(once)[0].id

    const twice = saveFeeConfig(
      once,
      {
        ...feeInput(accountId),
        commissionIncludesRegFee: false,
        buy: { commissionRateBp: 1.2, minCommission: 0, transferFee: false },
      },
      T5,
    )

    expect(feeList(twice)).toHaveLength(1)
    expect(feeList(twice)[0].id).toBe(id)
    expect(feeList(twice)[0].createdAt).toBe(T4)
    expect(feeList(twice)[0].updatedAt).toBe(T5)
    expect(feeList(twice)[0].buy.commissionRateBp).toBe(1.2)
    expect(feeList(twice)[0].buy.transferFee).toBe(false)
    // 没动的那一侧保持原值
    expect(feeList(twice)[0].sell.commissionRateBp).toBe(2.5)
    expect(feeList(twice)[0].commissionIncludesRegFee).toBe(false)
  })

  it('不同账户各自一份配置', () => {
    const state = addAccount(buildState(), '第二账户', T4)
    const [first, second] = state.accounts
    const withFirst = saveFeeConfig(state, feeInput(first.id), T4)
    const both = saveFeeConfig(withFirst, feeInput(second.id), T5)

    expect(feeList(both)).toHaveLength(2)
    expect(feeList(both).map((item) => item.accountId)).toEqual([first.id, second.id])
  })

  it('删除账户时费率配置一并写墓碑，不留下能算的配置', () => {
    const state = buildState()
    const accountId = state.accounts[0].id
    const withFee = saveFeeConfig(state, feeInput(accountId), T4)

    const next = deleteAccount(withFee, accountId, T5)

    expect(feeList(next)).toHaveLength(1)
    expect(feeList(next)[0].deletedAt).toBe(T5)
  })

  it('删除后再保存会复活原来那一份，不产生两条同账户记录', () => {
    const state = buildState()
    const accountId = state.accounts[0].id
    const withFee = saveFeeConfig(state, feeInput(accountId), T4)
    const id = feeList(withFee)[0].id
    const deleted = deleteAccount(withFee, accountId, T5)

    const revived = saveFeeConfig(deleted, feeInput(accountId), T5)

    expect(feeList(revived)).toHaveLength(1)
    expect(feeList(revived)[0].id).toBe(id)
    expect(feeList(revived)[0].deletedAt).toBeUndefined()
  })
})
