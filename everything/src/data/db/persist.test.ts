import { describe, expect, it } from 'vitest'

import type { TradeState } from '../types'
import { sampleState } from './fixtures'
import { countOrphans, importFullState, importIfEmpty, writeTradeState } from './persist'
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
  it('四张表的行数与 state 一一对应，meta 记录版本信息', async () => {
    const state = sampleState()
    const db = await freshDb()
    await importFullState(db, state)

    expect(await countRows(db, 'accounts')).toBe(state.accounts.length)
    expect(await countRows(db, 'stocks')).toBe(state.stocks.length)
    expect(await countRows(db, 'transactions')).toBe(state.transactions.length)
    expect(await countRows(db, 't_trades')).toBe(state.tTrades.length)
    expect(await countRows(db, 'meta')).toBe(1)

    const meta = await readMeta(db)
    expect(meta?.device_id).toBe(state.deviceId)
    expect(meta?.revision).toBe(state.revision)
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
    expect(await countOrphans(db)).toEqual({ stocks: 0, transactions: 0, tTrades: 0 })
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
