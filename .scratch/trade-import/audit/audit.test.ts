import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test } from 'vitest'

import { amountMismatchIssue } from '../../../everything/src/data/import/amount-check'
import { parseThsStatement } from '../../../everything/src/data/import/parse-ths'
import { skippedSummary } from '../../../everything/src/data/import/pipeline'
import {
  buildImportPlan,
  createPlanDraft,
  NON_STATEMENT_KINDS,
  planGroupLedger,
} from '../../../everything/src/data/import/plan'
import type { ImportImage } from '../../../everything/src/data/import/plan'
import type { OcrLine, ParsedRow } from '../../../everything/src/data/import/types'
import { addAccount, addStock } from '../../../everything/src/data/state'
import { createEmptyState, normalizeStockName } from '../../../everything/src/data/types'
import type { TradeState } from '../../../everything/src/data/types'

/**
 * 审计跑批：把一批真实截图的 OCR 结果喂给 `parseThsStatement`，逐张输出「候选笔 + 跳过行 + 原文」；
 * 再把同一批候选笔走一遍 `buildImportPlan`，核对金额阻断、组头账目与手续费警告档。
 *
 * 这不是单测：它依赖外部 OCR 产物（`ocr-rapid.json`）与真实截图，不在 `npm test` 范围内，
 * 换一批图就该重跑。计划层那一段带了断言——它不保证恒过，样本一变就可能红；
 * 但**回归防线仍是 `everything/src/data/import/parse-ths.test.ts` 与 `plan.test.ts` 的单测**，
 * 这里只是「这批真实图跑出来是否站得住」的体检。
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

/* ------------------------------------------------------------------ */
/* 计划层复查：金额是否真被阻断、组头账目是否自洽、手续费缺失是不是警告档 */
/* ------------------------------------------------------------------ */

const NOW = `${TODAY}T00:00:00.000Z`

/** 按这批截图里出现过的股票预建账户，让 `stock.status` 走到 `matched`——否则每行都先卡在「需指定股票」 */
function seedState(rows: ParsedRow[]): { state: TradeState; accountId: string } {
  const base = addAccount(createEmptyState('audit-device', NOW), '审计账户', NOW)
  const accountId = base.accounts[0].id
  const byName = new Map<string, { name: string; code: string }>()
  for (const row of rows) {
    const name = normalizeStockName(row.name)
    if (name === '') continue
    const found = byName.get(name)
    if (!found) byName.set(name, { name: row.name, code: row.code ?? '' })
    else if (found.code === '' && (row.code ?? '') !== '') found.code = row.code ?? ''
  }
  let state = base
  for (const stock of byName.values()) {
    state = addStock(state, { accountId, name: stock.name, code: stock.code }, NOW)
  }
  return { state, accountId }
}

test('审计：22 张同花顺截图走导入计划（金额阻断 / 组头账目 / 手续费警告档）', () => {
  const parsedAll = raw.map((image) =>
    parseThsStatement(toLines(image), { imageWidth: image.width, today: TODAY }),
  )
  const { state, accountId } = seedState(parsedAll.flatMap((item) => item.candidates))

  const images: ImportImage[] = raw.map((image, index) => ({
    imageHash: image.file,
    rows: parsedAll[index].candidates,
    skipped: parsedAll[index].skipped,
    // 列位不可信会把整图默认不勾，漏传这个字段会让审计把不可信的图当成可信
    columnsTrusted: parsedAll[index].columnsTrusted,
  }))
  const plan = buildImportPlan(state, createPlanDraft(accountId, images), TODAY)
  const groups = plan.groups
  const rows = groups.flatMap((group) => group.rows)

  // 金额自洽：独立按 amount-check 的口径重算，再与计划层的阻断逐字对账
  const issueOf = (row: (typeof rows)[number]) =>
    row.type === '股息' || row.amount === undefined || !Number.isFinite(row.price)
      ? null
      : amountMismatchIssue({ ...row, feeIncluded: !row.feeMissing })
  const amountRows = rows.filter(
    (row) => row.type !== '股息' && row.amount !== undefined && Number.isFinite(row.price),
  )
  const mismatches = rows
    .map((row) => ({ row, issue: issueOf(row) }))
    .filter((item): item is { row: (typeof rows)[number]; issue: string } => item.issue !== null)
  const mismatchBlocked = mismatches.filter(
    ({ row, issue }) => !row.selectable && !row.selected && row.blockers.includes(issue),
  )
  // 自洽的行不该被金额挡住：这里反过来用「阻断原因以金额开头」判，不依赖 issue 的完整文本
  const wronglyBlocked = rows.filter(
    (row) => issueOf(row) === null && row.blockers.some((item) => item.startsWith('成交金额与')),
  )

  // 手续费缺失：警告档（默认不勾、可勾）
  const feeMissingRows = rows.filter(
    (row) => row.feeMissing && row.commission === 0 && row.type !== '股息',
  )
  const feeWarned = feeMissingRows.filter(
    (row) => row.warnings.some((item) => item.includes('手续费')) && !row.defaultSelected,
  )

  // 组头账目：与**解析层**对账（不是拿计划层自己的两个字段互证），再验显示用的恒等式
  const ledgerBroken = groups.filter((group) => {
    const parsed = parsedAll[group.imageIndex]
    const expectedDropped = parsed.skipped.filter(
      (row) => !NON_STATEMENT_KINDS.includes(row.kind),
    ).length
    return (
      group.recognizedCount !== parsed.candidates.length ||
      group.droppedCount !== expectedDropped ||
      group.reviewCount + group.mergedCount !== group.recognizedCount ||
      group.droppedCount !== group.drops.reduce((sum, drop) => sum + drop.count, 0)
    )
  })

  const statementRows = parsedAll.reduce((sum, item) => sum + item.candidates.length, 0)
  const droppedRows = groups.reduce((sum, group) => sum + group.droppedCount, 0)
  // 组头的分母不含月份分组 / 空状态 / 页脚，这三类本就不算流水行
  const statementSkips = parsedAll.reduce(
    (sum, item) =>
      sum + item.skipped.filter((row) => !NON_STATEMENT_KINDS.includes(row.kind)).length,
    0,
  )

  const lines: string[] = []
  lines.push('# 导入计划审计（计划层）')
  lines.push('')
  lines.push(`- 解析基准日 today = ${TODAY}`)
  lines.push(`- 候选 ${statementRows} 笔 → 计划呈现 ${rows.length} 行（合并掉 ${plan.groups.reduce((s, g) => s + g.mergedCount, 0)} 笔）`)
  lines.push(
    `- 金额自洽：有金额参照 ${amountRows.length} 行，其中自洽 ${amountRows.length - mismatches.length} 行、对不上 ${mismatches.length} 行`,
  )
  lines.push(`- 对不上的行全部阻断：${mismatchBlocked.length}/${mismatches.length}`)
  lines.push(`- 自洽却被金额阻断：${wronglyBlocked.length} 行`)
  lines.push(`- 手续费缺失 ${feeMissingRows.length} 行，警告且默认不勾 ${feeWarned.length} 行`)
  lines.push(`- 组头账目不自洽的图：${ledgerBroken.length} 张`)
  lines.push(`- 丢弃行合计 ${droppedRows} 行`)
  lines.push('')
  lines.push('## 逐张组头')
  lines.push('')
  lines.push('| # | 文件 | 组头账目 | 呈现 | 合并 | 勾选 |')
  lines.push('|---:|---|---|---:|---:|---:|')
  groups.forEach((group) => {
    lines.push(
      `| ${group.imageIndex + 1} | ${group.imageHash} | ${planGroupLedger(group)} | ${group.reviewCount} | ${group.mergedCount} | ${group.selectedCount} |`,
    )
  })
  lines.push('')
  lines.push('## 对不上的行（应全部阻断）')
  lines.push('')
  if (mismatches.length === 0) lines.push('（无）')
  else {
    lines.push('| 图 | 日期 | 类型 | 名称 | 价格 | 股数 | 费用 | 截图金额 | 阻断原因 |')
    lines.push('|---:|---|---|---|---:|---:|---:|---:|---|')
    for (const { row, issue } of mismatches) {
      lines.push(
        `| ${row.imageIndex + 1} | ${row.date} | ${row.type} | ${row.stockName} | ${row.price} | ${row.shares} | ${row.commission} | ${row.amount ?? '—'} | ${issue} |`,
      )
    }
  }
  lines.push('')
  lines.push('## 手续费缺失的行（应为警告档：默认不勾、可勾）')
  lines.push('')
  if (feeMissingRows.length === 0) lines.push('（无）')
  else {
    lines.push('| 图 | 日期 | 类型 | 名称 | 价格 | 股数 | 缺失形态 | 可勾 | 默认勾 | 警告 |')
    lines.push('|---:|---|---|---|---:|---:|---|---|---|---|')
    for (const row of feeMissingRows) {
      lines.push(
        `| ${row.imageIndex + 1} | ${row.date} | ${row.type} | ${row.stockName} | ${row.price} | ${row.shares} | ${row.feeMissing} | ${row.selectable} | ${row.defaultSelected} | ${row.warnings.join('；')} |`,
      )
    }
  }

  mkdirSync(resolve(ROOT, 'out'), { recursive: true })
  writeFileSync(resolve(ROOT, 'out', 'plan-audit.md'), lines.join('\n'), 'utf8')

  // 审计自己也是一条断言：这批图的结论必须站得住，否则 ticket 15 的收账就是假的。
  // 注意 `mismatchBlocked` 在「本批没有对不上的行」时是空断言——阻断规则的真凭据在
  // `amount-check.test.ts` 与 `plan.test.ts` 的单测里，别拿这条空集当证据。
  expect(mismatchBlocked).toHaveLength(mismatches.length)
  expect(wronglyBlocked).toHaveLength(0)
  expect(feeWarned).toHaveLength(feeMissingRows.length)
  expect(ledgerBroken).toHaveLength(0)
  expect(droppedRows).toBe(statementSkips)
  console.log(
    `plan-audit -> ${resolve(ROOT, 'out', 'plan-audit.md')} (${rows.length} rows, ${mismatches.length} mismatch, ${feeMissingRows.length} fee-missing)`,
  )
})
