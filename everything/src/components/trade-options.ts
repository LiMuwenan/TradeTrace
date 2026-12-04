import type { TransactionKind } from '@/data/types'

/**
 * 交易方向的分段选项：手工录入与截图导入共用一份。
 * 两处各写一份的话，改标签时很容易只改一处，界面上就出现两种叫法。
 */
export const TYPE_OPTIONS: { value: TransactionKind; label: string }[] = [
  { value: '买入', label: '买入' },
  { value: '卖出', label: '卖出' },
  { value: '股息', label: '股息' },
]
