import { afterEach, describe, expect, it, vi } from 'vitest'

import { postHoldingsSnapshot } from './holdings'
import type { HoldingsSnapshot } from '../holdings-snapshot'

const BASE = 'http://192.168.1.10:8000'

const payload: HoldingsSnapshot = {
  schemaVersion: 1,
  snapshotId: '6b0c5d2e-6f5e-4c43-9a35-2f8e6a1f0b7c',
  generatedAt: '2026-12-20T10:30:05Z',
  dataRevision: 42,
  holdings: [
    {
      accountId: 'acc-1',
      accountName: '浙商证券',
      code: '600519',
      name: '贵州茅台',
      shares: 100,
      avgCost: 1520.3456,
      cycleCost: -152034.56,
      cycleStartDate: '2026-11-03',
    },
  ],
  unmapped: [],
}

function ok(body: unknown) {
  return { ok: true, status: 200, text: async () => JSON.stringify(body) } as unknown as Response
}

function fail(status: number, body: unknown) {
  return { ok: false, status, text: async () => JSON.stringify(body) } as unknown as Response
}

function envelope(data: Record<string, unknown>) {
  return {
    code: 0,
    message: 'ok',
    data: {
      schemaVersion: 1,
      outcome: 'accepted',
      snapshotId: payload.snapshotId,
      generatedAt: payload.generatedAt,
      storedAt: '2026-12-20T10:30:06Z',
      rowCount: 1,
      codeCount: 1,
      accountCount: 1,
      skipped: [],
      ...data,
    },
  }
}

describe('postHoldingsSnapshot', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('POST 到协议路径并携带 JSON 请求体', async () => {
    const fetchMock = vi.fn(async () =>
      ok(envelope({ skipped: [{ accountId: 'acc-1', code: 'abc', reason: 'invalidCode' }] })),
    )
    vi.stubGlobal('fetch', fetchMock)

    const result = await postHoldingsSnapshot(BASE, payload)

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe(`${BASE}/api/v1/holdings/snapshot`)
    expect(init.method).toBe('POST')
    expect(init.headers).toMatchObject({
      Accept: 'application/json',
      'Content-Type': 'application/json',
    })
    expect(JSON.parse(String(init.body))).toEqual(payload)
    expect(result).toMatchObject({
      schemaVersion: 1,
      outcome: 'accepted',
      rowCount: 1,
      skipped: [{ accountId: 'acc-1', code: 'abc', reason: 'invalidCode' }],
    })
  })

  it('duplicate 与 stale 都作为成功结果返回', async () => {
    for (const outcome of ['duplicate', 'stale'] as const) {
      vi.stubGlobal('fetch', vi.fn(async () => ok(envelope({ outcome }))))
      const result = await postHoldingsSnapshot(BASE, payload)
      expect(result.outcome).toBe(outcome)
    }
  })

  it('HTTP 错误读取服务端中文 message', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => fail(422, { code: 422, message: 'holdings 中存在重复的 (accountId, code)' })),
    )
    await expect(postHoldingsSnapshot(BASE, payload)).rejects.toMatchObject({
      kind: 'business',
      status: 422,
      message: 'holdings 中存在重复的 (accountId, code)',
    })
  })

  it('200 但业务码非 0 也按失败处理', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ok({ code: 500, message: '持仓快照保存失败，请稍后重试' })))
    await expect(postHoldingsSnapshot(BASE, payload)).rejects.toMatchObject({
      kind: 'business',
      message: '持仓快照保存失败，请稍后重试',
    })
  })

  it('无法识别的 outcome 或协议版本按解析错误处理', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ok(envelope({ outcome: 'weird' }))))
    await expect(postHoldingsSnapshot(BASE, payload)).rejects.toMatchObject({ kind: 'parse' })

    vi.stubGlobal('fetch', vi.fn(async () => ok(envelope({ schemaVersion: 2 }))))
    await expect(postHoldingsSnapshot(BASE, payload)).rejects.toMatchObject({ kind: 'parse' })
  })

  it('未配置地址时给出配置错误', async () => {
    await expect(postHoldingsSnapshot('', payload)).rejects.toMatchObject({ kind: 'config' })
  })
})
