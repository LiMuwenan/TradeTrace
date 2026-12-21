import AsyncStorage from '@react-native-async-storage/async-storage'

import { postHoldingsSnapshot } from './api/holdings'
import type { HoldingsSnapshotResponseData } from './api/holdings'
import { buildHoldingsSnapshot } from './holdings-snapshot'
import type { HoldingsSnapshot } from './holdings-snapshot'
import { createId } from './ids'
import { loadMarketConfig } from './market-config'
import type { TradeState } from './types'

/**
 * 持仓快照推送编排（《持仓与成本同步协议 v1》§5.1）。
 *
 * 纪律：
 * - 启动/回前台只在本地上次成功推送后有变化（或上次失败待重发）时推；
 * - 数据变更后由调用方防抖约 2 秒合并触发；
 * - 设置页手动触发无论有无变化都生成并推一份；
 * - 失败只记录最近错误与尝试时间，不循环重试，也不清空 quant 已有快照；
 * - 同一份快照因网络失败重发时复用原 `snapshotId`（待发快照随状态落盘）。
 */

const STORAGE_KEY = 'tradetrace/holdings-sync/v1'
export const HOLDINGS_SYNC_DEBOUNCE_MS = 2000

export interface PendingHoldingsSnapshot {
  payload: HoldingsSnapshot
  /** 生成这份快照时的 `TradeState.updatedAt`，用于判断能否复用同一 `snapshotId` */
  sourceUpdatedAt: string
}

export interface HoldingsSyncStatus {
  /** 上次成功推送对应的本地 `revision`；`null` 表示从未成功推送 */
  lastSuccessRevision: number | null
  lastSuccessUpdatedAt: string
  lastSuccessAt: string
  lastAttemptAt: string
  lastError: string
  /** 服务端返回的非空 `skipped` 诊断，仅记录 */
  lastDiagnostic: string
  pending: PendingHoldingsSnapshot | null
}

export const DEFAULT_HOLDINGS_SYNC_STATUS: HoldingsSyncStatus = {
  lastSuccessRevision: null,
  lastSuccessUpdatedAt: '',
  lastSuccessAt: '',
  lastAttemptAt: '',
  lastError: '',
  lastDiagnostic: '',
  pending: null,
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isPendingSnapshot(value: unknown): value is PendingHoldingsSnapshot {
  if (!isRecord(value) || typeof value.sourceUpdatedAt !== 'string') return false
  const payload = value.payload
  if (!isRecord(payload)) return false
  return (
    payload.schemaVersion === 1 &&
    typeof payload.snapshotId === 'string' &&
    typeof payload.generatedAt === 'string' &&
    typeof payload.dataRevision === 'number' &&
    Array.isArray(payload.holdings) &&
    Array.isArray(payload.unmapped)
  )
}

function parseStatus(raw: string | null): HoldingsSyncStatus {
  if (!raw) return { ...DEFAULT_HOLDINGS_SYNC_STATUS }
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!isRecord(parsed)) return { ...DEFAULT_HOLDINGS_SYNC_STATUS }
    const revision = parsed.lastSuccessRevision
    const pendingRaw = parsed.pending
    const pending = isPendingSnapshot(pendingRaw) ? pendingRaw : null
    return {
      lastSuccessRevision:
        typeof revision === 'number' && Number.isInteger(revision) && revision >= 0 ? revision : null,
      lastSuccessUpdatedAt:
        typeof parsed.lastSuccessUpdatedAt === 'string' ? parsed.lastSuccessUpdatedAt : '',
      lastSuccessAt: typeof parsed.lastSuccessAt === 'string' ? parsed.lastSuccessAt : '',
      lastAttemptAt: typeof parsed.lastAttemptAt === 'string' ? parsed.lastAttemptAt : '',
      lastError: typeof parsed.lastError === 'string' ? parsed.lastError : '',
      lastDiagnostic: typeof parsed.lastDiagnostic === 'string' ? parsed.lastDiagnostic : '',
      pending,
    }
  } catch {
    return { ...DEFAULT_HOLDINGS_SYNC_STATUS }
  }
}

export async function loadHoldingsSyncStatus(): Promise<HoldingsSyncStatus> {
  try {
    return parseStatus(await AsyncStorage.getItem(STORAGE_KEY))
  } catch (error) {
    console.warn('[TradeTrace] 读取持仓同步状态失败', error)
    return { ...DEFAULT_HOLDINGS_SYNC_STATUS }
  }
}

export async function saveHoldingsSyncStatus(status: HoldingsSyncStatus): Promise<void> {
  await AsyncStorage.setItem(STORAGE_KEY, JSON.stringify(status))
}

/** 距上次成功推送后本地数据是否发生变化（revision 或 updatedAt 变了） */
export function hasLocalChangesSinceLastSuccess(
  state: Pick<TradeState, 'revision' | 'updatedAt'>,
  status: HoldingsSyncStatus,
): boolean {
  if (status.lastSuccessRevision === null) return true
  return (
    state.revision !== status.lastSuccessRevision ||
    state.updatedAt !== status.lastSuccessUpdatedAt
  )
}

export interface HoldingsPushResult {
  /** false 表示本次按规则跳过（未变化且非手动） */
  attempted: boolean
  ok: boolean
  outcome?: HoldingsSnapshotResponseData['outcome']
  message: string
  error?: string
}

export interface HoldingsSyncDeps {
  loadBaseUrl: () => Promise<string>
  postSnapshot: (
    baseUrl: string,
    payload: HoldingsSnapshot,
  ) => Promise<HoldingsSnapshotResponseData>
  readStatus: () => Promise<HoldingsSyncStatus>
  writeStatus: (status: HoldingsSyncStatus) => Promise<void>
  now: () => string
  newSnapshotId: () => string
  log?: (message: string, detail?: unknown) => void
}

export interface HoldingsSyncController {
  /** 推送当前状态的持仓快照；`force: true` 对应设置页「立即同步持仓」 */
  push: (state: TradeState, options?: { force?: boolean }) => Promise<HoldingsPushResult>
  /** 数据变更落库后调用：约 2 秒内的连续调用合并成一次推送 */
  schedule: (getState: () => TradeState) => void
  /** 取消尚未触发的防抖任务（Provider 卸载时调用） */
  cancel: () => void
}

function outcomeMessage(outcome: HoldingsSnapshotResponseData['outcome']): string {
  if (outcome === 'duplicate') return '持仓同步成功（服务端已有这份快照）'
  if (outcome === 'stale') return '持仓同步成功（服务端已有更新的快照）'
  return '持仓同步成功'
}

function errorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

export function createHoldingsSync(deps: HoldingsSyncDeps): HoldingsSyncController {
  let chain: Promise<HoldingsPushResult> = Promise.resolve({
    attempted: false,
    ok: true,
    message: '',
  })
  let timer: ReturnType<typeof setTimeout> | null = null

  async function runPush(
    state: TradeState,
    options: { force?: boolean },
  ): Promise<HoldingsPushResult> {
    const status = await deps.readStatus()
    const force = options.force === true
    const shouldPush =
      force || status.pending !== null || hasLocalChangesSinceLastSuccess(state, status)
    if (!shouldPush) {
      return { attempted: false, ok: true, message: '持仓未变化，无需推送' }
    }

    const pending = status.pending
    const canReusePending =
      pending !== null &&
      pending.sourceUpdatedAt === state.updatedAt &&
      pending.payload.dataRevision === state.revision
    const payload = canReusePending
      ? pending.payload
      : buildHoldingsSnapshot(state, {
          snapshotId: deps.newSnapshotId(),
          generatedAt: deps.now(),
        })
    const sourceUpdatedAt = canReusePending ? pending.sourceUpdatedAt : state.updatedAt

    const attempting: HoldingsSyncStatus = {
      ...status,
      lastAttemptAt: deps.now(),
      pending: { payload, sourceUpdatedAt },
    }
    // 先把待发快照落盘：请求中途退出后，下一次触发仍复用同一个 snapshotId
    await deps.writeStatus(attempting)

    try {
      const baseUrl = await deps.loadBaseUrl()
      const data = await deps.postSnapshot(baseUrl, payload)
      const skipped = data.skipped
      const diagnostic =
        skipped.length > 0
          ? `服务端跳过 ${skipped.length} 行：${skipped
              .map((item) => `${item.code}（${item.reason}）`)
              .join('、')}`
          : ''
      if (diagnostic) deps.log?.('[TradeTrace] 持仓快照存在服务端跳过行', skipped)

      const succeeded: HoldingsSyncStatus = {
        ...attempting,
        lastSuccessRevision: payload.dataRevision,
        lastSuccessUpdatedAt: sourceUpdatedAt,
        lastSuccessAt: deps.now(),
        lastError: '',
        lastDiagnostic: diagnostic,
        pending: null,
      }
      await deps.writeStatus(succeeded)
      return {
        attempted: true,
        ok: true,
        outcome: data.outcome,
        message: outcomeMessage(data.outcome),
      }
    } catch (error) {
      const message = errorMessage(error)
      const failed: HoldingsSyncStatus = { ...attempting, lastError: message }
      await deps.writeStatus(failed)
      return {
        attempted: true,
        ok: false,
        message: `持仓同步失败：${message}`,
        error: message,
      }
    }
  }

  function push(
    state: TradeState,
    options: { force?: boolean } = {},
  ): Promise<HoldingsPushResult> {
    const next = chain
      .catch(() => ({ attempted: false, ok: true, message: '' }) as HoldingsPushResult)
      .then(() => runPush(state, options))
      .catch((error: unknown) => {
        const message = errorMessage(error)
        return {
          attempted: true,
          ok: false,
          message: `持仓同步失败：${message}`,
          error: message,
        } satisfies HoldingsPushResult
      })
    chain = next
    return next
  }

  function schedule(getState: () => TradeState) {
    if (timer !== null) clearTimeout(timer)
    timer = setTimeout(() => {
      timer = null
      void push(getState(), { force: false })
    }, HOLDINGS_SYNC_DEBOUNCE_MS)
  }

  function cancel() {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  return { push, schedule, cancel }
}

const defaultDeps: HoldingsSyncDeps = {
  loadBaseUrl: async () => (await loadMarketConfig()).baseUrl,
  postSnapshot: postHoldingsSnapshot,
  readStatus: loadHoldingsSyncStatus,
  writeStatus: saveHoldingsSyncStatus,
  now: () => new Date().toISOString(),
  newSnapshotId: createId,
  log: (message, detail) => console.warn(message, detail),
}

/** 应用内共享的持仓同步控制器（单例，串行执行推送） */
export const holdingsSync = createHoldingsSync(defaultDeps)
