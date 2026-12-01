import { beforeEach, describe, expect, it, vi } from 'vitest'

const { store } = vi.hoisted(() => {
  const storage = new Map<string, string>()
  return { store: storage }
})

vi.mock('@react-native-async-storage/async-storage', () => ({
  default: {
    getItem: vi.fn(async (key: string) => store.get(key) ?? null),
    setItem: vi.fn(async (key: string, value: string) => {
      store.set(key, value)
    }),
    removeItem: vi.fn(async (key: string) => {
      store.delete(key)
    }),
  },
}))

import { appendSyncOverride, loadSyncOverrideLog } from './repository'
import { createDeviceId, normalizeBaseUrl, remotePath, remoteUrl } from './sync-config'
import type { SyncConfig } from './sync-config'
import {
  compareRevision,
  describeIncompatibleSchema,
  describeRelation,
  isSchemaCompatible,
} from './sync-file'
import { encodeBasicAuth } from './webdav'

const config: SyncConfig = {
  webdavUrl: 'https://dav.jianguoyun.com/dav/',
  username: 'user',
  password: 'pass',
  deviceId: 'a3f2c8b1',
  remoteDeviceId: 'b4e1d2c3',
  lastSyncAt: '',
}

describe('WebDAV 配置', () => {
  it('设备 ID 为 8 位十六进制', () => {
    expect(createDeviceId()).toMatch(/^[0-9a-f]{8}$/)
  })

  it('地址补全结尾斜杠', () => {
    expect(normalizeBaseUrl('https://dav.jianguoyun.com/dav')).toBe(
      'https://dav.jianguoyun.com/dav/',
    )
  })

  it('远程路径指向库文件而不是 JSON', () => {
    expect(remotePath('a3f2c8b1')).toBe('TradeTrace/a3f2c8b1/tradetrace.sqlite')
    expect(remoteUrl(config, 'a3f2c8b1')).toBe(
      'https://dav.jianguoyun.com/dav/TradeTrace/a3f2c8b1/tradetrace.sqlite',
    )
  })

  it('Basic Auth 与标准 Base64 一致（含中文账号）', () => {
    // btoa 对非 ASCII 会抛错，用 Buffer 作为参照
    const expected = Buffer.from('张三:应用密码', 'utf8').toString('base64')
    expect(encodeBasicAuth('张三', '应用密码')).toBe(expected)
  })
})

describe('版本关系', () => {
  it('远端更大是 remoteNewer，更小是 localNewer，相等是 same', () => {
    expect(compareRevision(3, 5)).toBe('remoteNewer')
    expect(compareRevision(5, 3)).toBe('localNewer')
    expect(compareRevision(4, 4)).toBe('same')
  })

  it('提示文案带出两侧版本号，用户能看出会不会丢数据', () => {
    expect(describeRelation('remoteNewer', 3, 5)).toContain('第 5 次')
    expect(describeRelation('remoteNewer', 3, 5)).toContain('覆盖')
    expect(describeRelation('localNewer', 5, 3)).toContain('旧数据')
    expect(describeRelation('same', 4, 4)).toContain('无需下载')
  })

  it('表结构版本必须严格一致，不做向前兼容', () => {
    expect(isSchemaCompatible(1, 1)).toBe(true)
    expect(isSchemaCompatible(1, 2)).toBe(false)
    expect(isSchemaCompatible(2, 1)).toBe(false)
    expect(describeIncompatibleSchema(1, 2)).toContain('升级')
  })
})

describe('设备间覆盖记录', () => {
  beforeEach(() => {
    store.clear()
  })

  it('新的记录写在前', async () => {
    await appendSyncOverride({
      at: '2026-01-03T00:00:00.000Z',
      direction: 'pull',
      remoteDeviceId: 'b4e1d2c3',
      localRevision: 3,
      remoteRevision: 5,
    })
    await appendSyncOverride({
      at: '2026-01-04T00:00:00.000Z',
      direction: 'push',
      remoteDeviceId: 'b4e1d2c3',
      localRevision: 5,
      remoteRevision: 6,
    })

    const log = await loadSyncOverrideLog()
    expect(log.map((item) => item.remoteRevision)).toEqual([6, 5])
  })

  it('最多保留 50 条，旧的被挤掉', async () => {
    for (let index = 0; index < 55; index += 1) {
      await appendSyncOverride({
        at: `2026-01-01T00:00:${String(index).padStart(2, '0')}.000Z`,
        direction: 'pull',
        remoteDeviceId: 'b4e1d2c3',
        localRevision: index,
        remoteRevision: index + 1,
      })
    }

    const log = await loadSyncOverrideLog()
    expect(log).toHaveLength(50)
    expect(log[0]?.remoteRevision).toBe(55)
  })
})
