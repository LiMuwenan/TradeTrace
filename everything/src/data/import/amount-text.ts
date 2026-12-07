/**
 * 金额单元格的文本归一。
 *
 * OCR 会在金额上犯两类错，都会让后续数字解析读到「看起来正常的小一号数」：
 *
 * 1. 把千分位逗号读成小数点：`-16.795.17` 实际是 `-16,795.17`。
 * 2. 逐字断开：`1 0 , 589 . 70` 实际是 `10,589.70`。
 *
 * 归一作用于**一段单元格文本**，不是逐字符替换：只把「多个小数点、最后一段去掉前导零
 * 后不超过两位」判为千分位，正常小数（`85.600`）不动。手续费与金额同列时用空格分隔，
 * 若空格两边都是完整数字就保留空格，避免把「金额 费用」粘成一个数。
 */

/** 全角数字与金额里常见的全角标点先转半角 */
const FULL_WIDTH_PUNCTUATION: Record<string, string> = {
  '．': '.',
  '，': ',',
  '－': '-',
  '—': '-',
  '−': '-',
}

function toHalfWidth(text: string): string {
  return text
    .replace(/[０-９]/g, (ch) => String.fromCharCode(ch.charCodeAt(0) - 0xfee0))
    .replace(/[．，－—−]/g, (ch) => FULL_WIDTH_PUNCTUATION[ch] ?? ch)
}

/**
 * 只在「这段文字被逐字断开」时去掉内部空格。
 *
 * 判据：按空格切开后出现了孤立的逗号/小数点碎片（如 `,`、`.`），说明空格是 OCR 插进数字里的；
 * 若没有这种碎片（金额 + 费用两段、或 `--` 占位），空格是字段分隔，必须保留。
 */
function collapseDigitSpaces(text: string): string {
  const tokens = text.split(/\s+/).filter(Boolean)
  if (tokens.length <= 1) return text.trim()
  const splitPunctuation = tokens.some((token) => token === ',' || token === '.')
  return splitPunctuation ? tokens.join('') : tokens.join(' ')
}

/** 多个小数点时把前面那些点按千分位去掉；最后一段不像金额小数就原样保留 */
function restoreThousands(text: string): string {
  return text.replace(/-?\d[\d,]*(?:\.\d+)+/g, (token) => {
    const parts = token.split('.')
    if (parts.length < 3) return token
    const tail = parts[parts.length - 1]
    // 去掉前导零后超过两位（如价格 85.600）说明不是「千分位被读成点」，不猜
    if (tail.replace(/^0+/, '').length > 2) return token
    return `${parts.slice(0, -1).join('')}.${tail}`
  })
}

/** 金额列一个行块读出来的东西：金额、费用、以及金额格自己多出来的位 */
export interface AmountCell {
  /** 金额原样数字串（含千分位），没读到为 null */
  amount: string | null
  /** 费用行读到的第一个数，没读到为 null */
  fee: string | null
  /** 金额行多出两位小数的部分，如 `22,650.002` 的 `2` */
  surplus: string
  /** 金额行里多读出来的数字（同一行不该有第二个数），没读到为空串 */
  noise: string
}

const CELL_NUMBER = /-?\d[\d,]*\.?\d*/g

/** 金额 / 价格 / 股数单元格的文本归一；op 列不要用它（日期与名称不需要猜） */
export function normalizeAmountCell(text: string): string {
  return restoreThousands(collapseDigitSpaces(toHalfWidth(text)))
}

/**
 * 读一个行块的金额列：金额与费用各占一行，先读到数字的那行是金额，之后的才是费用。
 *
 * 金额恒两位小数，费用恒在**下一行**：万联那批图里 `22,650.002` 的金额就是 22,650.00
 * （价格×股数正好对上），费用格另一行写着 `—`（券商尚未更新）。把它当「金额 + 费用 2」
 * 记账会凭空造出一笔手续费，还让金额校验走错口径，所以第三位及以后只裁掉、不记费用。
 *
 * 同一行读到两个数字也不当费用（费用不在这一行），只留痕给调用方报警。
 */
export function readAmountCell(lines: string[]): AmountCell {
  const cell: AmountCell = { amount: null, fee: null, surplus: '', noise: '' }
  for (const text of lines) {
    const tokens = text.match(CELL_NUMBER) ?? []
    if (tokens.length === 0) continue

    if (cell.amount === null) {
      const first = tokens[0] as string
      const dot = first.lastIndexOf('.')
      const decimals = dot < 0 ? 0 : first.length - dot - 1
      if (decimals > 2) {
        cell.amount = first.slice(0, dot + 3)
        cell.surplus = first.slice(dot + 3)
      } else {
        cell.amount = first
      }
      cell.noise = tokens[1] ?? ''
      continue
    }

    // 金额之后的第一条带数字的行才是费用行
    if (cell.fee === null) cell.fee = tokens[0] as string
  }
  return cell
}
