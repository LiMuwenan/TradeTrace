import type { FeeMissing, FieldBag, OcrLine, ParseResult, ParsedRow, RawRow, SkipKind, SkippedRow } from './types'
import { normalizeAmountCell, readAmountCell } from './amount-text'
import { assignColumn, findHeaderAnchors, groupIntoBands, resolveColumns } from './layout'
import type { ColumnBounds, RowBand } from './layout'
import { AMOUNT_TOLERANCE } from './types'

export const TEMPLATE_ZHESHANG = 'ths_zheshang_v1'
export const TEMPLATE_GENERIC = 'ths_generic_v1'

export interface ParseOptions {
  imageWidth: number
  /** 用于校验「日期不得晚于今天」，格式 yyyy-MM-dd */
  today: string
}

interface OperationMatch {
  type: '买入' | '卖出' | '股息' | '税补缴' | '银证转账' | '申购配号'
  name: string
  tax: boolean
}

function clean(text: string): string {
  return text.replace(/\s+/g, ' ').trim()
}

/**
 * 操作名只可能出现在操作列的开头，给一点余量容纳「普通/证券/信用」这类前缀，
 * 以及「12-04 11:13 卖出-某股」这种把日期排在操作前面的排法。
 *
 * 筛选横幅里也有「买入」「卖出」字样（按类型筛选了“买入”、“卖出”…），
 * 它出现在句子中段，不是一笔交易，不能因为句子里有这两个字就当真。
 */
const OPERATION_HEAD = 16

const MONTH_ROW = /^[V^A-Za-z⌃\s]*(\d{4})-(\d{2})$/

/** 页脚两种：真正没有数据，或列表被截断提示调整时间范围 */
const FOOTER_ROW = /无符合条件的流水数据|更多数据请调整时间范围/
const EMPTY_ROW = /无符合条件的流水数据/

/**
 * 税补缴的操作名。末字「缴」在 OCR 里会整字漏读（审计样本 `股息红利税补-工商银行`），
 * 所以两种写法都允许末字缺省——前面的「股息红利税」/「红利税」仍在，不会把裸「税补」认成交易。
 * 刻意**不放宽到只剩「税补」两个字**：那才会把普通行误判进来。
 */
const TAX_OPERATION = /(?:股息红利税补缴?|红利税补缴?)/

const OPERATION_NAME = new RegExp(
  `银行转[存取]|申购配号|${TAX_OPERATION.source}|股息入账|卖出|买入`,
)

/**
 * OCR 会把一个字拆成两个部件读出来（真机上「缴」读成「纟敫」）。
 * 只修这一个已知拆法：把「税补」之类半截词加进关键词表会把非交易行误判成交易。
 */
const SPLIT_GLYPHS: [string, string][] = [['纟敫', '缴']]

function repairSplitGlyphs(text: string): string {
  return SPLIT_GLYPHS.reduce((out, [broken, whole]) => out.replaceAll(broken, whole), text)
}

/**
 * 国债逆回购：名称形如 `GC001`、`R-001`、`R001`，或名称位置直接被读成代码
 * （沪市 204xxx、深市 1318xx）。它按「手」计、金额是出借本金的规模，
 * 混进股票流水会让持仓与成本全错，所以丢弃而不是记一笔。
 */
const REVERSE_REPO_NAME = /^(?:GC|R)-?\d{3}$/

function isReverseRepo(name: string): boolean {
  const compact = name.replace(/\s+/g, '').toUpperCase()
  return REVERSE_REPO_NAME.test(compact) || /^(?:204\d{3}|1318\d{2})$/.test(compact)
}

/** 不计入交易、但确实是一笔流水的行：跳过记录里各占一类 */
type NonTradeKind = Extract<SkipKind, '银证转账' | '申购配号' | '逆回购'>

const NON_TRADE_REASON: Record<NonTradeKind, string> = {
  银证转账: '银证转账不计入交易',
  申购配号: '新股申购不计入交易',
  逆回购: '逆回购不计入交易',
}

function nonTradeKind(type: OperationMatch['type'], reverseRepo: boolean): NonTradeKind | null {
  if (type === '银证转账' || type === '申购配号') return type
  return reverseRepo ? '逆回购' : null
}

/** 从操作列文本判定业务类型；未匹配返回 null（表头/页脚/月份行等） */
export function matchOperation(text: string): OperationMatch | null {
  const t = clean(repairSplitGlyphs(text))
  const head = t.match(OPERATION_NAME)
  if (!head || (head.index ?? 0) > OPERATION_HEAD) return null
  if (/银行转[存取]/.test(t)) return { type: '银证转账', name: '', tax: false }
  if (/申购配号/.test(t)) return { type: '申购配号', name: '', tax: false }
  if (TAX_OPERATION.test(t)) {
    // 名字取「操作名之后、第一个空白之前」：词表只有 `TAX_OPERATION` 这一份，
    // 不再另写一条带捕获组的同款正则（两份词表早晚漂移）
    const taxHead = t.match(TAX_OPERATION)
    const rest = t.slice((taxHead?.index ?? 0) + (taxHead?.[0].length ?? 0)).replace(/^[-－—]/, '')
    return { type: '税补缴', name: clean(rest).split(' ')[0] ?? '', tax: true }
  }
  const dividend = t.match(/股息入账[-－—]?(.+?)(?=\s|$)/)
  if (dividend) return { type: '股息', name: clean(dividend[1]), tax: false }
  const sell = t.match(/(?:证券)?卖出[-－—]?(.+?)(?=\s|$)/)
  if (sell) return { type: '卖出', name: clean(sell[1]), tax: false }
  const buy = t.match(/(?:证券)?买入[-－—]?(.+?)(?=\s|$)/)
  if (buy) return { type: '买入', name: clean(buy[1]), tax: false }
  return null
}

/** 数值单元格里的数字形状：读数字与判 `--` 占位符共用一处，免得两处各写一遍 */
const NUMBER_TOKEN = /-?\d[\d,]*\.?\d*/g

function numbers(text: string): number[] {
  const found = text.match(NUMBER_TOKEN) ?? []
  return found.map((raw) => Number(raw.replace(/,/g, ''))).filter((n) => Number.isFinite(n))
}

function round2(value: number): number {
  return Math.round(value * 100) / 100
}

/** 警告里写金额时统一成千分位 + 两位小数，免得同一句里两种写法并存 */
function formatAmount(text: string): string {
  const [integer, decimal] = text.split('.')
  const sign = integer.startsWith('-') ? '-' : ''
  const body = sign ? integer.slice(1) : integer
  const grouped = body.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  return `${sign}${grouped}${decimal === undefined ? '' : `.${decimal}`}`
}

/**
 * 费用格没读出数字时，判断缺的是哪一种：`--` 是券商尚未结算，空白是没读到。
 *
 * 入参是归一后的金额格文本（全角横线已被折成 `-`）：把数字剔掉，剩下的横线才算占位符，
 * 免得把「金额为负」那个负号认成占位符。万联版式的占位符是**一根**破折号（`—`），
 * 与浙商的 `--` 同义，都算「券商尚未更新」。
 */
function feeMissingKind(amountText: string): FeeMissing {
  const rest = amountText.replace(NUMBER_TOKEN, ' ').trim()
  return /-{2,}|-\s+-|^-$/.test(rest) ? 'pending' : 'unread'
}

interface RowColumns {
  op: string
  price: string
  amount: string
  /** 金额列的逐行原文：金额与费用各占一行，读金额时不能把行界丢掉 */
  amountLines: string[]
}

function columnsOf(bands: RowBand[], bounds: ColumnBounds): RowColumns {
  const out: Record<string, string[]> = { op: [], price: [], amount: [] }
  const amountLines: string[] = []
  for (const band of bands) {
    for (const line of band.lines) {
      const column = assignColumn(line, bounds)
      // 价格/数量、金额/费用两列先做金额文本归一；操作列的日期与名称不经这一层
      const text = column === 'op' ? line.text : normalizeAmountCell(line.text)
      out[column].push(text)
      if (column === 'amount') amountLines.push(text)
    }
  }
  return {
    op: clean(out.op.join(' ')),
    price: clean(out.price.join(' ')),
    amount: clean(out.amount.join(' ')),
    amountLines,
  }
}

function averageConfidence(bands: RowBand[]): number {
  const values = bands.flatMap((band) => band.lines.map((line) => line.confidence))
  if (values.length === 0) return 0
  return values.reduce((sum, v) => sum + v, 0) / values.length
}

/**
 * 把一段行块读成字段包：操作名与股票名分开、价格与数量分开、金额与费用分开。
 *
 * 只做「图上的字 → 字段」，不判断能不能入库——字段缺了照样留空，由口径层决定
 * 这条是「无法识别」还是可入库的候选笔。别的版式拆法不同，拆完落在同一组字段上。
 */
function readThsRow(operation: OperationMatch, cells: RowColumns, blockBands: RowBand[]): RawRow {
  const fields: FieldBag = { operation: operation.type }
  if (operation.name) fields.name = operation.name

  const dateParts = extractDate(cells.op)
  if (dateParts) {
    fields.date = `${dateParts.mm}-${dateParts.dd}`
    fields.time = dateParts.time
  }

  const priceNumbers = numbers(cells.price)
  if (priceNumbers.length >= 1) fields.price = String(priceNumbers[0])
  if (priceNumbers.length >= 2) fields.shares = String(priceNumbers[1])

  const cell = readAmountCell(cells.amountLines)
  const notes: string[] = []
  if (cell.amount !== null) {
    fields.amount = cell.amount.replace(/,/g, '')
    if (cell.surplus) {
      notes.push(
        `金额格小数位多于两位，已按 ${formatAmount(cell.amount)} 记账，多出的 ${cell.surplus} 未计入费用`,
      )
    }
    if (cell.noise) notes.push(`金额格里读到第二个数 ${cell.noise}，未计入费用`)
  }
  if (cell.fee !== null) fields.fee = cell.fee.replace(/,/g, '')

  return {
    fields,
    rawBlock: blockBands.map((band) => clean(band.lines.map((line) => line.text).join(' '))),
    confidence: averageConfidence(blockBands),
    notes,
    // 费用格没读到数字时才谈「缺失」是哪一种：`--` 是券商没结算，空白是没读到
    ...(cell.fee === null ? { feeMissing: feeMissingKind(cells.amount) } : {}),
  }
}

/**
 * 找裸 `MM-DD`：四位年份的后两位（`2026-10` 里的 `26-10`）不能当成日期，
 * 所以匹配位置的前后紧邻字符不能是数字。不用 lookbehind，Hermes 上更稳。
 */
function findMonthDay(text: string): [string, string] | null {
  const pattern = /(\d{2})-(\d{2})/g
  let found = pattern.exec(text)
  while (found) {
    const before = text[found.index - 1] ?? ''
    const after = text[found.index + found[0].length] ?? ''
    if (!/\d/.test(before) && !/\d/.test(after)) return [found[1], found[2]]
    found = pattern.exec(text)
  }
  return null
}

function buildDate(
  mm: string,
  dd: string,
  time: string,
  year: number,
  today: string,
): { date: string; time: string } | null {
  const month = Number(mm)
  const day = Number(dd)
  if (month < 1 || month > 12 || day < 1 || day > 31) return null
  const date = `${year}-${mm}-${dd}`
  const parsed = new Date(`${date}T00:00:00Z`)
  // 日月不存在（02-31 这类）不靠 Date 自动进位，直接判无日期
  if (Number.isNaN(parsed.getTime()) || parsed.getUTCMonth() + 1 !== month || parsed.getUTCDate() !== day) {
    return null
  }
  if (date > today) return null
  return { date, time }
}

/**
 * 从操作格里拆出日期与时间的原文，不做校验——补年份与「不得晚于今天」是口径层的事。
 *
 * OCR 偶尔把方向与日期、日期与时间粘一起：「更11-0210:05」；日期结构本身仍固定。
 * 红利税补缴这类行只有日期没有时间：时间记空串，仍算一条流水。
 */
function extractDate(text: string): { mm: string; dd: string; time: string } | null {
  const withTime = text.match(/(\d{2})-(\d{2})\s*(\d{2}):(\d{2})/)
  if (withTime) return { mm: withTime[1], dd: withTime[2], time: `${withTime[3]}:${withTime[4]}` }

  const dayOnly = findMonthDay(text)
  return dayOnly ? { mm: dayOnly[0], dd: dayOnly[1], time: '' } : null
}

/**
 * 月份分组行与页脚：里面的涨跌数字不是成交数据，推断列边界时要排除，
 * 否则它们会落在列间空白里，把分界带偏。
 */
function isChromeBand(band: RowBand): boolean {
  return band.lines.some((line) => {
    const text = clean(line.text)
    return MONTH_ROW.test(text) || FOOTER_ROW.test(text)
  })
}

/**
 * 像不像一条流水行：带操作名（买入/卖出/股息/银证转账…）或「日期 时间」。
 *
 * 推断列边界只能用这种行——页面顶部的账户头、筛选横幅、统计卡里的数字
 * 横跨列间空白，混进来会把分界推到完全错误的位置。
 */
function isRowBand(band: RowBand): boolean {
  return band.lines.some(
    (line) =>
      matchOperation(clean(line.text)) !== null || /\d{2}-\d{2}\s*\d{2}:\d{2}/.test(line.text),
  )
}

/** 行带的整段原文：未归属行留痕、跳过记录都用它 */
function bandText(band: RowBand): string {
  return clean(band.lines.map((line) => line.text).join(' '))
}

/** 判「未归属行」只认日期或金额：状态栏那种只有时间/网速的行带、说明性横幅都不算流水 */
function hasAmount(columns: RowColumns): boolean {
  return /-?\d[\d,]*\.\d{2}/.test(`${columns.price} ${columns.amount}`)
}

function hasDate(columns: RowColumns): boolean {
  return /\d{2}-\d{2}/.test(`${columns.op} ${columns.price} ${columns.amount}`)
}

/** 跳过记录的原文：三列按「操作 | 价格/数量 | 金额/费用」排，和截图一致 */
function rawCell(columns: RowColumns): string {
  return `${columns.op} | ${columns.price} | ${columns.amount}`
}

/**
 * 这一带是不是一笔新流水的开头，而不是上一笔的日期 / 数字行。
 *
 * 操作列有文字、却不是日期或时间——包括「缴」没读出来的税补缴、
 * 任何认不出操作名的行。它们必须是行首：被上一笔的行块吞掉就是无声消失。
 */
function startsRow(opText: string): boolean {
  if (opText === '') return false
  return !/\d{2}-\d{2}/.test(opText) && !/\d{1,2}:\d{2}/.test(opText)
}

/**
 * 解析同花顺浙商证券版式。
 * 输入为 OCR 文本行，输出候选交易 + 被跳过的非交易行；不做任何网络或引擎调用。
 */
export function parseThsStatement(lines: OcrLine[], options: ParseOptions): ParseResult {
  const warnings: string[] = []
  const bands = groupIntoBands(lines)
  const header = findHeaderAnchors(lines)

  const accountLine = lines.find((line) => /证券(?:公司)?/.test(line.text) && /\*\d{3,4}/.test(line.text))
  const accountHint = accountLine ? clean(accountLine.text) : ''

  // 找到表头所在行带，只看其下方的行
  const headerBand = bands.find((band) =>
    band.lines.some((line) => line.text.includes('操作')) &&
    band.lines.some((line) => line.text.includes('金额')),
  )
  const startIndex = headerBand ? bands.indexOf(headerBand) + 1 : 0

  const bodyBands = bands
    .slice(startIndex)
    .filter((band) => !isChromeBand(band) && isRowBand(band))
  const { bounds, source, columnsTrusted } = resolveColumns(
    bodyBands.flatMap((band) => band.lines),
    header,
    options.imageWidth,
  )
  const templateId = header ? TEMPLATE_ZHESHANG : TEMPLATE_GENERIC
  if (!columnsTrusted) {
    // 分界没过自检：照常解析，但不装作可靠——整图的行默认不勾，等人核对
    warnings.push('列位不可信，请核对字段')
  } else if (source === 'body') {
    // body：表头没读到，或读到了但对不上（整条表头被认成一行），只能按流水行的列位置对齐
    warnings.push('表头没读到或对不上，已按流水行的列位置对齐，请核对字段')
  }

  const candidates: ParsedRow[] = []
  const skipped: SkippedRow[] = []
  let year = Number(options.today.slice(0, 4))

  /** 进入表体之后才计「未归属行」：表头之前的状态栏、筛选横幅不是流水 */
  let inTable = false
  /** 含日期或金额、却还没被任何一笔用掉的行带 */
  let pending: RowBand[] = []
  let pendingIndex = -1

  /** 把攒着的行带记成一条未归属行；丢行必须有痕迹，不能无声消失 */
  function flushOrphans() {
    if (pending.length === 0) return
    const index = pendingIndex
    const raw = pending.map(bandText).join(' | ')
    pending = []
    pendingIndex = -1
    // 纯文字的界面行（「已显示全部」这类）不是流水：含日期或金额才记账
    if (!/\d{2}-\d{2}/.test(raw) && !/\d[\d,]*\.\d{2}/.test(raw)) return
    skipped.push({
      rowIndex: index,
      kind: '未归属行',
      raw,
      reason: '含日期或金额，但没被任何一笔用掉',
    })
  }

  function keepOrphan(band: RowBand, bandIndex: number) {
    if (!inTable) return
    const columns = columnsOf([band], bounds)
    if (pending.length === 0) {
      // 新的一段丢行从行首或带金额的行带起头：行首就算没读到金额也要留痕
      if (!startsRow(columns.op) && !hasAmount(columns)) return
      pendingIndex = bandIndex
    } else if (!startsRow(columns.op) && !hasAmount(columns) && !hasDate(columns)) {
      return
    }
    pending.push(band)
  }

  /** 行块的终止条件：下一条行带是一笔新流水的开头，或已到页脚/空状态 */
  function startsBlock(band: RowBand): boolean {
    if (isChromeBand(band)) return true
    const opText = columnsOf([band], bounds).op
    return matchOperation(opText) !== null || MONTH_ROW.test(opText) || startsRow(opText)
  }

  let index = startIndex
  while (index < bands.length) {
    const band = bands[index]
    const opText = columnsOf([band], bounds).op

    // 月份分组行：更新年份，继续
    const month = opText.match(MONTH_ROW)
    if (month) {
      flushOrphans()
      inTable = true
      year = Number(month[1])
      index += 1
      continue
    }
    if (FOOTER_ROW.test(opText)) {
      flushOrphans()
      inTable = true
      skipped.push({ rowIndex: index, kind: EMPTY_ROW.test(opText) ? '空状态' : '页脚', raw: opText, reason: '非交易行' })
      index += 1
      continue
    }

    const operation = matchOperation(opText)
    if (!operation) {
      // 认不出的行首另起一条未归属行：相邻的两笔丢行不能并成一条，否则丢行数会少报
      if (startsRow(opText)) flushOrphans()
      keepOrphan(band, index)
      index += 1
      continue
    }
    flushOrphans()
    inTable = true

    // 行块 = 当前行带 + 后续直到下一个行首的行带（一笔行通常两三带，不设硬上限）
    const blockBands: RowBand[] = [band]
    let cursor = index + 1
    while (cursor < bands.length && !startsBlock(bands[cursor])) {
      blockBands.push(bands[cursor])
      cursor += 1
    }

    const columns = columnsOf(blockBands, bounds)
    const rowIndex = index

    // 逆回购只有买卖方向，按名称单独归一类：与银证转账同级，不算「没能识别」
    const reverseRepo =
      (operation.type === '买入' || operation.type === '卖出') && isReverseRepo(operation.name)
    const nonTrade = nonTradeKind(operation.type, reverseRepo)
    if (nonTrade) {
      skipped.push({
        rowIndex,
        kind: nonTrade,
        raw: rawCell(columns),
        reason: NON_TRADE_REASON[nonTrade],
      })
      index = cursor
      continue
    }

    const parsed = toParsedRow({
      operation,
      row: readThsRow(operation, columns, blockBands),
      rowIndex,
      templateId,
      year,
      today: options.today,
    })
    if ('skip' in parsed) {
      skipped.push({ rowIndex, kind: '无法识别', raw: rawCell(columns), reason: parsed.skip })
    } else {
      candidates.push(parsed.row)
    }
    index = cursor
  }
  flushOrphans()

  return { templateId, accountHint, candidates, skipped, warnings, columnsTrusted }
}

interface InterpretArgs {
  operation: OperationMatch
  row: RawRow
  rowIndex: number
  templateId: string
  year: number
  today: string
}

/**
 * 口径层：字段包 → 候选笔。
 *
 * 字段缺了、非法了、日期对不上今天，都在这里判；版式层只管读，不替这里猜。
 */
function toParsedRow(args: InterpretArgs): { row: ParsedRow } | { skip: string } {
  const { operation, row, rowIndex, templateId, year, today } = args
  const warnings: string[] = []
  let confidence = row.confidence

  const parts = row.fields.date ? row.fields.date.split('-') : []
  const dateInfo =
    parts.length === 2 ? buildDate(parts[0], parts[1], row.fields.time ?? '', year, today) : null
  if (!dateInfo) return { skip: '缺少可识别的日期' }

  const price = row.fields.price === undefined ? null : Number(row.fields.price)
  const shares = row.fields.shares === undefined ? null : Math.abs(Number(row.fields.shares))
  const amountValue = row.fields.amount === undefined ? null : Number(row.fields.amount)
  const feeValue = row.fields.fee === undefined ? null : Number(row.fields.fee)

  if (operation.type === '买入' || operation.type === '卖出') {
    if (price === null || shares === null) return { skip: '价格或数量缺失' }
    if (price <= 0 || shares <= 0) return { skip: '价格或数量非法' }

    // 金额格自己多出来的位与多读到的数，只有成交行才谈得上「未计入费用」
    warnings.push(...row.notes)

    if (amountValue === null) {
      warnings.push('金额缺失，费用无法交叉校验')
      confidence -= 0.25
      return {
        row: finalizeRow({
          rowIndex, templateId, rawBlock: row.rawBlock, type: operation.type, name: operation.name,
          date: dateInfo.date, time: dateInfo.time, price,
          shares: operation.type === '卖出' ? -shares : shares,
          commission: 0, dividend: undefined, amount: price * shares,
          confidence: Math.max(0.3, confidence - 0.05), warnings,
        }),
      }
    }

    const amount = Math.abs(amountValue)
    const feeShown = feeValue

    // 手续费只认截图上的那个数，缺了就记 0 并留下缺失形态；不按金额反推，也不调账户费率
    // 补算（ADR 0020）。金额本身对不对由导入计划的 0.5% 判阻断，不在这里另立一套容差
    if (feeShown !== null && feeShown < 0) {
      warnings.push('费用列读到负数，已按绝对值记账，请确认')
    }
    const feeMissing = feeShown === null ? row.feeMissing : undefined

    return {
      row: finalizeRow({
        rowIndex, templateId, rawBlock: row.rawBlock, type: operation.type, name: operation.name,
        date: dateInfo.date, time: dateInfo.time, price,
        shares: operation.type === '卖出' ? -shares : shares,
        commission: feeShown === null ? 0 : round2(Math.abs(feeShown)),
        dividend: undefined, amount: round2(amount),
        feeMissing,
        confidence, warnings,
      }),
    }
  }

  // 股息与税补缴：价格列是分红参数，不是成交价
  if (amountValue === null) return { skip: '股息金额缺失' }
  const dividend = round2(amountValue)
  const priceRaw = price
  const feeShown = feeValue

  if (operation.type === '股息' && dividend < 0) warnings.push('负股息：将按红利税补缴口径入库，请确认')
  if (operation.type === '税补缴' && dividend > 0) warnings.push('税补缴金额为正，请确认符号')
  if (feeShown !== null && Math.abs(feeShown) > AMOUNT_TOLERANCE) {
    warnings.push(`股息行存在费用 ${feeShown}，请确认`)
    confidence -= 0.1
  }

  const isTax = operation.type === '税补缴' || (operation.type === '股息' && dividend < 0)
  return {
    row: finalizeRow({
      rowIndex, templateId, rawBlock: row.rawBlock, type: '股息', name: operation.name,
      date: dateInfo.date, time: dateInfo.time, price: 0, shares: 0,
      commission: 0, dividend,
      amount: dividend, confidence,
      warnings,
      note: [
        isTax ? '股息红利税补缴' : '股息入账',
        priceRaw !== null ? `价格列原始值 ${priceRaw}（分红参数，未作为成交价）` : '',
      ].filter(Boolean).join('；'),
    }),
  }
}

interface FinalizeArgs {
  rowIndex: number
  templateId: string
  rawBlock: string[]
  type: ParsedRow['type']
  name: string
  date: string
  time: string
  price: number
  /** 带符号股数：买入正、卖出负、股息 0 */
  shares: number
  commission: number
  /** 截图没给出手续费时的形态；读到确定值时不传 */
  feeMissing?: FeeMissing
  dividend: number | undefined
  amount: number
  confidence: number
  warnings: string[]
  note?: string
}

function finalizeRow(args: FinalizeArgs): ParsedRow {
  const confidence = Math.min(0.99, Math.max(0.3, args.confidence - args.warnings.length * 0.05))
  return {
    rowIndex: args.rowIndex,
    templateId: args.templateId,
    rawBlock: args.rawBlock,
    type: args.type,
    name: args.name,
    date: args.date,
    time: args.time,
    price: args.price,
    shares: args.shares,
    commission: args.commission,
    ...(args.feeMissing ? { feeMissing: args.feeMissing } : {}),
    dividend: args.dividend,
    amount: args.amount,
    confidence,
    warnings: args.warnings,
    note: args.note,
  }
}
