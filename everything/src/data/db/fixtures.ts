import type { TradeState } from '../types'

/**
 * 存储层单测共用的样例数据。**仅供 `*.test.ts` 引用**，不进 App 业务路径。
 *
 * 刻意覆盖每一类可选字段：`time`、`sourceRef`、`expected*`、`note`、`dividend`、
 * `legacyId`、`deletedAt`——映射层最容易出错的地方就是这些字段的 NULL/undefined 往返。
 * 费率配置同时覆盖「两侧不同费率」「开关为假」「已删除」三种形态。
 */
export function sampleState(): TradeState {
  const createdAt = '2026-11-01T01:00:00.000Z'
  const updatedAt = '2026-11-02T02:00:00.000Z'

  return {
    schemaVersion: 2,
    deviceId: 'device-a',
    revision: 7,
    updatedAt: '2026-11-03T03:00:00.000Z',
    accounts: [
      { id: 'acc-1', name: '主账户', createdAt, updatedAt, legacyId: 1 },
      { id: 'acc-2', name: '已删除账户', createdAt, updatedAt, deletedAt: updatedAt },
    ],
    stocks: [
      { id: 'stk-1', accountId: 'acc-1', name: '贵州茅台', code: '600519', createdAt, updatedAt },
      {
        id: 'stk-2',
        accountId: 'acc-2',
        name: '宁德时代',
        code: '300750',
        createdAt,
        updatedAt,
        deletedAt: updatedAt,
        legacyId: 2,
      },
    ],
    transactions: [
      {
        id: 'tx-1',
        stockId: 'stk-1',
        date: '2026-11-01',
        time: '09:30:15',
        price: 1688.5,
        shares: 100,
        commission: 5.05,
        type: '买入',
        source: 'ocr',
        sourceRef: { imageHash: 'hash-1', templateId: 'ths-default', lineNo: 3 },
        dedupeKey: '600519|2026-11-01|买入|100|1688.50|5.05',
        expectedRange: '1650-1700',
        expectedBuyLow: 1650,
        expectedBuyHigh: 1700,
        note: '首仓',
        createdAt,
        updatedAt,
        legacyId: 11,
      },
      {
        id: 'tx-2',
        stockId: 'stk-1',
        date: '2026-11-02',
        price: 0,
        shares: 0,
        commission: 0,
        type: '股息',
        dividend: -12.5,
        source: 'manual',
        dedupeKey: '600519|2026-11-02|股息|0|-12.50',
        createdAt,
        updatedAt,
      },
      {
        id: 'tx-3',
        stockId: 'stk-2',
        date: '2026-11-03',
        price: 210.25,
        shares: -50,
        commission: 3.2,
        type: '卖出',
        source: 'import',
        dedupeKey: '300750|2026-11-03|卖出|-50|210.25|3.20',
        expectedSellLow: 205,
        expectedSellHigh: 215,
        createdAt,
        updatedAt,
        deletedAt: updatedAt,
      },
    ],
    tTrades: [
      {
        id: 'tt-1',
        buyTransactionId: 'tx-1',
        sellTransactionId: 'tx-3',
        shares: 50,
        createdAt,
        updatedAt,
      },
    ],
    transfers: [
      {
        id: 'tr-1',
        accountId: 'acc-1',
        direction: 'in',
        amount: 50000,
        date: '2026-11-01',
        note: '工资卡转入',
        createdAt,
        updatedAt,
        legacyId: 1,
      },
      {
        id: 'tr-2',
        accountId: 'acc-2',
        direction: 'out',
        amount: 12000.5,
        date: '2026-11-05',
        createdAt,
        updatedAt,
        deletedAt: updatedAt,
      },
    ],
    feeConfigs: [
      {
        id: 'fee-1',
        accountId: 'acc-1',
        commissionIncludesRegFee: false,
        buy: { commissionRateBp: 1.5, minCommission: 5, transferFee: true },
        sell: { commissionRateBp: 2.25, minCommission: 0, transferFee: true, stampDuty: true },
        createdAt,
        updatedAt,
      },
      {
        id: 'fee-2',
        accountId: 'acc-2',
        commissionIncludesRegFee: true,
        buy: { commissionRateBp: 0, minCommission: 0, transferFee: false },
        sell: { commissionRateBp: 2.5, minCommission: 5, transferFee: false, stampDuty: false },
        createdAt,
        updatedAt,
        deletedAt: updatedAt,
        legacyId: 3,
      },
    ],
  }
}
