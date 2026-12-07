import type { TransactionKind } from '../types'
import { computeDedupeKey, stockDedupeKey } from '../types'
import type { Db } from './types'

/**
 * 按当前口径重算库里全部流水的幂等键（ADR 0019）。
 *
 * 为什么必须重算：键从「股票键|日期|类型|股数|价格|手续费」变成
 * 「股票键|日期|类型|股数|价格」后，旧行存的仍是六段键。不重算的话，
 * 那些流水永远判不出重复 —— 下一次导入同一批就会全部重复入账。
 *
 * 为什么重算挂在开库路径上：任何版本落后的库（含从坚果云同步下来的旧库）
 * 打开时都会跑一次，不用逐台设备手工触发。
 *
 * 幂等：键只由行内业务字段算出，与上次存的值无关，跑几次结果都一样。
 * 因此不需要记录「从哪个版本升上来」。
 *
 * 股票键取的是**当前**的代码/名称（与运行时新增交易同一口径）：无代码的股票
 * 改名后，历史行必须跟着改名，否则新旧导入会各算一个键。找不到股票的孤儿行
 * 原样保留（理由见循环里的注释）。
 *
 * @returns 实际改动的行数（0 表示库里已经全是新键，或只剩孤儿行）
 */
export async function rekeyTransactionDedupeKeys(db: Db): Promise<number> {
  const stockRows = await db.getAllAsync<{ id: string; name: string; code: string }>(
    'SELECT id, name, code FROM stocks',
  )
  const stockKeys = new Map(stockRows.map((row) => [row.id, stockDedupeKey(row)]))

  const tradeRows = await db.getAllAsync<{
    id: string
    stock_id: string
    date: string
    type: TransactionKind
    shares: number
    price: number
    dividend: number | null
    dedupe_key: string
  }>('SELECT id, stock_id, date, type, shares, price, dividend, dedupe_key FROM transactions')

  const changed: { id: string; key: string }[] = []
  for (const row of tradeRows) {
    const stockKey = stockKeys.get(row.stock_id)
    if (stockKey === undefined) {
      // 悬空外键（同步下来的库可能带孤儿行，见 `persist.countOrphans`）：
      // 按空股票键重算会把键降级成 `|日期|类型|股数|价格`，不同股票的同类交易
      // 会因此互相撞上。宁可原样留着这个旧键，也不制造一个更错的键。
      continue
    }
    const key = computeDedupeKey(stockKey, {
      date: row.date,
      type: row.type,
      shares: row.shares,
      price: row.price,
      ...(row.dividend === null ? {} : { dividend: row.dividend }),
    })
    if (key !== row.dedupe_key) changed.push({ id: row.id, key })
  }
  if (changed.length === 0) return 0

  await db.withTransactionAsync(async () => {
    for (const item of changed) {
      await db.runAsync('UPDATE transactions SET dedupe_key = ? WHERE id = ?', [item.key, item.id])
    }
  })
  return changed.length
}
