import { describe, expect, it } from 'vitest'

import { migrateTemplateIds } from './migrate-template-id'
import { SCHEMA_VERSION, ensureSchema } from './schema'
import { freshDb, readUserVersion } from './test-helpers'
import type { Db } from './types'

/** 外键立得住的账户与股票；标识迁移不看这两张表，只为插入流水 */
async function seedParents(db: Db): Promise<void> {
  await db.runAsync(
    `INSERT INTO accounts (id, name, created_at, updated_at) VALUES ('acc-1', '浙商', 't', 't')`,
  )
  await db.runAsync(
    `INSERT INTO stocks (id, account_id, name, code, created_at, updated_at)
     VALUES ('stock-1', 'acc-1', '工商银行', '601398', 't', 't')`,
  )
}

async function seedTransaction(db: Db, id: string, sourceRef: string | null): Promise<void> {
  await db.runAsync(
    `INSERT INTO transactions
       (id, stock_id, date, time, price, shares, commission, type, dividend, source, source_ref,
        dedupe_key, note, created_at, updated_at)
     VALUES (?, 'stock-1', '2026-12-04', '10:05', 12.34, 100, 5, '买入', NULL, 'ocr', ?, ?,
             NULL, '2026-12-04T00:00:00Z', '2026-12-04T00:00:00Z')`,
    [id, sourceRef, `key-${id}`],
  )
}

async function rawRefOf(db: Db, id: string): Promise<string> {
  const rows = await db.getAllAsync<{ source_ref: string }>(
    'SELECT source_ref FROM transactions WHERE id = ?',
    [id],
  )
  return rows[0].source_ref
}

async function refOf(db: Db, id: string): Promise<Record<string, unknown>> {
  return JSON.parse(await rawRefOf(db, id))
}

describe('migrateTemplateIds', () => {
  it('两个旧标识都归一到 ths_statement_v1，其余溯源字段一个不丢', async () => {
    const db = await freshDb()
    await seedParents(db)
    await seedTransaction(db, 't1', JSON.stringify({ imageHash: 'h1', templateId: 'ths_zheshang_v1', lineNo: 3 }))
    await seedTransaction(
      db,
      't2',
      JSON.stringify({ imageHash: 'h2', templateId: 'ths_generic_v1', lineNo: 5, batchId: 'b1' }),
    )
    await seedTransaction(db, 't3', JSON.stringify({ imageHash: 'h3', templateId: 'manual' }))

    expect(await migrateTemplateIds(db)).toBe(2)

    expect(await refOf(db, 't1')).toEqual({ imageHash: 'h1', templateId: 'ths_statement_v1', lineNo: 3 })
    expect(await refOf(db, 't2')).toEqual({
      imageHash: 'h2',
      templateId: 'ths_statement_v1',
      lineNo: 5,
      batchId: 'b1',
    })
    // 不是这两个旧值的一概不动
    expect(await refOf(db, 't3')).toEqual({ imageHash: 'h3', templateId: 'manual' })
  })

  it('坏 JSON 与陌生标识原样留着，不替它猜一个新值', async () => {
    const db = await freshDb()
    await seedParents(db)
    await seedTransaction(db, 'bad', '{not json')
    await seedTransaction(db, 'other', JSON.stringify({ imageHash: 'h', templateId: 'ths_v9_hypothetical' }))

    expect(await migrateTemplateIds(db)).toBe(0)

    expect(await rawRefOf(db, 'bad')).toBe('{not json')
    expect(await refOf(db, 'other')).toEqual({ imageHash: 'h', templateId: 'ths_v9_hypothetical' })
  })

  it('重跑不再改动：改过的行不再命中', async () => {
    const db = await freshDb()
    await seedParents(db)
    await seedTransaction(db, 't1', JSON.stringify({ imageHash: 'h1', templateId: 'ths_zheshang_v1' }))

    expect(await migrateTemplateIds(db)).toBe(1)
    expect(await migrateTemplateIds(db)).toBe(0)
  })

  it('打开 4 版旧库时一路推到当前版本，顺带完成标识归一', async () => {
    const db = await freshDb()
    await seedParents(db)
    await seedTransaction(db, 't1', JSON.stringify({ imageHash: 'h1', templateId: 'ths_generic_v1' }))
    await db.execAsync('PRAGMA user_version = 4')

    await ensureSchema(db)

    expect(await refOf(db, 't1')).toMatchObject({ templateId: 'ths_statement_v1' })
    expect(await readUserVersion(db)).toBe(SCHEMA_VERSION)
  })
})
