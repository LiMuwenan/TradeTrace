import { beforeEach, describe, expect, it, vi } from 'vitest'

const { store } = vi.hoisted(() => {
  const storage = new Map<string, string>()
  return { store: storage }
})

vi.mock('@react-native-async-storage/async-storage', () => ({
  default: {
    getItem: vi.fn(async (key: string) => store.get(key) ?? null),
    setItem: vi.fn(async (key: string, value: string) => {
      store.set(key, value)
    }),
    removeItem: vi.fn(async (key: string) => {
      store.delete(key)
    }),
  },
}))

import { readStoredMeta } from './db/load'
import { countRows, freshDb } from './db/test-helpers'
import { appendConflictLog, loadConflictLog, loadState } from './repository'

const STATE_KEY = 'tradetrace/state/v2'
const LEGACY_KEY = 'tradetrace/state/v1'
const CONFIG_KEY = 'tradetrace/webdav/v1'

function v2Payload() {
  const at = '2026-01-01T00:00:00.000Z'
  return {
    schemaVersion: 2,
    deviceId: 'fromjson',
    revision: 3,
    updatedAt: at,
    accounts: [{ id: 'acc-1', name: '华泰', createdAt: at, updatedAt: at }],
    stocks: [
      { id: 'stk-1', accountId: 'acc-1', name: '茅台', code: '600519', createdAt: at, updatedAt: at },
    ],
    transactions: [
      {
        id: 'tx-1',
        stockId: 'stk-1',
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 0,
        type: '买入',
        source: 'manual',
        dedupeKey: '600519|2026-01-02|买入|100|10.00|0.00',
        createdAt: at,
        updatedAt: at,
      },
    ],
    tTrades: [],
  }
}

function v1Payload() {
  return {
    version: 1,
    accounts: [{ id: 1, name: '华泰', createdAt: '2026-01-01T00:00:00.000Z' }],
    stocks: [
      { id: 1, accountId: 1, name: '茅台', code: '600519', createdAt: '2026-01-01T00:00:00.000Z' },
    ],
    transactions: [
      {
        id: 1,
        stockId: 1,
        date: '2026-01-02',
        price: 10,
        shares: 100,
        commission: 0,
        type: '买入',
        createdAt: '2026-01-02T00:00:00.000Z',
      },
    ],
    tTrades: [],
  }
}

describe('loadState：以库为真相源', () => {
  beforeEach(() => {
    store.clear()
  })

  it('首次启动建库建表，写入带设备 ID 的空快照', async () => {
    const db = await freshDb()

    const { state } = await loadState(db)

    expect(state.schemaVersion).toBe(2)
    expect(state.deviceId.length).toBeGreaterThan(0)
    expect(state.transactions).toEqual([])
    expect(await countRows(db, 'meta')).toBe(1)
    db.close()
  })

  it('库为空时把 v2 JSON 导入，并把旧键改名留档', async () => {
    store.set(STATE_KEY, JSON.stringify(v2Payload()))
    const db = await freshDb()

    const { state } = await loadState(db)

    expect(state.transactions).toHaveLength(1)
    expect(state.accounts[0]?.name).toBe('华泰')
    expect(await countRows(db, 'accounts')).toBe(1)
    expect(await countRows(db, 'transactions')).toBe(1)
    expect((await readStoredMeta(db))?.revision).toBe(3)

    expect(store.has(STATE_KEY)).toBe(false)
    expect(store.get(`${STATE_KEY}.migrated`)).toBeTruthy()
    db.close()
  })

  it('v1 旧数据先归一成 v2 再入库', async () => {
    store.set(LEGACY_KEY, JSON.stringify(v1Payload()))
    const db = await freshDb()

    const { state } = await loadState(db)

    expect(state.schemaVersion).toBe(2)
    expect(state.transactions).toHaveLength(1)
    // v1 的数字 id 换成稳定 UUID，并保留 legacyId 供同日排序
    expect(state.accounts[0]?.id).not.toBe('1')
    expect(state.accounts[0]?.legacyId).toBe(1)
    expect(await countRows(db, 'transactions')).toBe(1)
    expect(store.has(`${LEGACY_KEY}.migrated`)).toBe(true)
    db.close()
  })

  it('旧 JSON 损坏时返回空状态、不写库、不改名', async () => {
    store.set(STATE_KEY, '{ 这不是 JSON')
    const db = await freshDb()

    const { state } = await loadState(db)

    expect(state.accounts).toEqual([])
    expect(await countRows(db, 'meta')).toBe(0)
    expect(store.get(STATE_KEY)).toBe('{ 这不是 JSON')
    expect(store.has(`${STATE_KEY}.migrated`)).toBe(false)
    db.close()
  })

  it('版本号无法识别时同样 fail-closed', async () => {
    store.set(STATE_KEY, JSON.stringify({ schemaVersion: 9, accounts: [] }))
    const db = await freshDb()

    const { state } = await loadState(db)

    expect(state.accounts).toEqual([])
    expect(await countRows(db, 'meta')).toBe(0)
    expect(store.has(STATE_KEY)).toBe(true)
    db.close()
  })

  it('库里的业务表被清空后，旧键被重新塞回来也不会复活数据', async () => {
    const db = await freshDb()
    store.set(STATE_KEY, JSON.stringify(v2Payload()))
    await loadState(db)

    // 造「用户清空了业务数据、但 meta 还在」的场景
    await db.execAsync('PRAGMA foreign_keys = OFF')
    for (const table of ['t_trades', 'transactions', 'stocks', 'accounts'] as const) {
      await db.execAsync(`DELETE FROM ${table}`)
    }
    await db.execAsync('PRAGMA foreign_keys = ON')
    store.set(STATE_KEY, JSON.stringify(v2Payload()))

    const { state: again } = await loadState(db)

    expect(again.transactions).toEqual([])
    expect(again.accounts).toEqual([])
    expect((await readStoredMeta(db)) !== null).toBe(true)
    db.close()
  })

  it('同步配置的 deviceId 与库不一致时，沿用库数据并换回本机 ID', async () => {
    const db = await freshDb()
    store.set(CONFIG_KEY, JSON.stringify({ deviceId: 'machine-new' }))

    const { state } = await loadState(db)

    expect(state.deviceId).toBe('machine-new')
    expect((await readStoredMeta(db))?.deviceId).toBe('machine-new')
    db.close()
  })

  it('数据库不可用时退回只读旧数据，且不写库不改名', async () => {
    store.set(STATE_KEY, JSON.stringify(v2Payload()))

    const { state } = await loadState(null)

    expect(state.transactions).toHaveLength(1)
    expect(store.has(STATE_KEY)).toBe(true)
    expect(store.has(`${STATE_KEY}.migrated`)).toBe(false)
  })

  it('二次启动直接读库，不再碰旧键', async () => {
    store.set(STATE_KEY, JSON.stringify(v2Payload()))
    const db = await freshDb()
    await loadState(db)
    store.delete(`${STATE_KEY}.migrated`)

    const { state: second } = await loadState(db)

    expect(second.transactions).toHaveLength(1)
    expect(store.has(`${STATE_KEY}.migrated`)).toBe(false)
    db.close()
  })
})

describe('appendConflictLog', () => {
  const conflict = {
    entity: 'account' as const,
    id: 'a1',
    localUpdatedAt: '2026-01-01T00:00:00.000Z',
    remoteUpdatedAt: '2026-01-02T00:00:00.000Z',
    winner: 'remote' as const,
  }

  beforeEach(() => {
    store.clear()
  })

  it('同一冲突重复合并只记录一次', async () => {
    await appendConflictLog([conflict], '2026-01-03T00:00:00.000Z')
    const second = await appendConflictLog([conflict], '2026-01-04T00:00:00.000Z')

    expect(second).toHaveLength(1)
    expect(second[0].at).toBe('2026-01-03T00:00:00.000Z')
  })

  it('不同冲突按时间倒序累积', async () => {
    await appendConflictLog([conflict], '2026-01-03T00:00:00.000Z')
    await appendConflictLog([{ ...conflict, id: 'a2' }], '2026-01-04T00:00:00.000Z')

    const log = await loadConflictLog()
    expect(log.map((item) => item.id)).toEqual(['a2', 'a1'])
  })
})
