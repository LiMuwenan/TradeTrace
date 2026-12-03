import { describe, expect, it } from 'vitest'

import { sampleState } from './fixtures'
import {
  ACCOUNT_COLUMNS,
  ACCOUNT_FEE_COLUMNS,
  STOCK_COLUMNS,
  TRANSACTION_COLUMNS,
  TRANSFER_COLUMNS,
  TTRADE_COLUMNS,
  accountFeeFromRow,
  accountFeeParams,
  accountFromRow,
  accountParams,
  stockFromRow,
  stockParams,
  tTradeFromRow,
  tTradeParams,
  transactionFromRow,
  transactionParams,
  transferFromRow,
  transferParams,
} from './mappers'
import type { SqlParam } from './types'

/** 把参数数组按列名还原成一行，模拟 SQLite 读回来的模样 */
function rowFrom(columns: readonly string[], params: SqlParam[]): Record<string, unknown> {
  const row: Record<string, unknown> = {}
  columns.forEach((column, index) => {
    row[column] = params[index]
  })
  return row
}

describe('mappers 往返', () => {
  const sample = sampleState()

  it('账户：含全部可选字段的往返一致', () => {
    const account = sample.accounts[0]
    expect(accountFromRow(rowFrom(ACCOUNT_COLUMNS, accountParams(account)))).toEqual(account)
  })

  it('账户：墓碑记录往返一致', () => {
    const account = sample.accounts[1]
    const back = accountFromRow(rowFrom(ACCOUNT_COLUMNS, accountParams(account)))
    expect(back).toEqual(account)
    expect(back.deletedAt).toBe(account.deletedAt)
  })

  it('股票：含 legacyId 与墓碑的往返一致', () => {
    for (const stock of sample.stocks) {
      expect(stockFromRow(rowFrom(STOCK_COLUMNS, stockParams(stock)))).toEqual(stock)
    }
  })

  it('交易：含 time / sourceRef / expected* / note 的往返一致', () => {
    const trade = sample.transactions[0]
    const back = transactionFromRow(rowFrom(TRANSACTION_COLUMNS, transactionParams(trade)))
    expect(back).toEqual(trade)
    expect(back.sourceRef).toEqual(trade.sourceRef)
  })

  it('交易：批次标识随溯源信息一起往返，不额外加列', () => {
    const trade = {
      ...sample.transactions[0],
      sourceRef: { ...sample.transactions[0].sourceRef!, batchId: 'batch-7' },
    }
    const back = transactionFromRow(rowFrom(TRANSACTION_COLUMNS, transactionParams(trade)))
    expect(back.sourceRef).toEqual(trade.sourceRef)
    expect(back.sourceRef?.batchId).toBe('batch-7')
  })

  it('交易：股息记录的 dividend 可为负，缺失的可选字段读回为 undefined', () => {
    const dividend = sample.transactions[1]
    const back = transactionFromRow(rowFrom(TRANSACTION_COLUMNS, transactionParams(dividend)))
    expect(back).toEqual(dividend)
    expect(back.dividend).toBe(-12.5)
    expect(back.time).toBeUndefined()
    expect(back.sourceRef).toBeUndefined()
    expect(back.expectedBuyLow).toBeUndefined()
    expect(back.note).toBeUndefined()
  })

  it('交易：墓碑记录往返一致', () => {
    const trade = sample.transactions[2]
    const back = transactionFromRow(rowFrom(TRANSACTION_COLUMNS, transactionParams(trade)))
    expect(back).toEqual(trade)
    expect(back.deletedAt).toBe(trade.deletedAt)
  })

  it('做T关联：往返一致', () => {
    const tTrade = sample.tTrades[0]
    expect(tTradeFromRow(rowFrom(TTRADE_COLUMNS, tTradeParams(tTrade)))).toEqual(tTrade)
  })

  it('转账：含 note / legacyId / 墓碑的往返一致', () => {
    for (const transfer of sample.transfers ?? []) {
      expect(transferFromRow(rowFrom(TRANSFER_COLUMNS, transferParams(transfer)))).toEqual(transfer)
    }
  })

  it('费率：两侧不同费率、开关为假的往返一致', () => {
    const fee = (sample.feeConfigs ?? [])[1]
    const back = accountFeeFromRow(rowFrom(ACCOUNT_FEE_COLUMNS, accountFeeParams(fee)))
    expect(back).toEqual(fee)
    expect(back.buy.transferFee).toBe(false)
    expect(back.sell.stampDuty).toBe(false)
  })

  it('费率：墓碑记录往返一致', () => {
    const fee = (sample.feeConfigs ?? [])[1]
    const back = accountFeeFromRow(rowFrom(ACCOUNT_FEE_COLUMNS, accountFeeParams(fee)))
    expect(back.deletedAt).toBe(fee.deletedAt)
    expect(back.legacyId).toBe(3)
  })
})

describe('mappers 边界', () => {
  function tradeRow(overrides: Record<string, unknown> = {}): Record<string, unknown> {
    return {
      id: 'tx-x',
      stock_id: 'stk-1',
      date: '2026-11-01',
      price: 10,
      shares: 100,
      commission: 1,
      type: '买入',
      source: 'ocr',
      dedupe_key: 'x',
      created_at: '2026-11-01T00:00:00.000Z',
      updated_at: '2026-11-01T00:00:00.000Z',
      ...overrides,
    }
  }

  it('source_ref 不是合法 JSON 时降级为无溯源信息，不让整条流水读不出来', () => {
    expect(transactionFromRow(tradeRow({ source_ref: '{不是 JSON' })).sourceRef).toBeUndefined()
  })

  it('source_ref 缺少必填键时同样降级', () => {
    expect(
      transactionFromRow(tradeRow({ source_ref: JSON.stringify({ imageHash: 'h' }) })).sourceRef,
    ).toBeUndefined()
  })

  it('数值列是脏数据时抛错，而不是静默变成 0', () => {
    expect(() => transactionFromRow(tradeRow({ price: null }))).toThrow(/price/)
  })

  it('费率的开关落库是 0/1，不是字符串', () => {
    const fee = (sampleState().feeConfigs ?? [])[0]
    const row = rowFrom(ACCOUNT_FEE_COLUMNS, accountFeeParams(fee))
    expect(row.commission_includes_reg_fee).toBe(0)
    expect(row.buy_transfer_fee).toBe(1)
    expect(row.sell_stamp_duty).toBe(1)
  })

  it('费率的布尔列是脏数据时抛错，不猜一个真假', () => {
    const fee = (sampleState().feeConfigs ?? [])[0]
    const row = rowFrom(ACCOUNT_FEE_COLUMNS, accountFeeParams(fee))
    expect(() => accountFeeFromRow({ ...row, sell_stamp_duty: 2 })).toThrow(/sell_stamp_duty/)
  })

  it('可选字段写入为 null 而不是字符串 "undefined"', () => {
    const params = transactionParams(sampleState().transactions[1])
    const row = rowFrom(TRANSACTION_COLUMNS, params)
    expect(row.time).toBeNull()
    expect(row.source_ref).toBeNull()
    expect(row.note).toBeNull()
    expect(params).not.toContain('undefined')
  })

  it('转账：direction 是脏数据时抛错', () => {
    const transfer = (sampleState().transfers ?? [])[0]
    const row = rowFrom(TRANSFER_COLUMNS, transferParams(transfer))
    expect(() => transferFromRow({ ...row, direction: '转入' })).toThrow(/direction/)
  })

  it('转账：金额列缺失时报错，不静默变成 0', () => {
    const transfer = (sampleState().transfers ?? [])[0]
    const row = rowFrom(TRANSFER_COLUMNS, transferParams(transfer))
    expect(() => transferFromRow({ ...row, amount: null })).toThrow(/amount/)
  })
})
