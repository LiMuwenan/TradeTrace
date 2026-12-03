import { adoptDatabaseFile } from './db/store'
import { SCHEMA_VERSION } from './db/schema'
import { appendSyncOverride } from './repository'
import { deleteTempFileQuietly, downloadDatabaseFile, uploadDatabaseFile } from './remote-file'
import { isSyncConfigured } from './sync-config'
import type { SyncConfig } from './sync-config'
import {
  compareRevision,
  describeIncompatibleSchema,
  describeRelation,
  describeSchemaOnPull,
  isSchemaCompatible,
} from './sync-file'
import type { RevisionRelation } from './sync-file'
import type { TradeState } from './types'

/**
 * 坚果云同步：上传 / 下载整个 SQLite 库文件。
 *
 * 与旧实现的根本差别：云端不再放 JSON 快照，所以不可能再做「按实体合并」。
 * 冲突处理降级为「整库替换 + 用户裁决」——覆盖是不可逆动作，必须由用户点确认。
 */

export interface PushResult {
  ok: boolean
  message: string
}

/** 已下载并校验通过、等待用户裁决的一次覆盖 */
export interface PendingPull {
  path: string
  relation: RevisionRelation
  localRevision: number
  remoteRevision: number
}

export interface PreparePullResult extends PushResult {
  /** 有值表示需要用户确认是否覆盖；`relation` 为 `same` 时不会有这个字段 */
  pending?: PendingPull
  /** 版本关系的完整说明，界面直接展示 */
  detail?: string
}

export interface PullResult extends PushResult {
  state?: TradeState
}

/**
 * 把本机库推上云端。
 *
 * 成功后记一条 `push` 覆盖记录：上传意味着云端那份被本机替换掉了，
 * 这在「整库替换」的语义下同样是不可逆动作，值得留痕。
 */
export async function pushToCloud(config: SyncConfig, localRevision: number): Promise<PushResult> {
  if (!isSyncConfigured(config)) return { ok: false, message: '请先填写坚果云账号与应用密码' }
  if (!config.deviceId) return { ok: false, message: '本设备 ID 缺失，请重新保存配置' }

  const result = await uploadDatabaseFile(config, config.deviceId)
  if (result.ok) {
    await appendSyncOverride({
      at: new Date().toISOString(),
      direction: 'push',
      remoteDeviceId: config.remoteDeviceId || config.deviceId,
      localRevision,
      // 上传不读云端原来那份，因此不知道它当时的 revision
      remoteRevision: null,
    })
  }
  return result
}

/**
 * 下载远端库并判断该怎么处理。**不改动本机数据**。
 *
 * 分两步是为了让「覆盖」成为用户的显式决定：先把远端拉下来看清版本关系，
 * 再决定要不要替换。
 */
export async function preparePull(
  config: SyncConfig,
  localRevision: number,
): Promise<PreparePullResult> {
  if (!isSyncConfigured(config)) return { ok: false, message: '请先填写坚果云账号与应用密码' }
  if (!config.remoteDeviceId) return { ok: false, message: '请先填写远程设备 ID' }

  const downloaded = await downloadDatabaseFile(config, config.remoteDeviceId, 'prepare')
  if (!downloaded.ok || !downloaded.path) {
    return { ok: false, message: downloaded.message }
  }

  const remoteSchema = downloaded.schemaVersion ?? 0
  if (!isSchemaCompatible(SCHEMA_VERSION, remoteSchema)) {
    await discardPull(downloaded.path)
    return { ok: false, message: describeIncompatibleSchema(SCHEMA_VERSION, remoteSchema) }
  }

  const remoteRevision = downloaded.revision ?? 0
  const relation = compareRevision(localRevision, remoteRevision)
  const relationDetail = describeRelation(relation, localRevision, remoteRevision)
  // 表结构更低时补一句「本机会把它升上来」，否则用户以为只是一次普通下载
  const schemaNote = describeSchemaOnPull(SCHEMA_VERSION, remoteSchema)
  const detail = schemaNote ? `${relationDetail}\n${schemaNote}` : relationDetail

  if (relation === 'same') {
    await discardPull(downloaded.path)
    return { ok: true, message: detail, detail }
  }

  return {
    ok: true,
    message: '已在云端找到可用的数据，请确认是否覆盖本机',
    detail,
    pending: { path: downloaded.path, relation, localRevision, remoteRevision },
  }
}

/**
 * 用户确认后用远端库整体替换本机库。
 *
 * 覆盖记录也在这里写：它属于「同步做了什么」的一部分，不该散到页面里。
 */
export async function applyPull(config: SyncConfig, pending: PendingPull): Promise<PullResult> {
  try {
    const result = await adoptDatabaseFile(pending.path)
    await appendSyncOverride({
      at: new Date().toISOString(),
      direction: 'pull',
      remoteDeviceId: config.remoteDeviceId,
      localRevision: pending.localRevision,
      remoteRevision: pending.remoteRevision,
    })
    return {
      ok: true,
      message: `已用云端数据替换本机（第 ${pending.remoteRevision} 次变更）`,
      state: result.state,
    }
  } catch (error) {
    await discardPull(pending.path)
    return {
      ok: false,
      message: `替换本机数据失败：${error instanceof Error ? error.message : String(error)}`,
    }
  }
}

/** 用户取消或放弃时清掉临时文件，别在数据库目录里留垃圾 */
export async function discardPull(path: string): Promise<void> {
  deleteTempFileQuietly(path)
}
