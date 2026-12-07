import { describe, expect, it } from 'vitest'

import { sampleState } from './fixtures'
import { readTradeState } from './load'
import { importFullState } from './persist'
import { rekeyTransactionDedupeKeys } from './rekey'
import type { TestDb } from './test-helpers'
import { freshDb } from './test-helpers'

/**
 * 幂等键迁移（ADR 0019）：版本 3 的库里存的是含手续费的六段键，
 * 开库时必须整表重算成五段，否则旧流水永远判不出重复。
 */

/** 把库里的键改写成「版本 3 的格式」：末尾补上手续费的两位小数 */
async function downgradeKeysToV3(db: TestDb): Promise<void> {
  const rows = await db.getAllAsync<{ id: string; dedupe_key: string; commission: number }>(
    'SELECT id, dedupe_key, commission FROM transactions',
  )
  for (const row of rows) {
    // 股息行的旧格式本来就不含手续费，只改买卖
    const isDividend = row.dedupe_key.includes('|股息|')
    const oldKey = isDividend ? row.dedupe_key : `${row.dedupe_key}|${row.commission.toFixed(2)}`
    await db.runAsync('UPDATE transactions SET dedupe_key = ? WHERE id = ?', [oldKey, row.id])
  }
  await db.execAsync('PRAGMA user_version = 3')
}

async function keysById(db: TestDb): Promise<Record<string, string>> {
  const rows = await db.getAllAsync<{ id: string; dedupe_key: string }>(
    'SELECT id, dedupe_key FROM transactions ORDER BY id',
  )
  return Object.fromEntries(rows.map((row) => [row.id, row.dedupe_key]))
}

describe('rekeyTransactionDedupeKeys', () => {
  it('版本 3 的六段旧键全部重算成不含手续费的新键', async () => {
    const db = await freshDb()
    await importFullState(db, sampleState())
    await downgradeKeysToV3(db)
    expect((await keysById(db))['tx-1']).toBe('600519|2026-11-01|买入|100|1688.50|5.05')

    const changed = await rekeyTransactionDedupeKeys(db)

    expect(changed).toBe(2) // 买入与卖出，股息行本来就是新格式
    expect(await keysById(db)).toEqual({
      'tx-1': '600519|2026-11-01|买入|100|1688.50',
      'tx-2': '600519|2026-11-02|股息|0|-12.50',
      'tx-3': '300750|2026-11-03|卖出|-50|210.25',
    })
    db.close()
  })

  it('重算是幂等的：再跑一次改动为 0，键不变', async () => {
    const db = await freshDb()
    await importFullState(db, sampleState())
    await downgradeKeysToV3(db)
    await rekeyTransactionDedupeKeys(db)
    const afterFirst = await keysById(db)

    const changedAgain = await rekeyTransactionDedupeKeys(db)

    expect(changedAgain).toBe(0)
    expect(await keysById(db)).toEqual(afterFirst)
    db.close()
  })

  it('全新库（新键）上跑一遍是空操作', async () => {
    const db = await freshDb()
    await importFullState(db, sampleState())

    expect(await rekeyTransactionDedupeKeys(db)).toBe(0)
    db.close()
  })

  it('股票没有代码时按归一名称兜底，已写墓碑的股票也照算', async () => {
    const state = sampleState()
    state.stocks[0] = { ...state.stocks[0], name: 'XD贵州茅台', code: '' }
    state.stocks[1] = { ...state.stocks[1], deletedAt: '2026-11-02T02:00:00.000Z' }
    const db = await freshDb()
    await importFullState(db, state)
    await db.execAsync(
      "UPDATE transactions SET dedupe_key = 'stale' WHERE id IN ('tx-1', 'tx-3')",
    )

    await rekeyTransactionDedupeKeys(db)

    const keys = await keysById(db)
    expect(keys['tx-1']).toBe('贵州茅台|2026-11-01|买入|100|1688.50')
    expect(keys['tx-3']).toBe('300750|2026-11-03|卖出|-50|210.25')
    db.close()
  })

  it('找不到股票的孤儿行原样保留，不降级成「无股票」键', async () => {
    const db = await freshDb()
    await importFullState(db, sampleState())
    // 孤儿行只能绕开外键写入（同步下来的库可能带这种脏数据，见 persist.countOrphans）
    await db.execAsync('PRAGMA foreign_keys = OFF')
    await db.runAsync(
      `INSERT INTO transactions
         (id, stock_id, date, price, shares, commission, type, source, dedupe_key, created_at, updated_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      [
        'tx-orphan',
        'stk-missing',
        '2026-11-01',
        10,
        100,
        5,
        '买入',
        'manual',
        '600519|2026-11-01|买入|100|10.00|5.00',
        '2026-11-01T00:00:00.000Z',
        '2026-11-01T00:00:00.000Z',
      ],
    )
    await db.execAsync('PRAGMA foreign_keys = ON')

    await rekeyTransactionDedupeKeys(db)

    const keys = await keysById(db)
    // 股票身份丢了就只剩 `|日期|类型|股数|价格`，不同股票的同类交易会互相撞上
    expect(keys['tx-orphan']).toBe('600519|2026-11-01|买入|100|10.00|5.00')
    expect(keys['tx-1']).toBe('600519|2026-11-01|买入|100|1688.50')
    db.close()
  })

  it('只改 dedupe_key：updated_at 与其余字段原样保留', async () => {
    const db = await freshDb()
    await importFullState(db, sampleState())
    const before = await readTradeState(db)
    await downgradeKeysToV3(db)
    await db.runAsync("UPDATE transactions SET updated_at = '2026-11-09T00:00:00.000Z' WHERE id = 'tx-1'")

    await rekeyTransactionDedupeKeys(db)

    const after = await readTradeState(db)
    const beforeTx = before?.transactions.find((item) => item.id === 'tx-1')
    const afterTx = after?.transactions.find((item) => item.id === 'tx-1')
    expect(afterTx?.dedupeKey).toBe('600519|2026-11-01|买入|100|1688.50')
    expect(afterTx?.updatedAt).toBe('2026-11-09T00:00:00.000Z')
    expect(afterTx?.note).toBe(beforeTx?.note)
    expect(afterTx?.sourceRef).toEqual(beforeTx?.sourceRef)
    db.close()
  })
})
