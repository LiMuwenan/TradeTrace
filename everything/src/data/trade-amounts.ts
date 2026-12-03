/**
 * 流水卡片上买入 / 卖出要显示的金额行。
 *
 * 展示口径只在这里算一次：成交额 = 价格 × |股数|；买入「应付 = 成交额 + 手续费」，
 * 卖出「实收 = 成交额 − 手续费」。页面按返回顺序逐行渲染，不再自己算钱。
 * 收益统计不走这里，仍是 `transactionCost` 与 `stats.ts` 的职责。
 *
 * 股息行保持原样（只有股息金额），因此返回空数组：股息没有成交与手续费可拆。
 */

import type { TransactionTrade } from './types'

export interface TradeAmountLine {
  label: string
  value: number
}

/** 按分四舍五入：价格三位小数乘股数常带出浮点尾差，不能直接显示到卡片上 */
function roundToCents(value: number): number {
  return Math.round(value * 100) / 100
}

/**
 * 成交净额口径：买入为「应付 = 成交额 + 手续费」，卖出为「实收 = 成交额 − 手续费」。
 *
 * 流水卡片与导入计划的金额交叉校验共用这一个算法；两边各写一遍，
 * 就会出现「卡片算 1005、导入说金额不一致」这种自相矛盾。
 */
export function netTradeAmount(input: {
  type: TransactionTrade['type']
  price: number
  shares: number
  commission: number
}): number {
  const amount = roundToCents(input.price * Math.abs(input.shares))
  const commission = roundToCents(input.commission)
  return roundToCents(input.type === '买入' ? amount + commission : amount - commission)
}

export function tradeRowLines(trade: TransactionTrade): TradeAmountLine[] {
  if (trade.type === '股息') return []

  const amount = roundToCents(trade.price * Math.abs(trade.shares))
  const commission = roundToCents(trade.commission)
  const isBuy = trade.type === '买入'
  // 净额用已取整的两个数加减，保证卡片上「成交额 ± 手续费 = 应付/实收」当场对得上
  const net = netTradeAmount(trade)

  return [
    { label: '成交额', value: amount },
    { label: '手续费', value: commission },
    { label: isBuy ? '应付' : '实收', value: net },
  ]
}
