import { errorMessage } from '../../utils/errors'
import { parseThsStatement } from './parse-ths'
import type { PixelSize } from './image-size'
import type { PreparedImage, SourceImage } from './image-prep'
import type { OcrEngine, ParsedRow, SkippedRow } from './types'

/**
 * 识别流水线：把「相册选的几张图」变成「每张图的待确认笔」。
 *
 * 页面只负责选图、显示进度和渲染结果；串行、取消、单张失败都收在这里，
 * 用注入的引擎与预处理器跑，所以整段编排能在 Vitest 里断言（不碰原生模块）。
 */

export interface BatchImage extends PixelSize {
  /** 图在批次里的序号（0 起）：组头据此写「第 N 张」 */
  index: number
  /** 原图 uri，留给核对时对照原图 */
  uri: string
  /** 识别失败时为 ''（没读到图就没有内容可哈希） */
  imageHash: string
  templateId: string
  /** 截图头部读到的券商与尾号，确认页用来提示账户不一致 */
  accountHint: string
  rows: ParsedRow[]
  skipped: SkippedRow[]
  warnings: string[]
  /** 这张图没识别成功的原文；有值时 rows 必为空 */
  error?: string
}

export interface RecognizeBatchDeps {
  prepare: (image: SourceImage) => Promise<PreparedImage>
  engine: OcrEngine
  /** yyyy-MM-dd，解析时用来校验「日期不得晚于今天」 */
  today: string
  /** 开始处理第 N 张时回调（N 从 1 起），页面直接显示「第 N / 共 M 张」 */
  onProgress?: (current: number, total: number) => void
  /** 返回 true 表示用户已取消：当前这张跑完就停，不再开始下一张 */
  shouldCancel?: () => boolean
}

export interface RecognizeBatchResult {
  images: BatchImage[]
  /** 用户取消留下的半批结果；页面按取消处理、不渲染 */
  cancelled: boolean
}

/**
 * 逐张串行识别。取消只在张与张之间生效——原生识别调用没法中途打断，
 * 所以「取消」的语义是「这张跑完就停」，页面随后丢弃整批结果。
 */
export async function recognizeBatch(
  images: SourceImage[],
  deps: RecognizeBatchDeps,
): Promise<RecognizeBatchResult> {
  const total = images.length
  const results: BatchImage[] = []

  for (const [index, image] of images.entries()) {
    if (deps.shouldCancel?.()) return { images: results, cancelled: true }
    deps.onProgress?.(index + 1, total)

    try {
      const prepared = await deps.prepare(image)
      try {
        const lines = await deps.engine.recognize(prepared.uri)
        const parsed = parseThsStatement(lines, { imageWidth: prepared.width, today: deps.today })
        results.push({
          index,
          uri: image.uri,
          width: prepared.width,
          height: prepared.height,
          imageHash: prepared.imageHash,
          templateId: parsed.templateId,
          accountHint: parsed.accountHint,
          rows: parsed.candidates,
          skipped: parsed.skipped,
          warnings: parsed.warnings,
        })
      } finally {
        prepared.dispose()
      }
    } catch (error) {
      // 单张失败不影响整批：这张记成 0 笔并带上原因，其余照常识别
      results.push({
        index,
        uri: image.uri,
        width: image.width,
        height: image.height,
        imageHash: '',
        templateId: '',
        accountHint: '',
        rows: [],
        skipped: [],
        warnings: [],
        error: errorMessage(error),
      })
    }
  }

  return { images: results, cancelled: false }
}

/** 跳过的非交易行按类型汇总成一句话；没有跳过时返回 '' */
export function skippedSummary(skipped: SkippedRow[]): string {
  if (skipped.length === 0) return ''
  const counts = new Map<string, number>()
  for (const row of skipped) counts.set(row.kind, (counts.get(row.kind) ?? 0) + 1)
  const parts = [...counts.entries()].map(([kind, count]) => `${kind} ${count} 笔`)
  return `已跳过非交易行：${parts.join('、')}`
}

/** 整批识别到的待核对笔数（不含被合并的） */
export function totalRows(images: BatchImage[]): number {
  return images.reduce((sum, image) => sum + image.rows.length, 0)
}
