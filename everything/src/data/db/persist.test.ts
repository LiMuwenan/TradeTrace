import { describe, expect, it } from 'vitest'

import type { TradeState } from '../types'
import { sampleState } from './fixtures'
import { openNodeDatabase } from './node-adapter'
import { countOrphans, importFullState, importIfEmpty, mirrorState } from './persist'
import { ensureSchema } from './schema'

type NodeDb = ReturnType<typeof openNodeDatabase>

/** 与生产一致：先建表再写入（`getDatabase()` 里做的就是这件事） */
async function freshDb(): Promise<NodeDb> {
  const db = openNodeDatabase()
  await ensureSchema(db)
  return db
}

async function count(db: NodeDb, table: string): Promise<number> {
  const rows = await db.getAllAsync<{ n: number }>(`SELECT COUNT(*) AS n FROM ${table}`)
  return rows[0]?.n ?? 0
}

async function readMeta(db: NodeDb): Promise<{ device_id: string; revision: number } | undefined> {
  const rows = await db.getAllAsync<{ device_id: string; revision: number }>(
    'SELECT device_id, revision FROM meta WHERE id = 1',
  )
  return rows[0]
}

async function imported(): Promise<NodeDb> {
  const db = await freshDb()
  await importFullState(db, sampleState())
  return db
}

describe('importFullState', () => {
  it('四张表的行数与 state 一一对应，meta 记录版本信息', async () => {
    const state = sampleState()
    const db = await freshDb()
    await importFullState(db, state)

    expect(await count(db, 'accounts')).toBe(state.accounts.length)
    expect(await count(db, 'stocks')).toBe(state.stocks.length)
    expect(await count(db, 'transactions')).toBe(state.transactions.length)
    expect(await count(db, 't_trades')).toBe(state.tTrades.length)
    expect(await count(db, 'meta')).toBe(1)

    const meta = await readMeta(db)
    expect(meta?.device_id).toBe(state.deviceId)
    expect(meta?.revision).toBe(state.revision)
    db.close()
  })

  it('重复导入同一份数据不会产生重复行', async () => {
    const state = sampleState()
    const db = await imported()
    await importFullState(db, state)

    expect(await count(db, 'transactions')).toBe(state.transactions.length)
    expect(await count(db, 'meta')).toBe(1)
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

    expect(await count(db, 'stocks')).toBe(orphan.stocks.length)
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
    expect(await count(db, 'transactions')).toBe(state.transactions.length)

    expect(await importIfEmpty(db, state)).toBeNull()
    expect(await count(db, 'transactions')).toBe(state.transactions.length)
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
    expect(await count(db, 'accounts')).toBe(0)
    db.close()
  })
})

describe('mirrorState', () => {
  it('幂等：整份重复写两次，行数与内容都不变', async () => {
    const state = sampleState()
    const db = await imported()

    await mirrorState(db, state)
    await mirrorState(db, state)

    expect(await count(db, 'transactions')).toBe(state.transactions.length)
    expect(await count(db, 'meta')).toBe(1)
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

    await mirrorState(db, next)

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
    expect(await count(db, 'accounts')).toBe(next.accounts.length)
    db.close()
  })

  it('中途失败时整批回滚，库内不出现半更新', async () => {
    const state = sampleState()
    const db = await freshDb()

    const broken: TradeState = {
      ...state,
      transactions: [{ ...state.transactions[0], type: '转账' as never }],
    }

    await expect(mirrorState(db, broken)).rejects.toThrow(/CHECK/i)

    expect(await count(db, 'accounts')).toBe(0)
    expect(await count(db, 'stocks')).toBe(0)
    expect(await count(db, 'transactions')).toBe(0)
    expect(await count(db, 'meta')).toBe(0)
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
    expect(await count(db, 't_trades')).toBe(state.tTrades.length + 1)
    db.close()
  })
})
