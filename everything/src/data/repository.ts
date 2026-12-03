import AsyncStorage from '@react-native-async-storage/async-storage'

import { readTradeState } from './db/load'
import { importFullState, writeTradeState } from './db/persist'
import { ensureSchema } from './db/schema'
import type { Db } from './db/types'
import { loadLegacyRaw, markLegacyMigrated } from './legacy-storage'
import { detectStateVersion, normalizeState } from './migrate'
import { createDeviceId, loadSyncConfig } from './sync-config'
import { createEmptyState } from './types'
import type { TradeState } from './types'

/** 设备间覆盖记录。整库替换之后不再有「实体冲突」，只记「谁覆盖了谁」 */
const OVERRIDE_KEY = 'tradetrace/sync-overrides/v1'
const OVERRIDE_LIMIT = 50
/** 实体级合并时期的冲突日志。对应功能已删除，这个键只在升级后清一次 */
const LEGACY_CONFLICT_KEY = 'tradetrace/conflicts/v1' 

function nowIso(): string {
  return new Date().toISOString()
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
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
  // 实体级合并时期的残留，读都不读了，顺手清掉（键不存在时是空操作）
  await dropLegacyConflictLog()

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
    if (orphans.stocks + orphans.transactions + orphans.tTrades + orphans.transfers > 0) {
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

/** 一次整库覆盖的记录 */
export interface SyncOverrideEntry {
  at: string
  /**
   * 谁是覆盖方：
   * - `pull` 用云端库覆盖本机；
   * - `push` 用本机库覆盖云端。
   */
  direction: 'pull' | 'push'
  remoteDeviceId: string
  /** 本机当时的 revision */
  localRevision: number
  /** 云端当时的 revision；`push` 不读云端版本，故为 `null` */
  remoteRevision: number | null
}

function isOverrideEntry(value: unknown): value is SyncOverrideEntry {
  if (!isRecord(value)) return false
  return (
    typeof value.at === 'string' &&
    typeof value.remoteDeviceId === 'string' &&
    (value.direction === 'pull' || value.direction === 'push') &&
    typeof value.localRevision === 'number' &&
    (value.remoteRevision === null || typeof value.remoteRevision === 'number')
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

/**
 * 清掉实体级合并时期的冲突日志。
 *
 * 对应功能已在票 05 删除，留着只是一份没人读的残留；不清会让它永久占着
 * 那 50 条的位置。只删这一个键，不碰任何业务数据。
 */
export async function dropLegacyConflictLog(): Promise<void> {
  try {
    await AsyncStorage.removeItem(LEGACY_CONFLICT_KEY)
  } catch (error) {
    console.warn('[TradeTrace] 清理旧冲突日志失败', error)
  }
}
