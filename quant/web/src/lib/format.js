/** 行情展示格式：涨跌色与价格/百分比/成交额/换手率的统一格式。 */
export function quoteClass(value) {
  if (isMissing(value)) return 'text-muted-foreground'
  const number = Number(value)
  if (number > 0) return 'text-up'
  if (number < 0) return 'text-down'
  return 'text-flat'
}

/**
 * 染色格底上的涨跌色：比 quoteClass 深一档（`--up-ink` / `--down-ink`）。
 * 格底已经染了色，原色压上去对比度会掉到 4:1 以下。
 */
export function quoteInkTone(value) {
  if (isMissing(value)) return 'text-muted-foreground'
  const number = Number(value)
  if (number > 0.005) return 'text-up-ink'
  if (number < -0.005) return 'text-down-ink'
  return 'text-flat'
}

export function formatPrice(value) {
  return isMissing(value) ? '—' : Number(value).toFixed(2)
}

export function formatPercent(value) {
  if (isMissing(value)) return '—'
  const number = Number(value)
  return `${number > 0 ? '+' : ''}${number.toFixed(2)}%`
}

export function formatAmount(value) {
  if (isMissing(value)) return '—'
  const number = Number(value)
  if (Math.abs(number) >= 100_000_000) return `${(number / 100_000_000).toFixed(2)} 亿`
  if (Math.abs(number) >= 10_000) return `${(number / 10_000).toFixed(0)} 万`
  return number.toFixed(0)
}

export function formatTurn(value) {
  return isMissing(value) ? '—' : `${Number(value).toFixed(2)}%`
}

function isMissing(value) {
  return value === null || value === undefined || Number.isNaN(Number(value))
}
