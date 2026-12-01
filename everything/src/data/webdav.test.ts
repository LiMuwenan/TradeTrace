import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SyncConfig } from './sync-config'
import { ensureFolders } from './webdav'

/**
 * 文本上传/下载在票 04 已被二进制实现取代（`remote-file.ts`），
 * 这里只保留目录创建——它仍是同步链路里唯一走 `fetch` 的环节。
 */

const config: SyncConfig = {
  webdavUrl: 'https://dav.jianguoyun.com/dav/',
  username: 'user',
  password: 'pass',
  deviceId: 'a3f2c8b1',
  remoteDeviceId: 'b4e1d2c3',
  lastSyncAt: '',
}

function response(status: number): Response {
  return { ok: status >= 200 && status < 300, status } as unknown as Response
}

describe('ensureFolders', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('两级目录都建成功时返回 true，并带上鉴权头', async () => {
    fetchMock.mockResolvedValue(response(201))

    expect(await ensureFolders(config, 'a3f2c8b1')).toBe(true)
    expect(fetchMock).toHaveBeenCalledTimes(2)

    const [firstUrl, firstInit] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(firstUrl).toBe('https://dav.jianguoyun.com/dav/TradeTrace')
    expect(firstInit.method).toBe('MKCOL')
    expect((firstInit.headers as Record<string, string>).Authorization).toMatch(/^Basic /)

    const [secondUrl] = fetchMock.mock.calls[1] as [string]
    expect(secondUrl).toBe('https://dav.jianguoyun.com/dav/TradeTrace/a3f2c8b1')
  })

  it('405 说明目录已存在，同样算成功', async () => {
    fetchMock.mockResolvedValue(response(405))
    expect(await ensureFolders(config, 'a3f2c8b1')).toBe(true)
  })

  it('权限不足时返回 false', async () => {
    fetchMock.mockResolvedValue(response(401))
    expect(await ensureFolders(config, 'a3f2c8b1')).toBe(false)
  })

  it('网络异常时返回 false，不抛错', async () => {
    fetchMock.mockRejectedValue(new Error('network down'))
    expect(await ensureFolders(config, 'a3f2c8b1')).toBe(false)
  })
})
