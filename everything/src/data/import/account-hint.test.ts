import { describe, expect, it } from 'vitest'

import { accountHintStatus, parseAccountHint } from './account-hint'

describe('截图账户信息：拆分', () => {
  it('券商 + 星号尾号', () => {
    expect(parseAccountHint('浙商证券 *4768')).toEqual({ broker: '浙商', tail: '4768' })
  })

  it('没有星号、直接粘着尾号：通名后缀照样剥掉', () => {
    expect(parseAccountHint('浙商证券4768')).toEqual({ broker: '浙商', tail: '4768' })
  })

  it('带公司全称的后缀一起剥掉', () => {
    expect(parseAccountHint('浙商证券股份有限公司 *0421')).toEqual({ broker: '浙商', tail: '0421' })
    expect(parseAccountHint('华泰证券有限责任公司 889')).toEqual({ broker: '华泰', tail: '889' })
  })

  it('只有尾号：券商名为空，尾号仍可用', () => {
    expect(parseAccountHint('*4768')).toEqual({ broker: '', tail: '4768' })
  })

  it('什么都没读到：两个字段都为空', () => {
    expect(parseAccountHint('')).toEqual({ broker: '', tail: '' })
    expect(parseAccountHint('   ')).toEqual({ broker: '', tail: '' })
    expect(parseAccountHint('资金流水')).toEqual({ broker: '资金流水', tail: '' })
  })
})
describe('截图账户信息：与当前账户比对', () => {
  it('账户名里带券商核心名 → 对得上', () => {
    expect(accountHintStatus('浙商证券', '浙商证券 *4768')).toBe('match')
    expect(accountHintStatus('浙商', '浙商证券 *4768')).toBe('match')
  })

  it('账户名里带尾号 → 对得上（用户习惯用尾号区分同名账户）', () => {
    expect(accountHintStatus('浙商 4768', '浙商证券 *4768')).toBe('match')
    expect(accountHintStatus('账户4768', '浙商证券*4768')).toBe('match')
  })

  it('券商与尾号都不沾边 → 不一致', () => {
    expect(accountHintStatus('华泰', '浙商证券 *4768')).toBe('mismatch')
    expect(accountHintStatus('主账户', '*4768')).toBe('mismatch')
  })

  it('券商同名但尾号不同 → 不一致（同一券商下靠尾号区分账户）', () => {
    expect(accountHintStatus('浙商 1111', '浙商证券 *4768')).toBe('mismatch')
  })

  it('账户名不带尾号时，券商同名就算对得上', () => {
    expect(accountHintStatus('浙商证券 主账户', '浙商证券 *4768')).toBe('match')
  })

  it('截图没读到账户信息 → 不提示', () => {
    expect(accountHintStatus('华泰', '')).toBe('unknown')
    expect(accountHintStatus('华泰', '   ')).toBe('unknown')
  })

  it('既没有尾号、又不像机构名的文本 → 当成没读到，不拿噪声去比', () => {
    // 页脚、表头之类的文字可能被误当成抬头
    expect(accountHintStatus('华泰', '资金流水')).toBe('unknown')
    expect(accountHintStatus('华泰', '对账单')).toBe('unknown')
    // 带机构通名的仍会比对
    expect(accountHintStatus('华泰', '浙商证券')).toBe('mismatch')
  })

  it('账户名为空（不该出现）→ 不提示，而不是报不一致', () => {
    expect(accountHintStatus('', '浙商证券 *4768')).toBe('unknown')
  })

  it('只有尾号也能比：账户名不带券商名时仍可命中', () => {
    expect(accountHintStatus('主账户 4768', '*4768')).toBe('match')
    expect(accountHintStatus('另一个账户 5521', '*4768')).toBe('mismatch')
  })
})
