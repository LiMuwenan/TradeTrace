import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'vitest'

import { parseThsStatement } from '../../../everything/src/data/import/parse-ths'
import { skippedSummary } from '../../../everything/src/data/import/pipeline'
import type { OcrLine } from '../../../everything/src/data/import/types'

/**
 * 审计跑批：把一批真实截图的 OCR 结果喂给 `parseThsStatement`，逐张输出「候选笔 + 跳过行 + 原文」。
 *
 * 这不是单测：它依赖外部 OCR 产物（`ocr-rapid.json`）与真实截图，不在 `npm test` 范围内，
 * 也不会因为源码改坏而变红。它的用途是「换一批截图/换一个引擎后再看一遍全量结果」。
 * 真正的回归防线在 `everything/src/data/import/parse-ths.test.ts`。
 */

interface RawImage {
  file: string
  width: number
  height: number
  lines: { text: string; x: number; y: number; width: number; height: number; confidence?: number }[]
}

const ROOT = dirname(fileURLToPath(import.meta.url))
const TODAY = process.env.AUDIT_TODAY ?? todayString()
const SOURCE = process.env.AUDIT_OCR_JSON ?? 'ocr-rapid.json'
const LABEL = process.env.AUDIT_OCR_LABEL ?? 'RapidOCR（PaddleOCR 系离线模型）'
const OUT = process.env.AUDIT_REPORT ?? 'report.md'

/** 本地时区的 yyyy-MM-dd：解析层用它校验「日期不得晚于今天」与推断年份 */
function todayString(): string {
  const now = new Date()
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

const raw = JSON.parse(
  readFileSync(resolve(ROOT, SOURCE), 'utf8').replace(/^\uFEFF/, ''),
) as RawImage[]

function toLines(image: RawImage): OcrLine[] {
  return image.lines
    .map((line) => ({
      text: line.text.trim(),
      x: line.x,
      y: line.y,
      width: line.width,
      height: line.height,
      confidence: line.confidence ?? 1,
    }))
    .filter((line) => line.text !== '')
}

test('审计：22 张同花顺截图走 parse-ths', () => {
  const out: string[] = []
  const summary: string[] = []
  const stats: Record<string, number> = {}
  let totalRows = 0
  let totalSkipped = 0
  let imageWarnings = 0
  let rowWarnings = 0

  summary.push('| # | 文件 | OCR 行 | 模板 | 候选笔 | 跳过 | 图片警告 |')
  summary.push('|---:|---|---:|---|---:|---|---:|')

  raw.forEach((image, index) => {
    const lines = toLines(image)
    const parsed = parseThsStatement(lines, { imageWidth: image.width, today: TODAY })
    totalRows += parsed.candidates.length
    totalSkipped += parsed.skipped.length
    imageWarnings += parsed.warnings.length
    rowWarnings += parsed.candidates.reduce((sum, row) => sum + row.warnings.length, 0)
    stats[parsed.templateId] = (stats[parsed.templateId] ?? 0) + 1

    summary.push(
      `| ${index + 1} | ${image.file} | ${lines.length} | ${parsed.templateId} | ${
        parsed.candidates.length
      } | ${skippedSummary(parsed.skipped) || '—'} | ${parsed.warnings.length} |`,
    )

    out.push(`## ${index + 1}. ${image.file}`)
    out.push('')
    out.push(
      `尺寸 ${image.width}×${image.height} · 模板 \`${parsed.templateId}\` · 账户提示「${
        parsed.accountHint || '未读到'
      }」`,
    )
    if (parsed.warnings.length > 0) {
      out.push('')
      parsed.warnings.forEach((warning) => out.push(`- ⚠️ ${warning}`))
    }
    out.push('')
    out.push(`**候选 ${parsed.candidates.length} 笔**`)
    out.push('')
    if (parsed.candidates.length > 0) {
      out.push('| # | 日期 | 时间 | 类型 | 名称 | 价格 | 股数 | 金额 | 费用 | 置信 | 提示 |')
      out.push('|---:|---|---|---|---|---:|---:|---:|---:|---:|---|')
      parsed.candidates.forEach((row, i) => {
        out.push(
          `| ${i + 1} | ${row.date} | ${row.time} | ${row.type} | ${row.name} | ${row.price} | ${
            row.shares
          } | ${row.amount} | ${row.commission} | ${row.confidence.toFixed(2)} | ${
            row.warnings.join('；') || '—'
          } |`,
        )
      })
    }
    out.push('')
    if (parsed.skipped.length > 0) {
      out.push(`**跳过 ${parsed.skipped.length} 行**：${skippedSummary(parsed.skipped)}`)
      out.push('')
      out.push('| 类型 | 原因 | 原文 |')
      out.push('|---|---|---|')
      parsed.skipped.forEach((row) =>
        out.push(`| ${row.kind} | ${row.reason} | ${row.raw.replace(/\|/g, '/')} |`),
      )
      out.push('')
    }
    out.push('<details><summary>OCR 原文（引擎读到的行，按纵坐标）</summary>')
    out.push('')
    out.push('```')
    image.lines
      .slice()
      .sort((a, b) => a.y - b.y || a.x - b.x)
      .forEach((line) =>
        out.push(
          `y=${Math.round(line.y).toString().padStart(4)} x=${Math.round(line.x)
            .toString()
            .padStart(4)} | ${line.text}`,
        ),
      )
    out.push('```')
    out.push('')
    out.push('</details>')
    out.push('')
  })

  const report = [
    '# 同花顺对账单 OCR 审计',
    '',
    `- 图片目录：\`everything/assets/ocr/tonghuashun\`（${raw.length} 张）`,
    `- 识别引擎：${LABEL}`,
    '- 后续流程：`everything/src/data/import/parse-ths.ts` 原样调用（行带分组 → 列定位 → 行解析）',
    `- 解析基准日 today = ${TODAY}`,
    `- 合计：候选 ${totalRows} 笔，跳过 ${totalSkipped} 行，图片级警告 ${imageWarnings} 条，笔级提示 ${rowWarnings} 条`,
    `- 模板分布：${Object.entries(stats)
      .map(([key, value]) => `${key} ${value} 张`)
      .join('、')}`,
    '',
    '## 总览',
    '',
    ...summary,
    '',
    ...out,
  ]
  const outDir = resolve(ROOT, 'out')
  mkdirSync(outDir, { recursive: true })
  writeFileSync(resolve(outDir, OUT), report.join('\n'), 'utf8')
  writeFileSync(
    resolve(outDir, 'report.json'),
    JSON.stringify(
      raw.map((image, index) => ({
        index: index + 1,
        file: image.file,
        width: image.width,
        height: image.height,
        ocrLines: toLines(image).length,
        ...parseThsStatement(toLines(image), { imageWidth: image.width, today: TODAY }),
      })),
      null,
      2,
    ),
    'utf8',
  )

  console.log(`report -> ${resolve(outDir, OUT)} (${totalRows} rows, ${totalSkipped} skipped)`)
})
