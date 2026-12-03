import * as SQLite from 'expo-sqlite'

import { serializeDatabase } from './db/expo'
import { SCHEMA_VERSION } from './db/schema'
import { flushWrites } from './db/store'
import { bytesChecksum, judgeUploadByRemoteSchema } from './sync-file'
import { remoteUrl } from './sync-config'
import type { SyncConfig } from './sync-config'
import { basicAuthHeader, ensureFolders } from './webdav'

/**
 * 库的远端读写：`PUT` 上传、`GET` 下载，**全程按字节处理**。
 *
 * 为什么不再读写磁盘文件：SQLite 库在 Expo Go 的宿主沙盒里，`expo-file-system`
 * 的权限只放行 `filesDir`/`cacheDir`，两者不是同一棵树，任何 `File` 操作都会被
 * `missing read permission` 拒掉（`exists` 甚至只安静地返回 false）。改为
 * `expo-sqlite` 的 `serializeAsync` / `deserializeDatabaseAsync` 之后，
 * 上传取字节、下载在内存里打开，完全不碰文件权限，Expo Go 与独立 APK 行为一致。
 *
 * 能抽成纯判断的都在 `sync-file.ts`（版本关系、文案、上传是否放行、校验和）；
 * 这里只剩下与远端结果形态绑定的分支和原生调用，每个返回值都要能被界面直接展示。
 */

export interface RemoteFileResult {
  ok: boolean
  status: number
  message: string
}

export interface RemoteDownloadResult extends RemoteFileResult {
  /** 云端库的完整字节；`ok` 为 true 时一定有值 */
  bytes?: Uint8Array
  revision?: number
  updatedAt?: string
  schemaVersion?: number
  /**
   * 字节到手了，但不是本机能用的库（别的应用、旧版 schema、字节损坏）。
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
 * 不设 `signal` 时没有可靠的超时：服务端不响应、DNS 卡住、反向代理把连接挂住时，
 * promise 可能长时间不落地，界面就一直停在「上传中」。这类卡死用户只能杀进程。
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
  return name === 'AbortError' || /abort|cancel/i.test(message)
}

function authHeaders(config: SyncConfig): Record<string, string> {
  return {
    Authorization: basicAuthHeader(config),
    'Content-Type': 'application/octet-stream',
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

/**
 * 把本机库序列化成字节 PUT 到云端，并回读校验。
 *
 * 回读不是多余的：WebDAV 服务端可能返回 2xx 却没真正落地（本项目踩过假成功的坑），
 * 所以必须比对「字节长度 + 校验和」。
 */
export async function uploadDatabaseFile(
  config: SyncConfig,
  deviceId: string,
): Promise<RemoteFileResult> {
  // 先把队列里还没落盘的变更写完，否则上传的是一份过期的库
  await flushWrites()
  const bytes = await serializeDatabase()
  if (bytes.byteLength === 0) {
    return { ok: false, status: 0, message: '本机库读出 0 字节，无法上传（数据库可能尚未就绪）' }
  }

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
      const response = await fetch(url, {
        method: 'PUT',
        headers,
        // 直接给 Uint8Array：RN 的 fetch 会把它转成 Blob 交给原生，二进制不会走文本通道。
        // 类型层面 `BodyInit` 没声明 BufferSource（DOM 的声明有，RN 的没有），只能断言。
        body: bytes as unknown as BodyInit,
        signal: guard.signal,
      })
      const body = await response.text().catch(() => '')
      return { status: response.status, body }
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
    if (!PUT_SUCCESS_STATUSES.has(result.status)) {
      return { ok: false, status: result.status, message: `上传失败：HTTP ${result.status}${snippet(result.body)}` }
    }

    const check = await downloadDatabaseFile(config, deviceId, 'raw')
    if (!check.ok || !check.bytes) {
      return { ok: false, status: check.status, message: `上传后校验失败：${check.message}` }
    }
    if (check.bytes.byteLength !== bytes.byteLength) {
      return {
        ok: false,
        status: result.status,
        message: `上传后校验失败：云端 ${check.bytes.byteLength} 字节，本机 ${bytes.byteLength} 字节`,
      }
    }
    if (bytesChecksum(check.bytes) !== bytesChecksum(bytes)) {
      return { ok: false, status: result.status, message: '上传后校验失败：云端内容与本机不一致' }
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
 * 只能靠「把字节读出来打开」才知道版本——`user_version` 藏在库里，没有便宜的读法。
 * 这份下载不白花：上传后本来也要回读校验，代价已在预算内。
 * 云端没有文件（404）不是错误，返回 `schemaVersion: null`。
 */
async function probeRemoteSchema(
  config: SyncConfig,
  deviceId: string,
): Promise<RemoteSchemaProbe> {
  const downloaded = await downloadDatabaseFile(config, deviceId, 'inspect')
  if (!downloaded.ok) {
    if (downloaded.status === 404) {
      return { ok: true, status: 404, message: '云端还没有库', schemaVersion: null }
    }
    // 字节在、但不是本机能用的库：没有可比的版本，上传正好把它换掉，不该拦。
    if (downloaded.unusable) {
      return {
        ok: true,
        status: downloaded.status,
        message: '云端那份不是本机可用的库',
        schemaVersion: null,
      }
    }
    return { ok: false, status: downloaded.status, message: downloaded.message, schemaVersion: null }
  }
  return {
    ok: true,
    status: downloaded.status,
    message: '预检完成',
    schemaVersion: downloaded.schemaVersion ?? 0,
  }
}

/** `inspect` 顺带在内存里打开校验版本；`raw` 只取字节（上传后的回读校验用） */
export type DownloadMode = 'inspect' | 'raw'

/**
 * 下载云端库的字节。`inspect` 模式下顺带读出版本信息。
 *
 * 校验方式是「在内存里打开这份字节」：不落盘、不建临时文件，也就没有清理问题；
 * 能打开且找得到 `meta` 才算本机的库，比检查文件头强得多。
 */
export async function downloadDatabaseFile(
  config: SyncConfig,
  deviceId: string,
  mode: DownloadMode,
): Promise<RemoteDownloadResult> {
  const url = remoteUrl(config, deviceId)

  const guard = timeoutGuard(DOWNLOAD_TIMEOUT_MS)
  let bytes: Uint8Array
  try {
    const response = await fetch(url, {
      method: 'GET',
      headers: { Authorization: basicAuthHeader(config) },
      signal: guard.signal,
    })
    if (!response.ok) {
      return { ok: false, status: response.status, message: describeDownloadStatus(response.status, url) }
    }
    bytes = new Uint8Array(await response.arrayBuffer())
  } catch (error) {
    if (isAbort(error)) {
      return {
        ok: false,
        status: 0,
        message: `下载超时（${DOWNLOAD_TIMEOUT_MS / 1000} 秒没有完成），请检查网络后重试。请求地址：${url}`,
      }
    }
    const detail = error instanceof Error ? error.message : String(error)
    return { ok: false, status: 0, message: `无法连接坚果云（${detail}）。请求地址：${url}` }
  } finally {
    guard.clear()
  }

  if (bytes.byteLength === 0) {
    // 0 字节是「上次上传中断」或服务端异常的典型残留，按库用只会在后面报坏库
    return {
      ok: false,
      status: 200,
      message: `云端那份是 0 字节的空文件，不能作为数据库使用。请在上传端重新上传一次。请求地址：${url}`,
    }
  }
  if (mode === 'raw') {
    return { ok: true, status: 200, message: '下载完成', bytes }
  }

  const inspected = await inspectDatabaseBytes(bytes)
  if (!inspected.ok) {
    // `unusable` 与网络失败分开：字节明明到手了，只是不能当库用
    return { ok: false, status: 0, message: inspected.message, unusable: true }
  }
  return {
    ok: true,
    status: 200,
    message: '下载完成',
    bytes,
    revision: inspected.revision,
    updatedAt: inspected.updatedAt,
    schemaVersion: inspected.schemaVersion,
  }
}

/** 把 HTTP 状态码翻译成用户能直接照做的说明 */
function describeDownloadStatus(status: number, url: string): string {
  if (status === 401) return `账号或应用密码不正确（HTTP 401）。请求地址：${url}`
  if (status === 403) return `账号没有该目录的读取权限，或请求太频繁（HTTP 403）。请求地址：${url}`
  if (status === 404) {
    return `云端没有这个文件（HTTP 404）。请确认「远程设备 ID」与目录名一致。请求地址：${url}`
  }
  if (status === 409) return `云端目录不存在（HTTP 409）。请求地址：${url}`
  if (status >= 500) return `坚果云服务端异常（HTTP ${status}），稍后重试。请求地址：${url}`
  return `下载失败（HTTP ${status}）。请求地址：${url}`
}

interface InspectResult {
  ok: boolean
  message: string
  revision: number
  updatedAt: string
  schemaVersion: number
}

/**
 * 在内存里打开这份字节，读出表结构版本与 `meta`。
 *
 * 打不开就说明不是合法的 SQLite；能打开但没有 `meta`，说明不是本应用的库——
 * 这时把「库里到底有哪些表」一起报出来，才能区分「旧版 schema」和「别的应用」。
 */
async function inspectDatabaseBytes(bytes: Uint8Array): Promise<InspectResult> {
  let database: SQLite.SQLiteDatabase | null = null
  try {
    database = await SQLite.deserializeDatabaseAsync(bytes)
    const versionRows = await database.getAllAsync<{ user_version: number }>('PRAGMA user_version')
    const schemaVersion = versionRows[0]?.user_version ?? 0

    const tableRows = await database.getAllAsync<{ name: string }>(
      "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name",
    )
    const tables = tableRows.map((row) => row.name)
    if (!tables.includes('meta')) {
      return {
        ok: false,
        message: describeForeignDatabase({ tables, schemaVersion }),
        revision: 0,
        updatedAt: '',
        schemaVersion,
      }
    }

    const metaRows = await database.getAllAsync<{ revision: number; updated_at: string }>(
      'SELECT revision, updated_at FROM meta WHERE id = 1',
    )
    const meta = metaRows[0]
    if (!meta) {
      return {
        ok: false,
        message: '云端库是空库：表结构齐全但没有任何数据（meta 表没有记录），没有可同步的内容',
        revision: 0,
        updatedAt: '',
        schemaVersion,
      }
    }
    return { ok: true, message: '读取成功', revision: meta.revision, updatedAt: meta.updated_at, schemaVersion }
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error)
    const looksLikeText = /not a database|malformed|file is encrypted/i.test(detail)
    return {
      ok: false,
      message: looksLikeText
        ? `云端那份不是 SQLite 数据库：${detail}。若它是旧版 App 上传的 JSON，不能直接当库文件用。`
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

/**
 * 「缺 meta 表」的两种真相，必须分开说：
 *
 * 1. 一张表都没有——字节坏了，或被别的东西覆盖过；
 * 2. 有一组表但不是我们的——旧版 schema（`t_accounts`/`t_transaction_trades` 之类）
 *    或别的应用的库，必须先迁移，不能直接覆盖本机。
 */
function describeForeignDatabase(input: { tables: string[]; schemaVersion: number }): string {
  if (input.tables.length === 0) {
    return `云端那份是空数据库：一张表都没有（表结构版本 ${input.schemaVersion}）。请在上传端重新上传一次。`
  }
  const names = input.tables.slice(0, 8).join('、')
  const more = input.tables.length > 8 ? '…' : ''
  return (
    `云端那份不是本应用的数据库：缺少 meta 表，现有表 ${names}${more}（表结构版本 ${input.schemaVersion}）。` +
    '新版库的表是 meta/accounts/stocks/transactions；若这是旧版 App 的库，需要先做数据迁移，不能直接覆盖本机。'
  )
}
