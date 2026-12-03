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
  bytesChecksum,
  compareRevision,
  compareSchema,
  describeIncompatibleSchema,
  describeRelation,
  describeSchemaOnPull,
  isSchemaCompatible,
  judgeUploadByRemoteSchema,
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

  it('表结构版本按方向判定：只有云端更高才不相容', () => {
    expect(compareSchema(1, 1)).toBe('same')
    expect(compareSchema(1, 2)).toBe('remoteNewer')
    expect(compareSchema(2, 1)).toBe('remoteOlder')

    // 相等：直接读；云端更低：换入后由建表逻辑升级；云端更高：读了会错位
    expect(isSchemaCompatible(1, 1)).toBe(true)
    expect(isSchemaCompatible(2, 1)).toBe(true)
    expect(isSchemaCompatible(1, 2)).toBe(false)
  })

  it('下载提示按方向区分：云端更低说的是本机会升级，不是让用户去升 App', () => {
    const older = describeSchemaOnPull(2, 1)
    expect(older).toContain('本机')
    expect(older).toContain('升级到 2')
    expect(older).not.toContain('升级 App')

    expect(compareSchema(1, 1)).toBe('same')
    expect(describeSchemaOnPull(1, 1)).toBeNull()
    // 云端更高才成立的动作：让用户升级本机 App
    expect(describeIncompatibleSchema(1, 2)).toContain('本机 App')
    expect(describeIncompatibleSchema(1, 2)).toContain('升级')
  })
})

describe('上传前的表结构守卫', () => {
  it('云端版本更高就中止上传，并说清是云端由更新版本 App 写入', () => {
    const blocked = judgeUploadByRemoteSchema(1, 2)
    expect(blocked.allowed).toBe(false)
    expect(blocked.message).toContain('更新版本')
    // 光说「不行」没用，要给出能做的动作
    expect(blocked.message).toContain('升级')
  })

  it('相等或云端更低都放行，云端没有库也放行', () => {
    expect(judgeUploadByRemoteSchema(1, 1).allowed).toBe(true)
    // 本机更高：传上去就是把云端升上来，不是丢数据
    expect(judgeUploadByRemoteSchema(2, 1).allowed).toBe(true)
    expect(judgeUploadByRemoteSchema(1, null).allowed).toBe(true)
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

describe('上传后回读校验用的校验和', () => {
  it('同样的字节得到同样的值；参考值取自 FNV-1a 32 的标准输出', () => {
    expect(bytesChecksum(new Uint8Array([]))).toBe('811c9dc5')
    expect(bytesChecksum(new TextEncoder().encode('abc'))).toBe('1a47e90b')
  })

  it('只差一个字节也能分开——否则「长度相同但内容不同」会被当成上传成功', () => {
    expect(bytesChecksum(new TextEncoder().encode('abd'))).not.toBe(
      bytesChecksum(new TextEncoder().encode('abc')),
    )
  })

  it('与字节顺序相关（SQLite 页被打乱必须被发现）', () => {
    expect(bytesChecksum(new Uint8Array([1, 2, 3]))).not.toBe(bytesChecksum(new Uint8Array([3, 2, 1])))
  })
})
