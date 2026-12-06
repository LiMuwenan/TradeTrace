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

/** 金额 / 价格 / 股数单元格的文本归一；op 列不要用它（日期与名称不需要猜） */
export function normalizeAmountCell(text: string): string {
  return restoreThousands(collapseDigitSpaces(toHalfWidth(text)))
}

/**
 * 金额与费用被 OCR 粘进同一格：金额恒两位小数，第三位及以后只能是费用。
 * 例：`22.550.002`（金额 22,550.00 + 费用 2）归一后是 `22550.002`，
 * 拆成 `22550.00 2`，后续数字解析就能把费用也读出来。
 *
 * 只用于金额列；价格列的正常三位小数（`85.600`）不能走这一步。
 */
export function splitMergedAmountFee(text: string): string {
  return text.replace(/(-?\d[\d,]*\.\d{2})(\d+)$/, '$1 $2')
}
