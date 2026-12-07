import { describe, expect, it } from 'vitest'

import type { TransactionTrade } from '../types'
import { sampleState } from './fixtures'
import { readTradeState } from './load'
import { accountFeeParams, transactionParams } from './mappers'
import { openNodeDatabase } from './node-adapter'
import { UPSERT_ACCOUNT_FEE, UPSERT_TRANSACTION, importFullState } from './persist'
import { SCHEMA_VERSION, ensureSchema } from './schema'
import { countRows, readUserVersion } from './test-helpers'

describe('ensureSchema', () => {
  it('建表并把 user_version 推进到当前版本', async () => {
    const db = openNodeDatabase()
    expect(await readUserVersion(db)).toBe(0)

    await ensureSchema(db)

    expect(await readUserVersion(db)).toBe(SCHEMA_VERSION)
    const tables = [
      'meta',
      'accounts',
      'stocks',
      'transactions',
      't_trades',
      'transfers',
      'account_fees',
    ] as const
    for (const table of tables) {
      expect(await countRows(db, table)).toBe(0)
    }
    db.close()
  })

  it('重复调用不重建表、不报错', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await ensureSchema(db)
    expect(await readUserVersion(db)).toBe(SCHEMA_VERSION)
    db.close()
  })

  it('老库（user_version=1、没有费率表）打开后补出费率表，原有数据不丢', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await importFullState(db, sampleState())

    // 还原成 01 号票时代的库：没有 account_fees，版本停在 1
    await db.execAsync('DROP TABLE account_fees')
    await db.execAsync('PRAGMA user_version = 1')

    await ensureSchema(db)

    expect(await readUserVersion(db)).toBe(SCHEMA_VERSION)
    expect(await countRows(db, 'account_fees')).toBe(0)
    expect(await countRows(db, 'transactions')).toBe(sampleState().transactions.length)

    const state = await readTradeState(db)
    expect(state?.accounts).toHaveLength(sampleState().accounts.length)
    expect(state?.feeConfigs).toEqual([])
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

    expect(await countRows(db, 'accounts')).toBe(1)
    db.close()
  })

  it('版本落后的老库打开后自动补表，原有数据一行不丢', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await importFullState(db, sampleState())
    // 还原成「01 版 App 写下的库」：没有 transfers 表，user_version 停在 1
    await db.execAsync('DROP TABLE transfers')
    await db.execAsync('PRAGMA user_version = 1')
    expect(await readUserVersion(db)).toBe(1)

    await ensureSchema(db)

    const state = sampleState()
    expect(await readUserVersion(db)).toBe(SCHEMA_VERSION)
    expect(await countRows(db, 'accounts')).toBe(state.accounts.length)
    expect(await countRows(db, 'stocks')).toBe(state.stocks.length)
    expect(await countRows(db, 'transactions')).toBe(state.transactions.length)
    expect(await countRows(db, 't_trades')).toBe(state.tTrades.length)
    expect(await countRows(db, 'transfers')).toBe(0)
    db.close()
  })

  it('版本 3 的老库打开后重算幂等键：带手续费的旧键被换成新键', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await importFullState(db, sampleState())
    // 还原成「幂等键还含手续费的 03 版库」
    await db.runAsync("UPDATE transactions SET dedupe_key = ? WHERE id = 'tx-1'", [
      '600519|2026-11-01|买入|100|1688.50|5.05',
    ])
    await db.execAsync('PRAGMA user_version = 3')

    await ensureSchema(db)

    expect(await readUserVersion(db)).toBe(SCHEMA_VERSION)
    const state = await readTradeState(db)
    expect(state?.transactions.find((item) => item.id === 'tx-1')?.dedupeKey).toBe(
      '600519|2026-11-01|买入|100|1688.50',
    )
    expect(await countRows(db, 'transactions')).toBe(sampleState().transactions.length)
    db.close()
  })

  it('转账的 direction 只接受 in / out', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await importFullState(db, sampleState())
    await expect(
      db.runAsync(
        'INSERT INTO transfers (id, account_id, direction, amount, date, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
        ['tr-bad', 'acc-1', '转入', 100, '2026-11-01', '2026-11-01T00:00:00.000Z', '2026-11-01T00:00:00.000Z'],
      ),
    ).rejects.toThrow(/CHECK/i)
    db.close()
  })

  it('转账金额必须为正：0 与负数被库层拦住', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await importFullState(db, sampleState())
    for (const amount of [0, -100]) {
      await expect(
        db.runAsync(
          'INSERT INTO transfers (id, account_id, direction, amount, date, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
          ['tr-zero', 'acc-1', 'in', amount, '2026-11-01', '2026-11-01T00:00:00.000Z', '2026-11-01T00:00:00.000Z'],
        ),
      ).rejects.toThrow(/CHECK/i)
    }
    db.close()
  })

  it('交易的 type 只接受三种取值', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await importFullState(db, sampleState())
    // 故意构造类型系统不允许的非法数据，验证库层的 CHECK 是真的在拦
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

  it('同一账户只允许一份费率配置（唯一索引兜底）', async () => {
    const db = openNodeDatabase()
    await ensureSchema(db)
    await importFullState(db, sampleState())

    const duplicate = { ...(sampleState().feeConfigs ?? [])[0], id: 'fee-dup' }
    await expect(db.runAsync(UPSERT_ACCOUNT_FEE, accountFeeParams(duplicate))).rejects.toThrow(
      /UNIQUE/i,
    )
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
