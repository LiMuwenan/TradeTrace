import type { OcrLine } from '../types'

/**
 * ML Kit 返回结构的最小声明。
 *
 * 只写适配层真正用到的字段，不 import 原生包的 d.ts：
 * 这样上层与单测都不必接触原生模块，换引擎时也不用改这里的调用方。
 */
export interface MlKitFrame {
  top: number
  left: number
  width: number
  height: number
}

export interface MlKitLine {
  text?: string
  frame?: MlKitFrame
  elements?: MlKitLine[]
}

export interface MlKitBlock {
  lines?: MlKitLine[]
}

export interface MlKitResult {
  blocks?: MlKitBlock[]
}

/**
 * 把 ML Kit 的分块结果摊成平面的识别行。
 *
 * 没有坐标的行直接丢弃：解析层靠 y 坐标分组成「行块」、靠 x 坐标分列，
 * 丢了坐标的行留着也无法参与版面重建。ML Kit 不返回逐行置信度，统一记 1。
 *
 * 逐词坐标只在行内有两个以上词时带上，供诊断屏看清「这一行到底并了几格」。
 */
export function toOcrLines(result: MlKitResult): OcrLine[] {
  const lines: OcrLine[] = []
  for (const block of result.blocks ?? []) {
    for (const line of block.lines ?? []) {
      const text = (line.text ?? '').trim()
      if (text === '' || !line.frame) continue
      const parts = (line.elements ?? [])
        .filter((element) => (element.text ?? '').trim() !== '' && element.frame)
        .map((element) => ({
          text: (element.text ?? '').trim(),
          x: element.frame!.left,
          y: element.frame!.top,
          width: element.frame!.width,
          height: element.frame!.height,
        }))
      lines.push({
        text,
        x: line.frame.left,
        y: line.frame.top,
        width: line.frame.width,
        height: line.frame.height,
        confidence: 1,
        ...(parts.length > 1 ? { parts } : {}),
      })
    }
  }
  return lines
}
