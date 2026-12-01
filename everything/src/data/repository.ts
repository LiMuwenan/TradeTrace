import AsyncStorage from '@react-native-async-storage/async-storage'

import { readTradeState } from './db/load'
import { importFullState, writeTradeState } from './db/persist'
import { ensureSchema } from './db/schema'
import type { Db } from './db/types'
import { detectStateVersion, normalizeState } from './migrate'
import type { MergeConflict } from './merge'
import { loadLegacyRaw, markLegacyMigrated } from './storage'
import { createDeviceId, loadSyncConfig } from './sync-config'
import { createEmptyState } from './types'
import type { TradeState } from './types'

/** 冲突日志：只保留最近 50 条，避免无限增长 */
const CONFLICT_KEY = 'tradetrace/conflicts/v1'
const CONFLICT_LIMIT = 50
/** 设备间覆盖记录。整库替换之后不再有「实体冲突」，只记「谁覆盖了谁」 */
const OVERRIDE_KEY = 'tradetrace/sync-overrides/v1'
const OVERRIDE_LIMIT = 50

export interface ConflictLogEntry extends MergeConflict {
  at: string
}

function nowIso(): string {
  return new Date().toISOString()
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isConflictEntry(value: unknown): value is ConflictLogEntry {
  if (!isRecord(value)) return false
  return (
    typeof value.entity === 'string' &&
    typeof value.id === 'string' &&
    typeof value.localUpdatedAt === 'string' &&
    typeof value.remoteUpdatedAt === 'string' &&
    (value.winner === 'local' || value.winner === 'remote') &&
    typeof value.at === 'string'
  )
}

export interface LoadStateResult {
  state: TradeState
  /**
   * 这份 state 是否已经完整落在库里。
   * `false` 表示数据库不可用、或首次导入失败——调用方**不能**把它当成增量写的基线，
   * 否则没变过的行永远进不了库。
   */
  persisted: boolean
}

/**
 * 加载 → 必要时从旧 JSON 迁移 → 返回状态与「是否已落库」。
 *
 * 1. 库里有 `meta` → 直接读库（常态，旧 JSON 连碰都不碰）。
 * 2. 库为空 → 读旧 JSON：损坏或版本无法识别时**返回空状态、不写库、不改名**，
 *    把原始数据原封不动留给人工恢复，下次启动继续重试。
 * 3. 旧 JSON 正常 → 单事务导入 → 成功后给旧键改名留档。
 *
 * `db` 为 `null` 表示数据库打不开：退回「只读旧 JSON」的降级模式，
 * 让用户至少还能看到数据，但这一轮的任何改动都不会落盘。
 */
export async function loadState(db: Db | null): Promise<LoadStateResult> {
  const config = await loadSyncConfig()
  const deviceId = config.deviceId || createDeviceId()
  const now = nowIso()

  if (db) {
    await ensureSchema(db)
    const stored = await readTradeState(db)
    if (stored) {
      if (stored.deviceId === deviceId) return { state: stored, persisted: true }
      // 本机同步配置被重置但库还在：沿用库里的数据，把设备 ID 换回本机
      const patched: TradeState = {
        ...stored,
        deviceId,
        revision: stored.revision + 1,
        updatedAt: now,
      }
      await writeTradeState(db, patched)
      return { state: patched, persisted: true }
    }
  }

  const raw = await loadLegacyRaw()

  if (raw.status === 'corrupt') {
    console.warn('[TradeTrace] 旧数据无法解析，已跳过导入以免覆盖原始数据')
    return { state: createEmptyState(deviceId, now), persisted: false }
  }

  const version = detectStateVersion(raw.status === 'ok' ? raw.data : null)
  if (raw.status === 'ok' && version === null) {
    console.warn('[TradeTrace] 旧数据版本无法识别，已跳过导入以免覆盖原始数据')
    return { state: createEmptyState(deviceId, now), persisted: false }
  }

  const state = normalizeState(raw.status === 'ok' ? raw.data : null, deviceId, now)
  if (!db) return { state, persisted: false }

  try {
    const orphans = await importFullState(db, state)
    // 孤儿行不影响页面（账户页从账户出发遍历股票），如实报数即可，不删除、不阻塞启动
    if (orphans.stocks + orphans.transactions + orphans.tTrades > 0) {
      console.warn('[TradeTrace] 旧数据迁移完成，存在悬空外键', orphans)
    }
  } catch (error) {
    // 导入失败：事务已回滚、库仍是空的、旧键也没改名，下次启动会重试。
    // 本次先把内存里这份数据交给界面——总比让用户打开就看到空列表好，
    // 代价是这一轮的改动无法落盘（写库同样会失败）。
    console.warn('[TradeTrace] 旧数据导入失败，本次仅在内存中使用', error)
    return { state, persisted: false }
  }

  if (raw.status === 'ok') await markLegacyMigrated(raw.key)
  return { state, persisted: true }
}

export async function loadConflictLog(): Promise<ConflictLogEntry[]> {
  try {
    const raw = await AsyncStorage.getItem(CONFLICT_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed.filter(isConflictEntry)
  } catch (error) {
    console.warn('[TradeTrace] 读取冲突日志失败', error)
    return []
  }
}

function sameConflict(a: MergeConflict, b: MergeConflict): boolean {
  return (
    a.entity === b.entity &&
    a.id === b.id &&
    a.localUpdatedAt === b.localUpdatedAt &&
    a.remoteUpdatedAt === b.remoteUpdatedAt
  )
}

/** 新冲突写在前，最多保留 50 条；重复合并同一份云端数据不会重复记账 */
export async function appendConflictLog(
  conflicts: MergeConflict[],
  now: string = nowIso(),
): Promise<ConflictLogEntry[]> {
  const existing = await loadConflictLog()
  if (conflicts.length === 0) return existing
  const fresh = conflicts.filter((item) => !existing.some((entry) => sameConflict(entry, item)))
  if (fresh.length === 0) return existing
  const next = [...fresh.map((item) => ({ ...item, at: now })), ...existing].slice(
    0,
    CONFLICT_LIMIT,
  )
  try {
    await AsyncStorage.setItem(CONFLICT_KEY, JSON.stringify(next))
  } catch (error) {
    console.warn('[TradeTrace] 保存冲突日志失败', error)
  }
  return next
}

/** 一次「用云端库覆盖本机库」的记录 */
export interface SyncOverrideEntry {
  at: string
  remoteDeviceId: string
  /** 覆盖前本机的 revision */
  localRevision: number
  /** 覆盖所用云端库的 revision */
  remoteRevision: number
}

function isOverrideEntry(value: unknown): value is SyncOverrideEntry {
  if (!isRecord(value)) return false
  return (
    typeof value.at === 'string' &&
    typeof value.remoteDeviceId === 'string' &&
    typeof value.localRevision === 'number' &&
    typeof value.remoteRevision === 'number'
  )
}

export async function loadSyncOverrideLog(): Promise<SyncOverrideEntry[]> {
  try {
    const raw = await AsyncStorage.getItem(OVERRIDE_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed.filter(isOverrideEntry)
  } catch (error) {
    console.warn('[TradeTrace] 读取覆盖记录失败', error)
    return []
  }
}

/** 新的覆盖记录写在前，最多保留 50 条 */
export async function appendSyncOverride(entry: SyncOverrideEntry): Promise<void> {
  const existing = await loadSyncOverrideLog()
  const next = [entry, ...existing].slice(0, OVERRIDE_LIMIT)
  try {
    await AsyncStorage.setItem(OVERRIDE_KEY, JSON.stringify(next))
  } catch (error) {
    console.warn('[TradeTrace] 保存覆盖记录失败', error)
  }
}
