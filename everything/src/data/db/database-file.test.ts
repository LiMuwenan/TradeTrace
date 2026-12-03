import { describe, expect, it } from 'vitest'

import { dropBackup, shouldRetireBackup, swapDatabaseFile } from './database-file'
import type { FileOps } from './database-file'

/**
 * 用内存里的「路径 -> 内容」模拟文件系统。
 *
 * 这层替身是必要的：真实实现走 `expo-file-system`，Node 里跑不起来，
 * 而「覆盖后备份还在不在」正是同步最该被锁住的行为。
 */
function fakeOps(initial: Record<string, string>): FileOps & {
  content: (path: string) => string | undefined
  failNextMove: boolean
} {
  const files = new Map(Object.entries(initial))
  const ops = {
    failNextMove: false,
    exists: (path: string) => files.has(path),
    remove: (path: string) => {
      files.delete(path)
    },
    move: (from: string, to: string) => {
      if (ops.failNextMove) {
        ops.failNextMove = false
        throw new Error('磁盘写入失败')
      }
      const content = files.get(from)
      if (content === undefined) throw new Error(`源文件不存在：${from}`)
      files.delete(from)
      files.set(to, content)
    },
    content: (path: string) => files.get(path),
  }
  return ops
}

describe('库文件替换', () => {
  it('覆盖后旧库改名成 .bak 留着，不是当场删掉', () => {
    const ops = fakeOps({ '/db/tradetrace.db': '旧库', '/db/incoming-1.sqlite': '新库' })

    const backup = swapDatabaseFile('/db/tradetrace.db', '/db/incoming-1.sqlite', ops)

    expect(backup).toBe('/db/tradetrace.db.bak')
    expect(ops.content('/db/tradetrace.db')).toBe('新库')
    // 这条是整票的重点：一次错误覆盖之后，用户手里必须还有回滚点
    expect(ops.content('/db/tradetrace.db.bak')).toBe('旧库')
    expect(ops.exists('/db/incoming-1.sqlite')).toBe(false)
  })

  it('备份留到之后清理，清掉时只动备份不动现役库', () => {
    const ops = fakeOps({ '/db/tradetrace.db': '新库', '/db/tradetrace.db.bak': '旧库' })

    expect(dropBackup('/db/tradetrace.db', ops)).toBe(true)
    expect(ops.exists('/db/tradetrace.db.bak')).toBe(false)
    expect(ops.content('/db/tradetrace.db')).toBe('新库')

    // 幂等：没有备份时再说一次也不算错
    expect(dropBackup('/db/tradetrace.db', ops)).toBe(false)
  })

  it('换入失败时把旧库换回原位，不留半截状态', () => {
    const ops = fakeOps({ '/db/tradetrace.db': '旧库' })
    ops.failNextMove = true

    expect(() =>
      swapDatabaseFile('/db/tradetrace.db', '/db/incoming-1.sqlite', ops),
    ).toThrow('磁盘写入失败')

    expect(ops.content('/db/tradetrace.db')).toBe('旧库')
    expect(ops.exists('/db/tradetrace.db.bak')).toBe(false)
  })
})

describe('启动收尾该不该退休备份', () => {
  it('正常启动、这次不是覆盖触发的：退休上次留下的备份', () => {
    expect(shouldRetireBackup({ loaded: true, justAdopted: false })).toBe(true)
  })

  it('这次启动就是覆盖本身触发的：留到下一个进程再清', () => {
    // 覆盖后立刻启动成功只证明新库是合法库，证明不了用户没点错设备
    expect(shouldRetireBackup({ loaded: true, justAdopted: true })).toBe(false)
  })

  it('库没打开或数据没读出来：备份是唯一退路，一律不删', () => {
    expect(shouldRetireBackup({ loaded: false, justAdopted: false })).toBe(false)
    expect(shouldRetireBackup({ loaded: false, justAdopted: true })).toBe(false)
  })
})
