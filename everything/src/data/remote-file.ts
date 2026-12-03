import { File } from 'expo-file-system'
import * as SQLite from 'expo-sqlite'

import { getDatabasePath } from './db/expo'
import { SCHEMA_VERSION } from './db/schema'
import { flushWrites } from './db/store'
import { judgeUploadByRemoteSchema } from './sync-file'
import { remoteUrl } from './sync-config'
import type { SyncConfig } from './sync-config'
import { basicAuthHeader, ensureFolders } from './webdav'

/**
 * 库文件的远端读写：`PUT` 上传、`GET` 下载、打开远端库读版本。
 *
 * 全部依赖原生模块（`expo-file-system` / `expo-sqlite`），单测覆盖不到。
 * 能抽成纯判断的都放在 `sync-file.ts`（版本关系、文案、上传是否放行）；
 * 这里只剩下与远端结果形态绑定的分支（404 表示云端没有库、文件不是库、
 * 版本读出来了）和全部原生调用。每个返回值都要能被界面直接展示。
 */

export interface RemoteFileResult {
  ok: boolean
  status: number
  message: string
}

export interface RemoteDownloadResult extends RemoteFileResult {
  /** 下载到本地的临时库路径（与正式库同目录，便于原子替换） */
  path?: string
  fileName?: string
  revision?: number
  updatedAt?: string
  schemaVersion?: number
  /**
   * 文件下下来了，但不是本机能用的库（旧版 JSON、缺 `meta`、文件损坏）。
   *
   * 与网络失败必须分开：前者「没有可比的版本」，覆盖它反而是用户想要的；
   * 后者才是「不知道远端是什么」，不能贸然上传。
   */
  unusable?: boolean
}

/** WebDAV PUT 真正写入成功的状态；202 之类的「已接受」不算 */
const PUT_SUCCESS_STATUSES = new Set([200, 201, 204])

/**
 * 网络操作必须有超时。
 *
 * 原生上传/下载在不设 `signal` 时没有可靠的超时：服务端不响应、DNS 卡住、或
 * 反向代理把连接挂住时，promise 可能长时间不落地，界面就一直停在「上传中」。
 * 这类卡死用户只能杀进程，比失败更糟。
 */
const UPLOAD_TIMEOUT_MS = 120_000
const DOWNLOAD_TIMEOUT_MS = 60_000

function timeoutGuard(ms: number): { signal: AbortSignal; clear: () => void } {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), ms)
  return {
    signal: controller.signal,
    clear: () => clearTimeout(timer),
  }
}

function isAbort(error: unknown): boolean {
  const name = (error as { name?: string } | null)?.name
  const message = error instanceof Error ? error.message : String(error)
  return name === 'AbortError' || /abort/i.test(message)
}

/** 临时库的用途：`prepare` 是待裁决的下载，`verify` 是上传后的回读校验，`guard` 是上传前的版本预检 */
export type TempPurpose = 'prepare' | 'verify' | 'guard'

/**
 * 临时库文件名。带用途与时间戳：
 * 用途让人一眼看出这个文件能删还是不能删，时间戳避免两次下载互相覆盖。
 */
function tempName(purpose: TempPurpose): string {
  return `incoming-${purpose}-${Date.now()}.sqlite`
}

function authHeaders(config: SyncConfig): Record<string, string> {
  return {
    Authorization: basicAuthHeader(config),
    'Content-Type': 'application/octet-stream',
  }
}

/** 删掉临时库文件。删不掉只是一份垃圾，不该让同步流程失败 */
export function deleteTempFileQuietly(path: string): void {
  try {
    const file = new File(path)
    if (file.exists) file.delete()
  } catch (error) {
    console.warn('[TradeTrace] 清理临时库失败', error)
  }
}

function networkMessage(error: unknown): string {
  const detail = error instanceof Error ? error.message : String(error)
  return `网络请求失败：${detail}`
}

function snippet(body: string): string {
  const text = body.trim()
  return text ? ` ${text.slice(0, 120)}` : ''
}

/** 正式库所在的目录。临时的远端库放在同一目录，替换时才是同盘移动 */
function databaseDirectory(): string | null {
  const path = getDatabasePath()
  if (!path) return null
  const index = path.lastIndexOf('/')
  return index > 0 ? path.slice(0, index) : null
}

/**
 * 把本机库文件 PUT 到云端，并回读校验。
 *
 * 回读不是多余的：WebDAV 服务端可能返回 2xx 却没真正落地（本项目踩过假成功的坑），
 * 所以必须比对「字节长度 + SHA-256」。
 */
export async function uploadDatabaseFile(
  config: SyncConfig,
  deviceId: string,
): Promise<RemoteFileResult> {
  const path = getDatabasePath()
  if (!path) return { ok: false, status: 0, message: '本机数据库尚未就绪，请稍后重试' }

  const file = new File(path)
  if (!file.exists) return { ok: false, status: 0, message: '本机库文件不存在，无法上传' }

  // 先把队列里还没落盘的变更写完，否则上传的是一份过期的库
  await flushWrites()

  // 上传是整库覆盖。先看清云端那份的表结构版本，比本机新就中止——
  // 否则一次上传会把「更新版本 App 写下的数据」直接抹掉，而界面还报上传成功。
  const probe = await probeRemoteSchema(config, deviceId)
  if (!probe.ok) {
    return { ok: false, status: probe.status, message: `上传前检查云端失败：${probe.message}` }
  }
  const verdict = judgeUploadByRemoteSchema(SCHEMA_VERSION, probe.schemaVersion)
  if (!verdict.allowed) return { ok: false, status: 0, message: verdict.message }

  const url = remoteUrl(config, deviceId)
  const headers = authHeaders(config)
  // 每次重试都要新的 signal：同一个 signal 被 abort 过就不能再用
  const attempt = async () => {
    const guard = timeoutGuard(UPLOAD_TIMEOUT_MS)
    try {
      return await file.upload(url, { httpMethod: 'PUT', headers, signal: guard.signal })
    } finally {
      guard.clear()
    }
  }

  try {
    let result = await attempt()
    if (result.status === 409) {
      if (!(await ensureFolders(config, deviceId))) {
        return { ok: false, status: 409, message: '云端目录创建失败，请检查应用密码权限' }
      }
      result = await attempt()
    }
    // upload() 对非 2xx 不 reject，必须自己看状态码
    if (!PUT_SUCCESS_STATUSES.has(result.status)) {
      return { ok: false, status: result.status, message: `上传失败：HTTP ${result.status}${snippet(result.body)}` }
    }

    const check = await downloadDatabaseFile(config, deviceId, 'verify')
    if (!check.ok || !check.path) {
      return { ok: false, status: check.status, message: `上传后校验失败：${check.message}` }
    }
    const remote = new File(check.path)
    try {
      if (remote.size !== file.size) {
        return { ok: false, status: result.status, message: '上传后校验失败：云端文件大小与本机不一致' }
      }
      const [localDigest, remoteDigest] = await Promise.all([
        file.digest('SHA-256'),
        remote.digest('SHA-256'),
      ])
      if (localDigest !== remoteDigest) {
        return { ok: false, status: result.status, message: '上传后校验失败：云端文件内容与本机不一致' }
      }
    } finally {
      deleteTempFileQuietly(check.path)
    }

    return { ok: true, status: result.status, message: `上传成功（HTTP ${result.status}）` }
  } catch (error) {
    if (isAbort(error)) {
      return {
        ok: false,
        status: 0,
        message: `上传超时（${UPLOAD_TIMEOUT_MS / 1000} 秒没有完成）。请检查网络后重试；库越大越慢，可在 Wi-Fi 下操作。`,
      }
    }
    return { ok: false, status: 0, message: networkMessage(error) }
  }
}

interface RemoteSchemaProbe {
  ok: boolean
  status: number
  message: string
  /** `null` 表示云端还没有库：第一次上传，没有可覆盖的东西 */
  schemaVersion: number | null
}

/**
 * 上传前读一眼云端库的表结构版本。
 *
 * 只能靠「下载下来打开」才知道版本——SQLite 的 `user_version` 藏在文件里，
 * 没有便宜的读法。这份下载不白花：上传后本来也要回读校验，代价已在预算内。
 * 云端没有文件（404）不是错误，返回 `schemaVersion: null`。
 */
async function probeRemoteSchema(
  config: SyncConfig,
  deviceId: string,
): Promise<RemoteSchemaProbe> {
  const downloaded = await downloadDatabaseFile(config, deviceId, 'guard')
  if (!downloaded.ok) {
    if (downloaded.status === 404) {
      return { ok: true, status: 404, message: '云端还没有库', schemaVersion: null }
    }
    // 文件在、但不是库（旧版 JSON、缺 meta、损坏）：没有可比的版本，
    // 上传正好把它换掉，不该拦。网络/权限失败才是「不知道远端是什么」，要拦。
    if (downloaded.unusable) {
      return {
        ok: true,
        status: downloaded.status,
        message: '云端那份不是本机可用的库',
        schemaVersion: null,
      }
    }
    return {
      ok: false,
      status: downloaded.status,
      message: downloaded.message,
      schemaVersion: null,
    }
  }

  // 只为读版本，读完就删，别在数据库目录里堆临时库
  if (downloaded.path) deleteTempFileQuietly(downloaded.path)
  return {
    ok: true,
    status: downloaded.status,
    message: '预检完成',
    schemaVersion: downloaded.schemaVersion ?? 0,
  }
}

/**
 * 下载远端库到本机 SQLite 目录下的临时文件，并读出它的版本信息。
 *
 * 打开远端库即完成「是不是合法 SQLite、有没有 meta 表」的校验——比检查文件头更强。
 */
export async function downloadDatabaseFile(
  config: SyncConfig,
  deviceId: string,
  purpose: TempPurpose,
): Promise<RemoteDownloadResult> {
  const dir = databaseDirectory()
  if (!dir) return { ok: false, status: 0, message: '本机数据库尚未就绪，请稍后重试' }

  const name = tempName(purpose)
  const destination = new File(dir, name)
  const url = remoteUrl(config, deviceId)

  try {
    if (destination.exists) destination.delete()
    const guard = timeoutGuard(DOWNLOAD_TIMEOUT_MS)
    let downloaded: File | null
    try {
      downloaded = await File.downloadFileAsync(url, destination, {
        headers: { Authorization: basicAuthHeader(config) },
        idempotent: true,
        signal: guard.signal,
      })
    } finally {
      guard.clear()
    }
    if (!downloaded) {
      return { ok: false, status: 0, message: '下载失败：服务端未返回文件' }
    }

    const inspected = await readRemoteDatabase(name)
    if (!inspected.ok) {
      destination.delete()
      // `unusable` 与网络失败分开：文件明明到手了，只是不能当库用
      return { ok: false, status: 0, message: inspected.message, unusable: true }
    }

    return {
      ok: true,
      status: 200,
      message: '下载完成',
      path: destination.uri,
      fileName: name,
      revision: inspected.revision,
      updatedAt: inspected.updatedAt,
      schemaVersion: inspected.schemaVersion,
    }
  } catch (error) {
    if (isAbort(error)) {
      return {
        ok: false,
        status: 0,
        message: `下载超时（${DOWNLOAD_TIMEOUT_MS / 1000} 秒没有完成），请检查网络后重试。请求地址：${url}`,
      }
    }
    const detail = error instanceof Error ? error.message : String(error)
    // 下载失败时 `downloadFileAsync` 只抛一个笼统的错，看不出到底是没文件、密码错还是路径错。
    // 补一次 HEAD 探测把状态码问出来——排查时这比堆栈有用得多。
    const status = await probeStatus(url, config)
    return { ok: false, status, message: describeDownloadFailure(status, url, detail) }
  }
}

/** 只在失败后调用：探测远端文件的状态码，用于解释失败原因 */
async function probeStatus(url: string, config: SyncConfig): Promise<number> {
  try {
    const response = await fetch(url, {
      method: 'HEAD',
      headers: { Authorization: basicAuthHeader(config) },
    })
    return response.status
  } catch {
    return 0
  }
}

function describeDownloadFailure(status: number, url: string, detail: string): string {
  if (status === 401) return `账号或应用密码不正确（HTTP 401）。请求地址：${url}`
  if (status === 403) return `账号没有该目录的读取权限，或请求太频繁（HTTP 403）。请求地址：${url}`
  if (status === 404) {
    return `云端没有这个文件（HTTP 404）。请确认「远程设备 ID」与目录名一致。请求地址：${url}`
  }
  if (status === 409) return `云端目录不存在（HTTP 409）。请求地址：${url}`
  if (status === 200 || status === 206) {
    // 文件确实在，但没能落盘：多半是本地目录不可写，或者传输中途被打断
    return `云端文件存在但下载没有完成（${detail}）。请求地址：${url}`
  }
  if (status >= 500) return `坚果云服务端异常（HTTP ${status}），稍后重试。请求地址：${url}`
  if (status > 0) return `下载失败（HTTP ${status}）：${detail}。请求地址：${url}`
  // 探测也失败：多半是网络层就没通
  return `无法连接坚果云（${detail}）。请求地址：${url}`
}

interface InspectResult {
  ok: boolean
  message: string
  revision: number
  updatedAt: string
  schemaVersion: number
}

/** 打开一个本地库文件读出版本信息。打不开就说明文件不是合法的库 */
async function readRemoteDatabase(name: string): Promise<InspectResult> {
  let database: SQLite.SQLiteDatabase | null = null
  try {
    database = await SQLite.openDatabaseAsync(name)
    const versionRows = await database.getAllAsync<{ user_version: number }>('PRAGMA user_version')
    const schemaVersion = versionRows[0]?.user_version ?? 0
    const metaRows = await database.getAllAsync<{ revision: number; updated_at: string }>(
      'SELECT revision, updated_at FROM meta WHERE id = 1',
    )
    const meta = metaRows[0]
    if (!meta) {
      return { ok: false, message: '云端文件不是本应用的数据库（缺少版本信息）', revision: 0, updatedAt: '', schemaVersion }
    }
    return { ok: true, message: '读取成功', revision: meta.revision, updatedAt: meta.updated_at, schemaVersion }
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error)
    const looksLikeText = /not a database|malformed|file is encrypted/i.test(detail)
    return {
      ok: false,
      message: looksLikeText
        ? `云端那份文件不是 SQLite 数据库：${detail}。若它是旧版 App 上传的 JSON，需要改名回 tradetrace.json 并走旧数据导入，不能直接当库文件用。`
        : `云端文件无法作为数据库打开：${detail}`,
      revision: 0,
      updatedAt: '',
      schemaVersion: 0,
    }
  } finally {
    if (database) {
      try {
        await database.closeAsync()
      } catch {
        // 读版本失败时的关闭失败不值得再报一次
      }
    }
  }
}
