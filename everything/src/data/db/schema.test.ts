import { describe, expect, it } from 'vitest'

import type { TransactionTrade } from '../types'
import { sampleState } from './fixtures'
import { transactionParams } from './mappers'
import { openNodeDatabase } from './node-adapter'
import { UPSERT_TRANSACTION, importFullState } from './persist'
import { SCHEMA_VERSION, ensureSchema } from './schema'

async function userVersion(db: Awaited<ReturnType<typeof openNodeDatabase>>): Promise<number> {
  const rows = await db.getAllAsync<{ user_version: number }>('PRAGMA user_version')
  return rows[0]?.user_version ?? 0
}

async function tableCount(db: Awaited<ReturnType<typeof openNodeDatabase>>, table: string) {
  const rows = await db.getAllAsync<{ n: number }>(`SELECT COUNT(*) AS n FROM ${table}`)
  return rows[0]?.n ?? 0
}

describe('ensureSchema', () => {
  it('建表并把 user_version 推进到当前版本', async () => {
    const db = openNodeDatabase()
    expect(await userVersion(db)).toBe(0)

    await ensureSchema(db)

    expect(await userVersion(db)).toBe(SCHEMA_VERSION)
    for (const table of ['meta', 'accounts', 'stocks', 'transactions', 't_trades']) {
      expect(await tableCount(db, table)).toBe(0)
    }
    db.close()
  })

  it('重复调用不重建表、不报错', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await ensureSchema(db)
    expect(await userVersion(db)).toBe(SCHEMA_VERSION)
    db.close()
  })

  it('已经建好的表再次 ensureSchema 时保留既有数据', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await db.runAsync('INSERT INTO accounts (id, name, created_at, updated_at) VALUES (?, ?, ?, ?)', [
      'acc-keep',
      '保留',
      '2026-11-01T00:00:00.000Z',
      '2026-11-01T00:00:00.000Z',
    ])

    await ensureSchema(db)

    expect(await tableCount(db, 'accounts')).toBe(1)
    db.close()
  })

  it('交易的 type 只接受三种取值', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await importFullState(db, sampleState())
    const trade = { ...sampleState().transactions[0], id: 'tx-bad-type', type: '转账' }
    await expect(
      db.runAsync(UPSERT_TRANSACTION, transactionParams(trade as unknown as TransactionTrade)),
    ).rejects.toThrow(/CHECK/i)
    db.close()
  })

  it('交易的 source 只接受三种取值', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await importFullState(db, sampleState())
    const trade = { ...sampleState().transactions[0], id: 'tx-bad-source', source: '手工' }
    await expect(
      db.runAsync(UPSERT_TRANSACTION, transactionParams(trade as unknown as TransactionTrade)),
    ).rejects.toThrow(/CHECK/i)
    db.close()
  })

  it('外键拦住指向不存在股票的流水', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await importFullState(db, sampleState())
    const trade = { ...sampleState().transactions[0], id: 'tx-orphan', stockId: 'stk-missing' }
    await expect(
      db.runAsync(UPSERT_TRANSACTION, transactionParams(trade)),
    ).rejects.toThrow(/FOREIGN KEY/i)
    db.close()
  })
})
