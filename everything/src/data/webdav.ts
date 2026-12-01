import { normalizeBaseUrl, SYNC_FOLDER, remotePath } from './sync-config'
import type { SyncConfig } from './sync-config'

const ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'

function utf8Bytes(text: string): number[] {
  const bytes: number[] = []
  for (let i = 0; i < text.length; i += 1) {
    const code = text.codePointAt(i) ?? 0
    if (code > 0xffff) i += 1
    if (code < 0x80) {
      bytes.push(code)
    } else if (code < 0x800) {
      bytes.push(0xc0 | (code >> 6), 0x80 | (code & 0x3f))
    } else if (code < 0x10000) {
      bytes.push(0xe0 | (code >> 12), 0x80 | ((code >> 6) & 0x3f), 0x80 | (code & 0x3f))
    } else {
      bytes.push(
        0xf0 | (code >> 18),
        0x80 | ((code >> 12) & 0x3f),
        0x80 | ((code >> 6) & 0x3f),
        0x80 | (code & 0x3f),
      )
    }
  }
  return bytes
}

/** Basic Auth 头内容（自行实现，避免依赖 btoa 在原生端缺失） */
export function encodeBasicAuth(username: string, password: string): string {
  const bytes = utf8Bytes(`${username}:${password}`)
  let output = ''
  for (let i = 0; i < bytes.length; i += 3) {
    const b0 = bytes[i]
    const b1 = bytes[i + 1]
    const b2 = bytes[i + 2]
    output += ALPHABET[b0 >> 2]
    output += ALPHABET[((b0 & 3) << 4) | (b1 === undefined ? 0 : b1 >> 4)]
    output += b1 === undefined ? '=' : ALPHABET[((b1 & 15) << 2) | (b2 === undefined ? 0 : b2 >> 6)]
    output += b2 === undefined ? '=' : ALPHABET[b2 & 63]
  }
  return output
}

/** 所有 WebDAV 请求共用的鉴权头 */
export function basicAuthHeader(config: SyncConfig): string {
  return `Basic ${encodeBasicAuth(config.username, config.password)}`
}

function authHeaders(config: SyncConfig): Record<string, string> {
  return { Authorization: basicAuthHeader(config) }
}

function folderUrl(config: SyncConfig, folder: string): string {
  return `${normalizeBaseUrl(config.webdavUrl)}${folder}`
}

/** 坚果云在目录不存在时会返回 409，这里用 MKCOL 逐级创建 */
export async function ensureFolders(config: SyncConfig, deviceId: string): Promise<boolean> {
  for (const folder of [SYNC_FOLDER, `${SYNC_FOLDER}/${deviceId}`]) {
    try {
      const response = await fetch(folderUrl(config, folder), {
        method: 'MKCOL',
        headers: authHeaders(config),
      })
      if (!response.ok && response.status !== 405) return false
    } catch {
      return false
    }
  }
  return true
}
