import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SyncConfig } from './sync-config'
import { downloadStateFile, uploadStateFile } from './webdav'

const config: SyncConfig = {
  webdavUrl: 'https://dav.jianguoyun.com/dav/',
  username: 'user',
  password: 'pass',
  deviceId: 'a3f2c8b1',
  remoteDeviceId: 'b4e1d2c3',
  lastSyncAt: '',
}

function response(status: number, body = ''): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: vi.fn().mockResolvedValue(body),
  } as unknown as Response
}

describe('WebDAV 上传', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('PUT 成功后回读校验通过才算成功', async () => {
    const content = '{"app":"tradetrace","version":2}'
    fetchMock.mockResolvedValueOnce(response(201)).mockResolvedValueOnce(response(200, content))

    const result = await uploadStateFile(config, config.deviceId, content)

    expect(result.ok).toBe(true)
    expect(result.message).toContain('上传成功')
    expect(fetchMock.mock.calls.map((call) => call[1]?.method)).toEqual(['PUT', 'GET'])
  })

  it('PUT 返回 409 时先建目录，再重试上传并校验', async () => {
    fetchMock
      .mockResolvedValueOnce(response(409))
      .mockResolvedValueOnce(response(201))
      .mockResolvedValueOnce(response(405))
      .mockResolvedValueOnce(response(201))
      .mockResolvedValueOnce(response(200, '{}'))

    const result = await uploadStateFile(config, config.deviceId, '{}')

    expect(result.ok).toBe(true)
    expect(fetchMock.mock.calls.map((call) => call[1]?.method)).toEqual([
      'PUT',
      'MKCOL',
      'MKCOL',
      'PUT',
      'GET',
    ])
  })

  it('PUT 成功但回读不到文件时返回失败，不误报成功', async () => {
    fetchMock.mockResolvedValueOnce(response(204)).mockResolvedValueOnce(response(404))

    const result = await uploadStateFile(config, config.deviceId, '{}')

    expect(result.ok).toBe(false)
    expect(result.message).toContain('上传后校验失败')
  })

  it('服务端返回 202 时不当成上传成功', async () => {
    fetchMock.mockResolvedValueOnce(response(202))

    const result = await uploadStateFile(config, config.deviceId, '{}')

    expect(result.ok).toBe(false)
    expect(result.message).toContain('意外的 HTTP 202')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})

describe('WebDAV 下载', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('409 视为远程文件不存在，给出可理解的提示', async () => {
    fetchMock.mockResolvedValueOnce(response(409))

    const result = await downloadStateFile(config, config.remoteDeviceId)

    expect(result.ok).toBe(false)
    expect(result.status).toBe(409)
    expect(result.message).toContain('还没有上传过数据')
  })

  it('404 继续按远程文件不存在处理', async () => {
    fetchMock.mockResolvedValueOnce(response(404))

    const result = await downloadStateFile(config, config.remoteDeviceId)

    expect(result.ok).toBe(false)
    expect(result.message).toContain('还没有上传过数据')
  })
})
