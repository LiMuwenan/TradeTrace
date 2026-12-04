/**
 * 逐笔编辑里「用户输入 → 字段值」的解析规则。
 *
 * 单独放在领域层是因为它有明确的正确性要求：**空值与非数字一律报错，绝不回落成 0**。
 * 手续费被清空却写成 0，等于替用户确认「这笔没有费用」——这类错误进库后极难发现。
 */

export type ParsedInput = { value: number } | { error: string }
export type ParsedText = { value: string } | { error: string }

/** 金额/数量输入：容忍千分位逗号，其余非数字（含空串）都报错 */
export function parseAmountInput(label: string, text: string): ParsedInput {
  const trimmed = text.trim()
  if (!trimmed) return { error: `${label}要填数字` }
  const value = Number(trimmed.replace(/,/g, ''))
  if (!Number.isFinite(value)) return { error: `${label}要填数字` }
  return { value }
}

/** 日期：只认 yyyy-MM-dd，日历上不存在的日期交给计划层判 */
export function parseDateInput(text: string): ParsedText {
  const trimmed = text.trim()
  if (!/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) return { error: '日期按 2026-01-02 的格式填' }
  return { value: trimmed }
}

/** 时间：HH:mm 或留空（对账单有些行没有时间）；补零成两位，越界分钟也拦 */
export function parseTimeInput(text: string): ParsedText {
  const trimmed = text.trim()
  if (!trimmed) return { value: '' }
  const matched = trimmed.match(/^(\d{1,2}):(\d{2})$/)
  if (!matched) return { error: '时间按 09:35 的格式填，或留空' }
  const hour = Number(matched[1])
  const minute = Number(matched[2])
  if (hour > 23 || minute > 59) return { error: '时间超出 00:00–23:59' }
  return { value: `${String(hour).padStart(2, '0')}:${matched[2]}` }
}
