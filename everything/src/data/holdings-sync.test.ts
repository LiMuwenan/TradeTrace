import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { store } = vi.hoisted(() => ({ store: new Map<string, string>() }))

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

import type { HoldingsSnapshotResponseData } from './api/holdings'
import { buildHoldingsSnapshot } from './holdings-snapshot'
import type { HoldingsSnapshot } from './holdings-snapshot'
import {
  DEFAULT_HOLDINGS_SYNC_STATUS,
  HOLDINGS_SYNC_DEBOUNCE_MS,
  createHoldingsSync,
  hasLocalChangesSinceLastSuccess,
  loadHoldingsSyncStatus,
  saveHoldingsSyncStatus,
} from './holdings-sync'
import type { HoldingsSyncDeps, HoldingsSyncStatus } from './holdings-sync'
import { createEmptyState } from './types'
import type { TradeState } from './types'

const T0 = '2026-12-01T00:00:00.000Z'
const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/

function stateAt(revision: number): TradeState {
  const updatedAt = `2026-12-01T00:00:${String(revision).padStart(2, '0')}.000Z`
  return {
    ...createEmptyState('device-1', updatedAt),
    revision,
    accounts: [{ id: 'acc-1', name: '华泰证券', createdAt: T0, updatedAt: T0 }],
    stocks: [
      {
        id: 's-1',
        accountId: 'acc-1',
        name: '贵州茅台',
        code: '600519',
        createdAt: T0,
        updatedAt: T0,
      },
    ],
    transactions: [
      {
        id: 't-1',
        stockId: 's-1',
        date: '2026-11-03',
        type: '买入',
        price: 10,
        shares: 100,
        commission: 5,
        source: 'manual',
        dedupeKey: 't-1',
        createdAt: T0,
        updatedAt: T0,
      },
    ],
  }
}

function responseFor(
  payload: HoldingsSnapshot,
  outcome: HoldingsSnapshotResponseData['outcome'],
  skipped: HoldingsSnapshotResponseData['skipped'] = [],
): HoldingsSnapshotResponseData {
  return {
    schemaVersion: 1,
    outcome,
    snapshotId: payload.snapshotId,
    generatedAt: payload.generatedAt,
    storedAt: '2026-12-21T00:00:59Z',
    rowCount: payload.holdings.length,
    codeCount: new Set(payload.holdings.map((item) => item.code)).size,
    accountCount: new Set(payload.holdings.map((item) => item.accountId)).size,
    skipped,
  }
}

async function settle() {
  for (let index = 0; index < 20; index += 1) await Promise.resolve()
}

function makeHarness() {
  let status: HoldingsSyncStatus = { ...DEFAULT_HOLDINGS_SYNC_STATUS }
  let nowCounter = 0
  let idCounter = 0
  const posted: HoldingsSnapshot[] = []
  const postSnapshot = vi.fn(
    async (_baseUrl: string, payload: HoldingsSnapshot): Promise<HoldingsSnapshotResponseData> => {
      posted.push(payload)
      return responseFor(payload, 'accepted')
    },
  )
  const deps: HoldingsSyncDeps = {
    loadBaseUrl: vi.fn(async () => 'http://192.168.1.10:8000'),
    postSnapshot,
    readStatus: vi.fn(async () => status),
    writeStatus: vi.fn(async (next: HoldingsSyncStatus) => {
      status = next
    }),
    now: vi.fn(() => {
      nowCounter += 1
      return `2026-12-21T00:00:${String(nowCounter).padStart(2, '0')}Z`
    }),
    newSnapshotId: vi.fn(() => {
      idCounter += 1
      return `00000000-0000-4000-8000-${String(idCounter).padStart(12, '0')}`
    }),
    log: vi.fn(),
  }
  return {
    deps,
    posted,
    postSnapshot,
    getStatus: () => status,
    failNext: (message: string) => {
      postSnapshot.mockImplementationOnce(async (_baseUrl, payload) => {
        posted.push(payload)
        throw new Error(message)
      })
    },
    respondNext: (
      outcome: HoldingsSnapshotResponseData['outcome'],
      skipped: HoldingsSnapshotResponseData['skipped'] = [],
    ) => {
      postSnapshot.mockImplementationOnce(async (_baseUrl, payload) => {
        posted.push(payload)
        return responseFor(payload, outcome, skipped)
      })
    },
  }
}

describe('holdings-sync', () => {
  beforeEach(() => {
    store.clear()
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('首次自动推送生成完整快照并记录成功', async () => {
    const harness = makeHarness()
    const controller = createHoldingsSync(harness.deps)
    const state = stateAt(3)

    const result = await controller.push(state)

    expect(result).toMatchObject({ attempted: true, ok: true, outcome: 'accepted' })
    expect(harness.postSnapshot).toHaveBeenCalledTimes(1)
    const [baseUrl, payload] = harness.postSnapshot.mock.calls[0]
    expect(baseUrl).toBe('http://192.168.1.10:8000')
    expect(payload.schemaVersion).toBe(1)
    expect(payload.snapshotId).toMatch(UUID_V4)
    expect(payload.generatedAt).toMatch(/Z$/)
    expect(payload.dataRevision).toBe(3)
    expect(payload.holdings).toHaveLength(1)
    expect(payload.holdings[0]).toMatchObject({ code: '600519', shares: 100 })
    expect(payload.unmapped).toEqual([])

    const status = harness.getStatus()
    expect(status.lastSuccessRevision).toBe(3)
    expect(status.lastSuccessUpdatedAt).toBe(state.updatedAt)
    expect(status.lastSuccessAt).not.toBe('')
    expect(status.lastAttemptAt).not.toBe('')
    expect(status.lastError).toBe('')
    expect(status.pending).toBeNull()
  })

  it('无变化自动跳过，数据变化自动推，手动触发无论有无变化都推', async () => {
    const harness = makeHarness()
    const controller = createHoldingsSync(harness.deps)
    const state = stateAt(3)

    await controller.push(state)
    expect(harness.postSnapshot).toHaveBeenCalledTimes(1)

    const skipped = await controller.push(state)
    expect(skipped).toMatchObject({ attempted: false, ok: true })
    expect(harness.postSnapshot).toHaveBeenCalledTimes(1)

    await controller.push(stateAt(4))
    expect(harness.postSnapshot).toHaveBeenCalledTimes(2)
    expect(harness.posted[0].snapshotId).not.toBe(harness.posted[1].snapshotId)

    const manual = await controller.push(stateAt(4), { force: true })
    expect(manual.attempted).toBe(true)
    expect(harness.postSnapshot).toHaveBeenCalledTimes(3)
    expect(harness.posted[2].snapshotId).not.toBe(harness.posted[1].snapshotId)
    expect(harness.posted[2].dataRevision).toBe(4)
  })

  it('失败记录错误与尝试时间、不循环重试、不清空已有快照；下一次触发复用同一 snapshotId', async () => {
    const harness = makeHarness()
    const controller = createHoldingsSync(harness.deps)
    const state = stateAt(3)
    harness.failNext('无法连接行情服务：请检查地址、Wi-Fi 与防火墙')

    const first = await controller.push(state)

    expect(first).toMatchObject({ attempted: true, ok: false })
    expect(first.message).toContain('无法连接')
    expect(harness.postSnapshot).toHaveBeenCalledTimes(1)
    expect(harness.posted[0].holdings).toHaveLength(1)
    const failed = harness.getStatus()
    expect(failed.lastError).toContain('无法连接')
    expect(failed.lastAttemptAt).not.toBe('')
    expect(failed.lastSuccessRevision).toBeNull()
    expect(failed.pending?.payload.snapshotId).toBe(harness.posted[0].snapshotId)

    // 不自动循环重试，也没有挂起任何定时器
    await vi.advanceTimersByTimeAsync(60_000)
    await settle()
    expect(harness.postSnapshot).toHaveBeenCalledTimes(1)
    expect(vi.getTimerCount()).toBe(0)

    const retry = await controller.push(state)

    expect(retry).toMatchObject({ attempted: true, ok: true, outcome: 'accepted' })
    expect(harness.postSnapshot).toHaveBeenCalledTimes(2)
    expect(harness.posted[1].snapshotId).toBe(harness.posted[0].snapshotId)
    expect(harness.posted[1].generatedAt).toBe(harness.posted[0].generatedAt)
    expect(harness.posted[1].holdings).toEqual(harness.posted[0].holdings)

    const recovered = harness.getStatus()
    expect(recovered.pending).toBeNull()
    expect(recovered.lastError).toBe('')
    expect(recovered.lastSuccessRevision).toBe(3)
  })

  it('失败后本地数据已变化时，下一次触发生成新 snapshotId 而不是复用旧快照', async () => {
    const harness = makeHarness()
    const controller = createHoldingsSync(harness.deps)
    harness.failNext('连接超时')

    await controller.push(stateAt(3))
    await controller.push(stateAt(4))

    expect(harness.postSnapshot).toHaveBeenCalledTimes(2)
    expect(harness.posted[1].snapshotId).not.toBe(harness.posted[0].snapshotId)
    expect(harness.posted[1].dataRevision).toBe(4)
    expect(harness.getStatus().lastSuccessRevision).toBe(4)
  })

  it('accepted / duplicate / stale 都按成功处理并记录成功时间', async () => {
    for (const outcome of ['accepted', 'duplicate', 'stale'] as const) {
      const harness = makeHarness()
      const controller = createHoldingsSync(harness.deps)
      harness.respondNext(outcome)

      const result = await controller.push(stateAt(3), { force: true })

      expect(result).toMatchObject({ attempted: true, ok: true, outcome })
      expect(harness.postSnapshot).toHaveBeenCalledTimes(1)
      const status = harness.getStatus()
      expect(status.lastSuccessAt).not.toBe('')
      expect(status.lastSuccessRevision).toBe(3)
      expect(status.lastError).toBe('')
      expect(status.pending).toBeNull()
    }
  })

  it('skipped 非空只记录诊断，仍按成功处理', async () => {
    const harness = makeHarness()
    const controller = createHoldingsSync(harness.deps)
    harness.respondNext('accepted', [{ accountId: 'acc-1', code: 'abc', reason: 'invalidCode' }])

    const result = await controller.push(stateAt(3))

    expect(result).toMatchObject({ attempted: true, ok: true, outcome: 'accepted' })
    const status = harness.getStatus()
    expect(status.lastError).toBe('')
    expect(status.lastDiagnostic).toContain('abc')
    expect(status.lastDiagnostic).toContain('invalidCode')
    expect(harness.deps.log).toHaveBeenCalledOnce()
    expect(status.pending).toBeNull()
  })

  it('约 2 秒防抖合并连续变更，只推最后一次的数据', async () => {
    const harness = makeHarness()
    const controller = createHoldingsSync(harness.deps)
    let current = stateAt(3)
    const getState = () => current

    controller.schedule(getState)
    await vi.advanceTimersByTimeAsync(1000)
    current = stateAt(4)
    controller.schedule(getState)
    await vi.advanceTimersByTimeAsync(1500)
    await settle()
    expect(harness.postSnapshot).not.toHaveBeenCalled()

    current = stateAt(5)
    controller.schedule(getState)
    await vi.advanceTimersByTimeAsync(HOLDINGS_SYNC_DEBOUNCE_MS)
    await settle()

    expect(harness.postSnapshot).toHaveBeenCalledTimes(1)
    expect(harness.posted[0].dataRevision).toBe(5)
    expect(harness.getStatus().lastSuccessRevision).toBe(5)
  })

  it('cancel 后不再触发防抖推送', async () => {
    const harness = makeHarness()
    const controller = createHoldingsSync(harness.deps)
    controller.schedule(() => stateAt(3))
    controller.cancel()
    await vi.advanceTimersByTimeAsync(HOLDINGS_SYNC_DEBOUNCE_MS * 3)
    await settle()
    expect(harness.postSnapshot).not.toHaveBeenCalled()
  })

  it('是否变化按 revision 或 updatedAt 判断', () => {
    const status: HoldingsSyncStatus = {
      ...DEFAULT_HOLDINGS_SYNC_STATUS,
      lastSuccessRevision: 3,
      lastSuccessUpdatedAt: 'u1',
    }
    expect(hasLocalChangesSinceLastSuccess({ revision: 3, updatedAt: 'u1' }, status)).toBe(false)
    expect(hasLocalChangesSinceLastSuccess({ revision: 4, updatedAt: 'u1' }, status)).toBe(true)
    expect(hasLocalChangesSinceLastSuccess({ revision: 3, updatedAt: 'u2' }, status)).toBe(true)
    expect(
      hasLocalChangesSinceLastSuccess({ revision: 3, updatedAt: 'u1' }, DEFAULT_HOLDINGS_SYNC_STATUS),
    ).toBe(true)
  })

  it('同步状态可持久化读回，损坏时回退默认值', async () => {
    vi.useRealTimers()
    const snapshot = buildHoldingsSnapshot(stateAt(2), {
      snapshotId: 'snap-1',
      generatedAt: '2026-12-21T00:00:01Z',
    })
    const status: HoldingsSyncStatus = {
      ...DEFAULT_HOLDINGS_SYNC_STATUS,
      lastSuccessRevision: 2,
      lastSuccessUpdatedAt: 'u2',
      lastSuccessAt: '2026-12-21T00:00:02Z',
      lastAttemptAt: '2026-12-21T00:00:03Z',
      lastError: '连接超时',
      pending: { payload: snapshot, sourceUpdatedAt: 'u2' },
    }
    await saveHoldingsSyncStatus(status)
    expect(await loadHoldingsSyncStatus()).toEqual(status)

    store.set('tradetrace/holdings-sync/v1', '{bad json')
    expect(await loadHoldingsSyncStatus()).toEqual(DEFAULT_HOLDINGS_SYNC_STATUS)
  })

  it('落盘的待发快照形状不完整时忽略，不当作可复用快照', async () => {
    vi.useRealTimers()
    store.set(
      'tradetrace/holdings-sync/v1',
      JSON.stringify({
        lastSuccessRevision: 2,
        lastSuccessUpdatedAt: 'u2',
        lastAttemptAt: 't',
        lastError: '连接超时',
        pending: { sourceUpdatedAt: 'u2', payload: { schemaVersion: 1, snapshotId: 'bad' } },
      }),
    )
    const status = await loadHoldingsSyncStatus()
    expect(status.pending).toBeNull()
    expect(status.lastSuccessRevision).toBe(2)
    expect(status.lastError).toBe('连接超时')
  })
})
