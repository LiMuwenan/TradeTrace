/**
 * 压缩目标尺寸的纯算术：识别前把长边压到上限以内。
 *
 * 单独成文件是为了可单测——`image-prep.ts` 要引原生模块，在 Vitest 里跑不起来。
 */

/** 识别用的长边上限：同花顺截图原图 1260×2800，压到 2000 以内既省内存又不丢字段 */
export const MAX_LONG_EDGE = 2000

export interface PixelSize {
  width: number
  height: number
}

/**
 * 长边超过上限时等比缩到上限，返回压缩后的整数尺寸；不需要压缩返回 null。
 *
 * 只缩小不放大：小图放大会变糊，且对识别没有帮助。尺寸非法（0、负数、非有限值）一律返回 null，
 * 由调用方按「按原图识别」处理——识别失败比悄悄算出个 0×0 更好定位。
 */
export function resizeTarget(size: PixelSize): PixelSize | null {
  const { width, height } = size
  if (!Number.isFinite(width) || !Number.isFinite(height)) return null
  if (width <= 0 || height <= 0) return null

  const longEdge = Math.max(width, height)
  if (longEdge <= MAX_LONG_EDGE) return null

  // 长边直接钉到上限，短边等比取整：让长边稳定等于上限，避免四舍五入把长边算成 max-1
  if (width >= height) {
    return { width: MAX_LONG_EDGE, height: Math.max(1, Math.round((height * MAX_LONG_EDGE) / width)) }
  }
  return { width: Math.max(1, Math.round((width * MAX_LONG_EDGE) / height)), height: MAX_LONG_EDGE }
}
