import { describe, expect, it } from 'vitest'

import { shouldRetireBackup } from './database-file'

/**
 * 覆盖改走 `sqlite3_backup` 之后，只剩「回滚点什么时候退休」这一条判断在这里。
 * 「覆盖后回滚点还在不在」由 `store.ts` 的编排负责，原生调用单测覆盖不到，
 * 靠真机走一遍「下载 → 确认覆盖 → 重启」验证。
 */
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
