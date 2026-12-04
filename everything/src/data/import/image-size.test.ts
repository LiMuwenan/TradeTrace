import { describe, expect, it } from 'vitest'

import { MAX_LONG_EDGE, resizeTarget } from './image-size'

describe('压缩目标尺寸', () => {
  it('长边在上限以内：不压缩', () => {
    expect(resizeTarget({ width: 1260, height: 2000 })).toBeNull()
    expect(resizeTarget({ width: 800, height: 600 })).toBeNull()
    expect(resizeTarget({ width: 2000, height: 2000 })).toBeNull()
  })

  it('长边超过上限：等比压到上限，长边钉死、短边四舍五入', () => {
    // 同花顺截图的实际尺寸
    expect(resizeTarget({ width: 1260, height: 2800 })).toEqual({ width: 900, height: 2000 })
    // 恰好两倍：短边正好一半
    expect(resizeTarget({ width: 1500, height: 4000 })).toEqual({ width: 750, height: 2000 })
  })

  it('横图同样处理：宽为长边时压宽', () => {
    expect(resizeTarget({ width: 4000, height: 1500 })).toEqual({ width: 2000, height: 750 })
  })

  it('正方形压到上限见方', () => {
    expect(resizeTarget({ width: 3000, height: 3000 })).toEqual({ width: 2000, height: 2000 })
  })

  it('极端细长：短边至少留 1 像素，不会算出 0', () => {
    expect(resizeTarget({ width: 1, height: 9000 })).toEqual({ width: 1, height: 2000 })
    expect(resizeTarget({ width: 9000, height: 1 })).toEqual({ width: 2000, height: 1 })
  })

  it('只缩不放：小图即使放大更清晰也不处理', () => {
    expect(resizeTarget({ width: 500, height: 300 })).toBeNull()
  })

  it('尺寸非法：返回 null，交给调用方按原图识别', () => {
    expect(resizeTarget({ width: 0, height: 2800 })).toBeNull()
    expect(resizeTarget({ width: 1260, height: 0 })).toBeNull()
    expect(resizeTarget({ width: -1260, height: 2800 })).toBeNull()
    expect(resizeTarget({ width: Number.NaN, height: 2800 })).toBeNull()
    expect(resizeTarget({ width: 1260, height: Number.POSITIVE_INFINITY })).toBeNull()
  })

  it('上限是 2000（spec 定的值，改它要同步改执行文档与实测数字）', () => {
    expect(MAX_LONG_EDGE).toBe(2000)
  })
})
