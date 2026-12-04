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

/** 方向标签的配色：买入红、卖出绿、股息用强调色（A 股红涨绿跌语义） */
export function typeTone(type: TransactionKind): 'buy' | 'sell' | 'dividend' {
  if (type === '买入') return 'buy'
  if (type === '卖出') return 'sell'
  return 'dividend'
}
