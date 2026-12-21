import { MarketApiError, requestJson } from './client'
import type { RequestOptions } from './client'
import type { HoldingsSnapshot } from '../holdings-snapshot'

/** 协议 v1：`POST /api/v1/holdings/snapshot` 的响应 `data` */
export interface HoldingsSnapshotSkipped {
  accountId: string
  code: string
  reason: string
}

export type HoldingsSnapshotOutcome = 'accepted' | 'duplicate' | 'stale'

export interface HoldingsSnapshotResponseData {
  schemaVersion: number
  outcome: HoldingsSnapshotOutcome
  snapshotId: string
  generatedAt: string
  storedAt: string
  rowCount: number
  codeCount: number
  accountCount: number
  skipped: HoldingsSnapshotSkipped[]
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function parseSkipped(raw: unknown): HoldingsSnapshotSkipped[] {
  if (!Array.isArray(raw)) return []
  return raw
    .filter(isRecord)
    .map((item) => ({
      accountId: typeof item.accountId === 'string' ? item.accountId : '',
      code: typeof item.code === 'string' ? item.code : '',
      reason: typeof item.reason === 'string' ? item.reason : '',
    }))
}

/**
 * 推送整份持仓快照到 quant。
 * `accepted` / `duplicate` / `stale` 都返回结果，由调用方按成功处理；
 * HTTP 错误、业务错误与格式异常统一抛 `MarketApiError`。
 */
export async function postHoldingsSnapshot(
  baseUrl: string,
  payload: HoldingsSnapshot,
  options: RequestOptions = {},
): Promise<HoldingsSnapshotResponseData> {
  const envelope = await requestJson<unknown>(baseUrl, '/api/v1/holdings/snapshot', {
    ...options,
    method: 'POST',
    body: payload,
  })
  if (!isRecord(envelope)) {
    throw new MarketApiError('parse', '持仓同步服务返回内容格式不正确')
  }
  const message = typeof envelope.message === 'string' ? envelope.message : ''
  if (envelope.code !== 0) {
    throw new MarketApiError('business', message || '持仓同步服务返回失败', {
      code: String(envelope.code ?? ''),
      status: 200,
    })
  }
  const data = envelope.data
  if (!isRecord(data)) {
    throw new MarketApiError('parse', '持仓同步服务未返回同步结果')
  }
  if (data.schemaVersion !== 1) {
    throw new MarketApiError('parse', '持仓同步服务返回的协议版本不受支持')
  }
  const outcome = data.outcome
  if (outcome !== 'accepted' && outcome !== 'duplicate' && outcome !== 'stale') {
    throw new MarketApiError('parse', '持仓同步服务返回了无法识别的结果')
  }
  if (
    typeof data.snapshotId !== 'string' ||
    typeof data.generatedAt !== 'string' ||
    typeof data.storedAt !== 'string'
  ) {
    throw new MarketApiError('parse', '持仓同步服务返回内容不完整')
  }
  return {
    schemaVersion: 1,
    outcome,
    snapshotId: data.snapshotId,
    generatedAt: data.generatedAt,
    storedAt: data.storedAt,
    rowCount: typeof data.rowCount === 'number' ? data.rowCount : 0,
    codeCount: typeof data.codeCount === 'number' ? data.codeCount : 0,
    accountCount: typeof data.accountCount === 'number' ? data.accountCount : 0,
    skipped: parseSkipped(data.skipped),
  }
}
