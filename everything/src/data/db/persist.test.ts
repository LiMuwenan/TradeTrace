import { describe, expect, it } from 'vitest'

import type { Db } from './types'
import type { TradeState } from '../types'
import { sampleState } from './fixtures'
import { addTransaction, addTransfer, deleteTransfer, saveFeeConfig, updateTransfer } from '../state'
import { diffState, isNoopChange } from './diff'
import { readStoredMeta, readTradeState } from './load'
import { applyChangeSet, countOrphans, importFullState, importIfEmpty, writeTradeState } from './persist'
import { countRows, freshDb } from './test-helpers'

async function readMeta(
  db: Awaited<ReturnType<typeof freshDb>>,
): Promise<{ device_id: string; revision: number } | undefined> {
  const rows = await db.getAllAsync<{ device_id: string; revision: number }>(
    'SELECT device_id, revision FROM meta WHERE id = 1',
  )
  return rows[0]
}

async function imported() {
  const db = await freshDb()
  await importFullState(db, sampleState())
  return db
}

describe('importFullState', () => {
  it('各表的行数与 state 一一对应，meta 记录版本信息', async () => {
    const state = sampleState()
    const db = await freshDb()
    await importFullState(db, state)

    expect(await countRows(db, 'accounts')).toBe(state.accounts.length)
    expect(await countRows(db, 'stocks')).toBe(state.stocks.length)
    expect(await countRows(db, 'transactions')).toBe(state.transactions.length)
    expect(await countRows(db, 't_trades')).toBe(state.tTrades.length)
    expect(await countRows(db, 'transfers')).toBe(state.transfers?.length ?? 0)
    expect(await countRows(db, 'account_fees')).toBe(state.feeConfigs?.length ?? 0)
    expect(await countRows(db, 'meta')).toBe(1)

    const meta = await readMeta(db)
    expect(meta?.device_id).toBe(state.deviceId)
    expect(meta?.revision).toBe(state.revision)
    db.close()
  })

  it('读回来的 state 与写进去的完全一致（含费率配置）', async () => {
    const state = sampleState()
    const db = await freshDb()
    await importFullState(db, state)

    expect(await readTradeState(db)).toEqual(state)
    db.close()
  })

  it('重复导入同一份数据不会产生重复行', async () => {
    const state = sampleState()
    const db = await imported()
    await importFullState(db, state)

    expect(await countRows(db, 'transactions')).toBe(state.transactions.length)
    expect(await countRows(db, 'meta')).toBe(1)
    db.close()
  })

  it('历史数据有孤儿行时仍能导入，并如实报数', async () => {
    const state = sampleState()
    const orphan: TradeState = {
      ...state,
      stocks: [
        ...state.stocks,
        {
          id: 'stk-orphan',
          accountId: 'acc-missing',
          name: '孤儿股票',
          code: '000001',
          createdAt: '2026-11-01T00:00:00.000Z',
          updatedAt: '2026-11-01T00:00:00.000Z',
        },
      ],
    }

    const db = await freshDb()
    const summary = await importFullState(db, orphan)

    expect(await countRows(db, 'stocks')).toBe(orphan.stocks.length)
    expect(summary.stocks).toBe(1)
    expect(summary.transactions).toBe(0)
    db.close()
  })
})

describe('importIfEmpty', () => {
  it('空库时导入，再次调用直接跳过', async () => {
    const db = await freshDb()
    const state = sampleState()

    expect(await importIfEmpty(db, state)).not.toBeNull()
    expect(await countRows(db, 'transactions')).toBe(state.transactions.length)

    expect(await importIfEmpty(db, state)).toBeNull()
    expect(await countRows(db, 'transactions')).toBe(state.transactions.length)
    db.close()
  })

  it('meta 已存在但业务表被清空时也不重复导入', async () => {
    const db = await freshDb()
    const state = sampleState()
    await importIfEmpty(db, state)
    // 外键开着，清空业务表要按依赖顺序来；这里为了造「空但已迁移」的场景临时关掉
    await db.execAsync('PRAGMA foreign_keys = OFF')
    await db.execAsync('DELETE FROM accounts')
    await db.execAsync('PRAGMA foreign_keys = ON')

    expect(await importIfEmpty(db, state)).toBeNull()
    expect(await countRows(db, 'accounts')).toBe(0)
    db.close()
  })
})

describe('writeTradeState', () => {
  it('幂等：整份重复写两次，行数与内容都不变', async () => {
    const state = sampleState()
    const db = await imported()

    await writeTradeState(db, state)
    await writeTradeState(db, state)

    expect(await countRows(db, 'transactions')).toBe(state.transactions.length)
    expect(await countRows(db, 'meta')).toBe(1)
    db.close()
  })

  it('把改动反映到库里：改名、加墓碑、涨 revision', async () => {
    const state = sampleState()
    const db = await imported()

    const next: TradeState = {
      ...state,
      revision: 8,
      updatedAt: '2026-11-04T00:00:00.000Z',
      accounts: state.accounts.map((account, index) =>
        index === 0
          ? { ...account, name: '改名后的账户', updatedAt: '2026-11-04T00:00:00.000Z' }
          : account,
      ),
      transactions: state.transactions.map((trade, index) =>
        index === 1 ? { ...trade, deletedAt: '2026-11-04T00:00:00.000Z' } : trade,
      ),
    }

    await writeTradeState(db, next)

    const account = await db.getAllAsync<{ name: string }>(
      'SELECT name FROM accounts WHERE id = ?',
      ['acc-1'],
    )
    expect(account[0]?.name).toBe('改名后的账户')

    const tombstone = await db.getAllAsync<{ deleted_at: string | null }>(
      'SELECT deleted_at FROM transactions WHERE id = ?',
      ['tx-2'],
    )
    expect(tombstone[0]?.deleted_at).toBe('2026-11-04T00:00:00.000Z')

    expect((await readMeta(db))?.revision).toBe(8)
    expect(await countRows(db, 'accounts')).toBe(next.accounts.length)
    db.close()
  })

  it('费率配置从 state 里消失时，库里那一行也被删掉', async () => {
    const state = sampleState()
    const db = await imported()
    expect(await countRows(db, 'account_fees')).toBe(state.feeConfigs?.length ?? 0)

    await writeTradeState(db, { ...state, feeConfigs: (state.feeConfigs ?? []).slice(0, 1) })

    expect(await countRows(db, 'account_fees')).toBe(1)
    db.close()
  })

  it('state 里消失的实体会从库中删掉，库与 state 保持一致', async () => {
    const state = sampleState()
    const db = await imported()
    expect(await countRows(db, 't_trades')).toBe(1)

    const next: TradeState = {
      ...state,
      transactions: state.transactions.slice(0, 1),
      tTrades: [],
    }
    await writeTradeState(db, next)

    expect(await countRows(db, 'transactions')).toBe(1)
    expect(await countRows(db, 't_trades')).toBe(0)
    expect(await countRows(db, 'accounts')).toBe(next.accounts.length)
    db.close()
  })

  it('转账随 state 一起落库，含墓碑与备注', async () => {
    const state = sampleState()
    const db = await imported()

    const rows = await db.getAllAsync<{
      id: string
      direction: string
      amount: number
      note: string | null
      deleted_at: string | null
    }>('SELECT id, direction, amount, note, deleted_at FROM transfers ORDER BY rowid')

    expect(rows.map((row) => row.id)).toEqual(['tr-1', 'tr-2'])
    expect(rows[0]).toEqual({
      id: 'tr-1',
      direction: 'in',
      amount: 50000,
      note: '工资卡转入',
      deleted_at: null,
    })
    expect(rows[1]?.direction).toBe('out')
    expect(rows[1]?.deleted_at).not.toBeNull()
    expect(await countRows(db, 'transfers')).toBe(state.transfers?.length ?? 0)
    db.close()
  })

  it('增量写入只写变化的那条转账，其余转账行不动', async () => {
    const state = sampleState()
    const db = await imported()

    const next = addTransfer(
      state,
      { accountId: 'acc-1', direction: 'in', amount: 8888, date: '2026-11-06' },
      '2026-11-06T00:00:00.000Z',
    )
    await applyChangeSet(db, diffState(state, next))

    expect(await countRows(db, 'transfers')).toBe(3)
    const added = await db.getAllAsync<{ amount: number; direction: string }>(
      'SELECT amount, direction FROM transfers WHERE id = ?',
      [next.transfers?.[2]?.id ?? ''],
    )
    expect(added[0]).toEqual({ amount: 8888, direction: 'in' })
    db.close()
  })

  it('编辑转账后增量写入新的金额与备注，不新增行', async () => {
    const state = sampleState()
    const db = await imported()
    const target = state.transfers?.[0]
    if (!target) throw new Error('用例准备失败：样例数据里没有转账')

    const next = updateTransfer(
      state,
      { ...target, direction: 'out', amount: 3000.5, note: '改过的一笔' },
      '2026-11-07T00:00:00.000Z',
    )
    await applyChangeSet(db, diffState(state, next))

    expect(await countRows(db, 'transfers')).toBe(state.transfers?.length ?? 0)
    const rows = await db.getAllAsync<{
      amount: number
      direction: string
      note: string | null
      updated_at: string
      deleted_at: string | null
    }>('SELECT amount, direction, note, updated_at, deleted_at FROM transfers WHERE id = ?', [
      target.id,
    ])
    expect(rows[0]).toEqual({
      amount: 3000.5,
      direction: 'out',
      note: '改过的一笔',
      updated_at: '2026-11-07T00:00:00.000Z',
      deleted_at: null,
    })
    db.close()
  })

  it('删除转账只落墓碑，行还在库里', async () => {
    const state = sampleState()
    const db = await imported()
    const target = state.transfers?.[0]
    if (!target) throw new Error('用例准备失败：样例数据里没有转账')

    const next = deleteTransfer(state, target.id, '2026-11-08T00:00:00.000Z')
    await applyChangeSet(db, diffState(state, next))

    expect(await countRows(db, 'transfers')).toBe(state.transfers?.length ?? 0)
    const rows = await db.getAllAsync<{ amount: number; deleted_at: string | null }>(
      'SELECT amount, deleted_at FROM transfers WHERE id = ?',
      [target.id],
    )
    expect(rows[0]?.amount).toBe(target.amount)
    expect(rows[0]?.deleted_at).toBe('2026-11-08T00:00:00.000Z')
    db.close()
  })

  it('state 里消失的转账会从库里删掉（pruneMissing）', async () => {
    const state = sampleState()
    const db = await imported()
    expect(await countRows(db, 'transfers')).toBe(2)

    const next: TradeState = { ...state, transfers: [] }
    await writeTradeState(db, next)

    expect(await countRows(db, 'transfers')).toBe(0)
    expect(await countRows(db, 'accounts')).toBe(next.accounts.length)
    db.close()
  })

  it('中途失败时整批回滚，库内不出现半更新', async () => {
    const state = sampleState()
    const db = await freshDb()

    const broken: TradeState = {
      ...state,
      transactions: [{ ...state.transactions[0], type: '转账' as never }],
    }

    await expect(writeTradeState(db, broken)).rejects.toThrow(/CHECK/i)

    expect(await countRows(db, 'accounts')).toBe(0)
    expect(await countRows(db, 'stocks')).toBe(0)
    expect(await countRows(db, 'transactions')).toBe(0)
    expect(await countRows(db, 'meta')).toBe(0)
    db.close()
  })
})

describe('countOrphans', () => {
  it('干净数据没有孤儿', async () => {
    const db = await imported()
    expect(await countOrphans(db)).toEqual({
      stocks: 0,
      transactions: 0,
      tTrades: 0,
      transfers: 0,
    })
    db.close()
  })

  it('悬空的做T关联被计数', async () => {
    const state = sampleState()
    const db = await imported()

    // 外键开着插不进悬空行，这正是「关外键导入 + 事后报数」要处理的场景
    await db.execAsync('PRAGMA foreign_keys = OFF')
    await db.runAsync(
      'INSERT INTO t_trades (id, buy_transaction_id, sell_transaction_id, shares, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)',
      ['tt-orphan', 'tx-missing', 'tx-3', 10, '2026-11-01T00:00:00.000Z', '2026-11-01T00:00:00.000Z'],
    )
    await db.execAsync('PRAGMA foreign_keys = ON')

    const summary = await countOrphans(db)
    expect(summary.tTrades).toBe(1)
    expect(await countRows(db, 't_trades')).toBe(state.tTrades.length + 1)
    db.close()
  })
})

describe('孤儿行与写入外键策略', () => {
  const orphanStock = {
    id: 'stk-orphan',
    accountId: 'acc-missing',
    name: '孤儿股票',
    code: '000001',
    createdAt: '2026-11-01T00:00:00.000Z',
    updatedAt: '2026-11-01T00:00:00.000Z',
  }

  it('库里有孤儿行时，后续全量写入不会因外键失败（回归：ON CONFLICT 也会校验外键）', async () => {
    const state: TradeState = {
      ...sampleState(),
      stocks: [...sampleState().stocks, orphanStock],
    }
    const db = await freshDb()
    await importFullState(db, state)

    await expect(writeTradeState(db, state)).resolves.toBeUndefined()
    await expect(writeTradeState(db, state)).resolves.toBeUndefined()

    expect(await countRows(db, 'stocks')).toBe(state.stocks.length)
    db.close()
  })

  it('变更集写入时同样不受孤儿行影响（回归）', async () => {
    const base = sampleState()
    const state: TradeState = {
      ...base,
      stocks: [...base.stocks, orphanStock],
    }
    const db = await freshDb()
    await importFullState(db, state)

    // 给孤儿股票改名 → 它进了 updates，落库时会碰外键
    const next: TradeState = {
      ...state,
      revision: state.revision + 1,
      stocks: state.stocks.map((stock) =>
        stock.id === orphanStock.id ? { ...stock, name: '孤儿改名' } : stock,
      ),
    }
    await expect(applyChangeSet(db, diffState(state, next))).resolves.toBeUndefined()

    const rows = await db.getAllAsync<{ name: string }>('SELECT name FROM stocks WHERE id = ?', [
      orphanStock.id,
    ])
    expect(rows[0]?.name).toBe('孤儿改名')
    db.close()
  })

  it('写入结束后外键恢复强制：再插孤儿行会被拒绝', async () => {
    const db = await freshDb()
    await importFullState(db, sampleState())
    await writeTradeState(db, sampleState())

    await expect(
      db.runAsync(
        'INSERT INTO t_trades (id, buy_transaction_id, sell_transaction_id, shares, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)',
        ['tt-x', 'tx-missing', 'tx-3', 1, '2026-11-01T00:00:00.000Z', '2026-11-01T00:00:00.000Z'],
      ),
    ).rejects.toThrow(/FOREIGN KEY/i)
    db.close()
  })
})

describe('applyChangeSet：只写变化的行', () => {
  const NOW = '2026-12-01T00:00:00.000Z'

  /** 包一层统计语句条数，用来证明写入量不随数据总量增长 */
  function counting(db: NodeDbLike) {
    let statements = 0
    const wrapped: Db = {
      execAsync: (sql) => db.execAsync(sql),
      runAsync: (sql, params) => {
        statements += 1
        return db.runAsync(sql, params)
      },
      getAllAsync: (sql, params) => db.getAllAsync(sql, params),
      withTransactionAsync: (work) => db.withTransactionAsync(work),
    }
    return { db: wrapped, statements: () => statements }
  }

  type NodeDbLike = Awaited<ReturnType<typeof freshDb>>

  function bigState(rows: number): TradeState {
    const base = sampleState()
    const at = '2026-11-01T00:00:00.000Z'
    const bulk = Array.from({ length: rows }, (_, index) => ({
      id: `tx-bulk-${index}`,
      stockId: 'stk-1',
      date: '2026-11-01',
      price: 10,
      shares: 100,
      commission: 0,
      type: '买入' as const,
      source: 'manual' as const,
      dedupeKey: `bulk-${index}`,
      createdAt: at,
      updatedAt: at,
    }))
    return { ...base, transactions: [...base.transactions, ...bulk] }
  }

  it('变更集落库后与内存 state 一致', async () => {
    const state = sampleState()
    const db = await freshDb()
    await importFullState(db, state)

    const next = addTransaction(
      state,
      { stockId: 'stk-1', date: '2026-12-01', price: 12, shares: 300, commission: 2, type: '买入' },
      NOW,
    )
    await applyChangeSet(db, diffState(state, next))

    expect(await countRows(db, 'transactions')).toBe(next.transactions.length)
    expect(await readStoredMeta(db)).toEqual({
      deviceId: next.deviceId,
      revision: next.revision,
      updatedAt: next.updatedAt,
    })
    db.close()
  })

  it('空变更集不发任何写语句', async () => {
    const state = sampleState()
    const db = await freshDb()
    await importFullState(db, state)

    const change = diffState(state, state)
    expect(isNoopChange(change)).toBe(true)

    const { db: wrapped, statements } = counting(db)
    await applyChangeSet(wrapped, change)
    expect(statements()).toBe(0)
    db.close()
  })

  it('写入语句数与数据总量无关：100 条与 10000 条都是 2 条', async () => {
    const counts: number[] = []

    for (const rows of [100, 10000]) {
      const state = bigState(rows)
      const db = await freshDb()
      await importFullState(db, state)

      const next = addTransaction(
        state,
        { stockId: 'stk-1', date: '2026-12-01', price: 12, shares: 300, commission: 2, type: '买入' },
        NOW,
      )
      const { db: wrapped, statements } = counting(db)
      await applyChangeSet(wrapped, diffState(state, next))

      expect(await countRows(db, 'transactions')).toBe(next.transactions.length)
      counts.push(statements())
      db.close()
    }

    // 两个规模下的语句条数必须相同——这就是「写入量不随数据总量增长」
    expect(counts).toEqual([2, 2])
  })

  it('同一变更集连跑两次结果相同（第二次 delete 只是影响 0 行）', async () => {
    const state = sampleState()
    const db = await freshDb()
    await importFullState(db, state)

    const next: TradeState = { ...state, revision: state.revision + 1, tTrades: [] }
    const change = diffState(state, next)

    await applyChangeSet(db, change)
    const afterFirst = await countRows(db, 't_trades')
    await applyChangeSet(db, change)

    expect(afterFirst).toBe(0)
    expect(await countRows(db, 't_trades')).toBe(0)
    expect(await countRows(db, 'transactions')).toBe(next.transactions.length)
    db.close()
  })

  it('保存费率只写 1 条 upsert 加 1 条 meta，不碰其他表', async () => {
    const state = sampleState()
    const db = await freshDb()
    await importFullState(db, state)

    const next = saveFeeConfig(
      state,
      {
        accountId: 'acc-1',
        commissionIncludesRegFee: false,
        buy: { commissionRateBp: 1.2, minCommission: 0, transferFee: true },
        sell: { commissionRateBp: 1.2, minCommission: 0, transferFee: true, stampDuty: true },
      },
      NOW,
    )
    const change = diffState(state, next)
    expect(change.accounts.inserts).toHaveLength(0)
    expect(change.transactions.updates).toHaveLength(0)

    const { db: wrapped, statements } = counting(db)
    await applyChangeSet(wrapped, change)

    expect(statements()).toBe(2)
    const rows = await db.getAllAsync<{ buy_commission_bp: number; commission_includes_reg_fee: number }>(
      'SELECT buy_commission_bp, commission_includes_reg_fee FROM account_fees WHERE account_id = ?',
      ['acc-1'],
    )
    expect(rows).toEqual([{ buy_commission_bp: 1.2, commission_includes_reg_fee: 0 }])
    expect(await countRows(db, 'account_fees')).toBe(state.feeConfigs?.length ?? 0)
    db.close()
  })

  it('墓碑只更新那一行，不改动相邻行', async () => {
    const state = sampleState()
    const db = await freshDb()
    await importFullState(db, state)

    const next: TradeState = {
      ...state,
      revision: state.revision + 1,
      updatedAt: NOW,
      transactions: state.transactions.map((trade) =>
        trade.id === 'tx-2' ? { ...trade, deletedAt: NOW } : trade,
      ),
    }
    await applyChangeSet(db, diffState(state, next))

    const rows = await db.getAllAsync<{ id: string; deleted_at: string | null }>(
      'SELECT id, deleted_at FROM transactions ORDER BY id',
    )
    expect(rows.find((row) => row.id === 'tx-2')?.deleted_at).toBe(NOW)
    expect(rows.find((row) => row.id === 'tx-1')?.deleted_at).toBeNull()
    db.close()
  })

  it('变更集里的 delete 会真的把行删掉', async () => {
    const state = sampleState()
    const db = await freshDb()
    await importFullState(db, state)

    const next: TradeState = { ...state, revision: state.revision + 1, tTrades: [] }
    await applyChangeSet(db, diffState(state, next))

    expect(await countRows(db, 't_trades')).toBe(0)
    db.close()
  })
})
