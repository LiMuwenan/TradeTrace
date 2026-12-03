import { describe, expect, it } from 'vitest'

import {
  MAX_TRANSFER_AMOUNT,
  filterTransfers,
  isTransferDateAllowed,
  parseTransferAmount,
  signedTransferAmount,
  transferFilterOptions,
  transferTotals,
} from './transfer'
import type { Account, Transfer } from './types'

describe('parseTransferAmount', () => {
  it('接受正整数与最多两位小数', () => {
    expect(parseTransferAmount('1')).toBe(1)
    expect(parseTransferAmount('50000')).toBe(50000)
    expect(parseTransferAmount('1234.5')).toBe(1234.5)
    expect(parseTransferAmount('1234.56')).toBe(1234.56)
    expect(parseTransferAmount('  800.00  ')).toBe(800)
  })

  it('拒绝 0、负数与空值', () => {
    expect(parseTransferAmount('0')).toBeNull()
    expect(parseTransferAmount('0.00')).toBeNull()
    expect(parseTransferAmount('-100')).toBeNull()
    expect(parseTransferAmount('')).toBeNull()
    expect(parseTransferAmount('   ')).toBeNull()
  })

  it('拒绝三位小数与非数字', () => {
    expect(parseTransferAmount('1.234')).toBeNull()
    expect(parseTransferAmount('12a')).toBeNull()
    expect(parseTransferAmount('1,000')).toBeNull()
    expect(parseTransferAmount('1e5')).toBeNull()
    expect(parseTransferAmount('.5')).toBeNull()
  })

  it('上限 1 亿，超过即拒绝', () => {
    expect(parseTransferAmount(String(MAX_TRANSFER_AMOUNT))).toBe(MAX_TRANSFER_AMOUNT)
    expect(parseTransferAmount(`${MAX_TRANSFER_AMOUNT}.01`)).toBeNull()
    expect(parseTransferAmount('999999999')).toBeNull()
  })
})

describe('isTransferDateAllowed', () => {
  const today = '2026-12-03'

  it('今天与过去可以，未来不行', () => {
    expect(isTransferDateAllowed(today, today)).toBe(true)
    expect(isTransferDateAllowed('2026-01-01', today)).toBe(true)
    expect(isTransferDateAllowed('2026-12-04', today)).toBe(false)
    expect(isTransferDateAllowed('2027-01-01', today)).toBe(false)
  })

  it('非法日期一律拒绝', () => {
    expect(isTransferDateAllowed('2026-02-30', today)).toBe(false)
    expect(isTransferDateAllowed('2026/01/01', today)).toBe(false)
    expect(isTransferDateAllowed('', today)).toBe(false)
  })
})

const ISO = '2026-11-01T00:00:00.000Z'

const ACCOUNTS: Account[] = [
  { id: 'acc-1', name: '华泰', createdAt: ISO, updatedAt: ISO },
  { id: 'acc-2', name: '中信', createdAt: ISO, updatedAt: ISO },
  { id: 'acc-3', name: '已删账户', createdAt: ISO, updatedAt: ISO, deletedAt: ISO },
]

/** 只写关心的字段，其余审计字段统一填同一个时间 */
function makeTransfer(
  id: string,
  accountId: string,
  direction: Transfer['direction'],
  amount: number,
  extra: Partial<Transfer> = {},
): Transfer {
  return { id, accountId, direction, amount, date: '2026-11-01', createdAt: ISO, updatedAt: ISO, ...extra }
}

describe('transferFilterOptions', () => {
  it('第一项是「全部」，其余是未删除账户，顺序与账户列表一致', () => {
    expect(transferFilterOptions(ACCOUNTS)).toEqual([
      { accountId: null, label: '全部' },
      { accountId: 'acc-1', label: '华泰' },
      { accountId: 'acc-2', label: '中信' },
    ])
  })

  it('没有账户时只剩「全部」一项', () => {
    expect(transferFilterOptions([])).toEqual([{ accountId: null, label: '全部' }])
  })

  it('账户全部被删除时同样只剩「全部」', () => {
    const deleted = ACCOUNTS.filter((account) => account.deletedAt)
    expect(transferFilterOptions(deleted)).toEqual([{ accountId: null, label: '全部' }])
  })
})

describe('filterTransfers', () => {
  const transfers = [
    makeTransfer('tr-1', 'acc-1', 'in', 5000),
    makeTransfer('tr-2', 'acc-2', 'out', 800),
    makeTransfer('tr-3', 'acc-1', 'in', 1200),
    makeTransfer('tr-4', 'acc-1', 'out', 300, { deletedAt: ISO }),
  ]

  it('传 null 视为全部，并且跳过墓碑', () => {
    expect(filterTransfers(transfers, null).map((item) => item.id)).toEqual([
      'tr-1',
      'tr-2',
      'tr-3',
    ])
  })

  it('指定账户只留该账户的未删除记录，保持原有顺序', () => {
    expect(filterTransfers(transfers, 'acc-1').map((item) => item.id)).toEqual(['tr-1', 'tr-3'])
    expect(filterTransfers(transfers, 'acc-2').map((item) => item.id)).toEqual(['tr-2'])
  })

  it('账户没有记录时返回空数组', () => {
    expect(filterTransfers(transfers, 'acc-9')).toEqual([])
    expect(filterTransfers([], null)).toEqual([])
  })

  it('不修改入参', () => {
    const snapshot = [...transfers]
    filterTransfers(transfers, 'acc-1')
    expect(transfers).toEqual(snapshot)
  })
})

describe('transferTotals', () => {
  it('空列表三个数都是 0', () => {
    expect(transferTotals([])).toEqual({ inflow: 0, outflow: 0, net: 0 })
  })

  it('转入与转出分别合计，净额 = 转入 − 转出', () => {
    const totals = transferTotals([
      makeTransfer('tr-1', 'acc-1', 'in', 50000),
      makeTransfer('tr-2', 'acc-1', 'out', 12000.5),
      makeTransfer('tr-3', 'acc-1', 'in', 800),
    ])

    expect(totals).toEqual({ inflow: 50800, outflow: 12000.5, net: 38799.5 })
  })

  it('转出大于转入时净额为负', () => {
    const totals = transferTotals([
      makeTransfer('tr-1', 'acc-1', 'in', 100),
      makeTransfer('tr-2', 'acc-1', 'out', 300),
    ])

    expect(totals.net).toBe(-200)
  })

  it('墓碑记录不计入任何一项', () => {
    const totals = transferTotals([
      makeTransfer('tr-1', 'acc-1', 'in', 100),
      makeTransfer('tr-2', 'acc-1', 'out', 300, { deletedAt: ISO }),
    ])

    expect(totals).toEqual({ inflow: 100, outflow: 0, net: 100 })
  })

  it('按分取整，浮点尾差不影响净额的符号与展示', () => {
    const totals = transferTotals([
      makeTransfer('tr-1', 'acc-1', 'in', 0.1),
      makeTransfer('tr-2', 'acc-1', 'in', 0.2),
      makeTransfer('tr-3', 'acc-1', 'out', 0.3),
    ])

    expect(totals).toEqual({ inflow: 0.3, outflow: 0.3, net: 0 })
  })

  it('与 filterTransfers 串联即为单账户的分账汇总', () => {
    const transfers = [
      makeTransfer('tr-1', 'acc-1', 'in', 5000),
      makeTransfer('tr-2', 'acc-2', 'in', 900),
      makeTransfer('tr-3', 'acc-1', 'out', 2000),
    ]

    expect(transferTotals(filterTransfers(transfers, 'acc-1'))).toEqual({
      inflow: 5000,
      outflow: 2000,
      net: 3000,
    })
    expect(transferTotals(filterTransfers(transfers, null))).toEqual({
      inflow: 5900,
      outflow: 2000,
      net: 3900,
    })
  })
})

describe('signedTransferAmount', () => {
  it('转入为正、转出为负，金额本身保持正数', () => {
    expect(signedTransferAmount({ direction: 'in', amount: 5000 })).toBe(5000)
    expect(signedTransferAmount({ direction: 'out', amount: 5000 })).toBe(-5000)
  })
})
