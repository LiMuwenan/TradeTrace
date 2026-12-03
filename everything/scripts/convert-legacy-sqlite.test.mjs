import { describe, expect, it } from 'vitest'

import { createStableId } from '../src/data/ids'
import { computeDedupeKey } from '../src/data/types'
import { dedupeKey, stableId } from './convert-legacy-sqlite.mjs'

/**
 * 转换脚本是独立进程（Node 直接跑），没法 import App 的 TS 模块，所以 ID 与幂等键
 * 的算法在里面各抄了一份。这个测试就是为了让「抄错」当场失败：
 * 两边算不出同一个值，同一份旧数据在两台设备上转换就会得到不同主键。
 */
describe('转换脚本与 App 的算法一致', () => {
  it('稳定 ID：同一 scope 得到与 createStableId 完全相同的结果', () => {
    const scopes = ['v1:account:1', 'v1:stock:23', 'v1:transaction:199', 'v1:ttrade:10', 'v1:account:12345']
    for (const scope of scopes) {
      expect(stableId(scope)).toBe(createStableId(scope))
    }
  })

  it('幂等键：买卖分支逐字一致', () => {
    const tx = { date: '2026-05-18', type: '买入', shares: 100, price: 94.86, commission: 5.09 }
    expect(dedupeKey('002594', tx)).toBe(computeDedupeKey('002594', tx))
  })

  it('幂等键：股息分支用 dividend，不用 price/commission', () => {
    const tx = { date: '2026-06-10', type: '股息', shares: 0, price: 0, commission: 0, dividend: 45 }
    expect(dedupeKey('601398', tx)).toBe(computeDedupeKey('601398', tx))
  })
})
