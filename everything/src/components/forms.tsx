import { useEffect, useMemo, useState } from 'react'
import { Pressable, Text, View } from 'react-native'

import { Button, Divider, Field, Pill, RowButton, Segmented, Sheet, SwitchRow } from '@/components/ui'
import {
  DEFAULT_FEE_FLAGS,
  REFERENCE_COMMISSION_BP,
  REFERENCE_MIN_COMMISSION,
  REG_FEE_RATE_PERCENT,
  STAMP_DUTY_RATE_PERCENT,
  TRANSFER_FEE_RATE_PERCENT,
  activeFeeConfig,
  formatCommissionRateBp,
  formatMoneyInput,
  parseCommissionRateBp,
  parseMoneyInput,
} from '@/data/fee-config'
import { calculateFee, canAutoCalcFee, feeText } from '@/data/fee-calc'
import { useTrade } from '@/data/trade-context'
import { availableBuys, tTradesBySell } from '@/data/stats'
import {
  isTransferDateAllowed,
  parseTransferAmount,
  transferDirectionLabel,
} from '@/data/transfer'
import type {
  AccountFeeConfig,
  TransactionKind,
  TransactionTrade,
  TransferDirection,
} from '@/data/types'
import { colors, radius, spacing, typography } from '@/theme/tokens'
import { formatNumber, formatPrice, isValidDateString, shortDate, todayString } from '@/utils/format'

const TYPE_OPTIONS: { value: TransactionKind; label: string }[] = [
  { value: '买入', label: '买入' },
  { value: '卖出', label: '卖出' },
  { value: '股息', label: '股息' },
]

const DIRECTION_OPTIONS: { value: TransferDirection; label: string }[] = [
  { value: 'in', label: transferDirectionLabel('in') },
  { value: 'out', label: transferDirectionLabel('out') },
]

function parseNumber(value: string): number | undefined {
  const parsed = Number(value.trim())
  return Number.isFinite(parsed) ? parsed : undefined
}

function fixed(value: number): string {
  return value.toFixed(3)
}

interface FeeSideFields {
  rate: string
  min: string
  transfer: boolean
}

/** 手续费字段的三种归属：自动算 / 用户手填后锁定 / 刚被清空待失焦重算 */
type FeeMode = 'auto' | 'manual' | 'blank'

interface FeeFormState {
  buy: FeeSideFields
  sell: FeeSideFields & { stamp: boolean }
  includesRegFee: boolean
}

/** 未配置时不预填任何默认值：佣金率与最低佣金留空，只有开关给初值 */
function feeFormOf(config: AccountFeeConfig | undefined): FeeFormState {
  if (!config) {
    return {
      buy: { rate: '', min: '', transfer: DEFAULT_FEE_FLAGS.transferFee },
      sell: {
        rate: '',
        min: '',
        transfer: DEFAULT_FEE_FLAGS.transferFee,
        stamp: DEFAULT_FEE_FLAGS.stampDuty,
      },
      includesRegFee: DEFAULT_FEE_FLAGS.commissionIncludesRegFee,
    }
  }
  return {
    buy: {
      rate: formatCommissionRateBp(config.buy.commissionRateBp),
      min: formatMoneyInput(config.buy.minCommission),
      transfer: config.buy.transferFee,
    },
    sell: {
      rate: formatCommissionRateBp(config.sell.commissionRateBp),
      min: formatMoneyInput(config.sell.minCommission),
      transfer: config.sell.transferFee,
      stamp: config.sell.stampDuty,
    },
    includesRegFee: config.commissionIncludesRegFee,
  }
}

/** 账户费率表单：买入组没有印花税，卖出组才有 */
export function AccountFeeSheet({
  visible,
  accountId,
  onClose,
}: {
  visible: boolean
  accountId: string
  onClose: () => void
}) {
  const { state, actions } = useTrade()
  const config = useMemo(() => activeFeeConfig(state, accountId), [state, accountId])
  const [form, setForm] = useState<FeeFormState>(() => feeFormOf(undefined))
  const [error, setError] = useState('')

  useEffect(() => {
    if (!visible) return
    setForm(feeFormOf(config))
    setError('')
  }, [visible, config])

  function patchBuy(patch: Partial<FeeSideFields>) {
    setForm((current) => ({ ...current, buy: { ...current.buy, ...patch } }))
    setError('')
  }

  function patchSell(patch: Partial<FeeSideFields & { stamp: boolean }>) {
    setForm((current) => ({ ...current, sell: { ...current.sell, ...patch } }))
    setError('')
  }

  function submit() {
    const buyRate = parseCommissionRateBp(form.buy.rate)
    if (buyRate === null) {
      setError('买入佣金率请填 0～30 的数字，单位是万分之（万 2.5 填 2.5）')
      return
    }
    const sellRate = parseCommissionRateBp(form.sell.rate)
    if (sellRate === null) {
      setError('卖出佣金率请填 0～30 的数字，单位是万分之（万 2.5 填 2.5）')
      return
    }
    // 最低佣金留空按 0 处理（不设最低）；整份配置不存在才是「未配置」
    const buyMin = form.buy.min.trim() ? parseMoneyInput(form.buy.min) : 0
    if (buyMin === null) {
      setError('买入最低佣金请填不小于 0 的金额，最多两位小数')
      return
    }
    const sellMin = form.sell.min.trim() ? parseMoneyInput(form.sell.min) : 0
    if (sellMin === null) {
      setError('卖出最低佣金请填不小于 0 的金额，最多两位小数')
      return
    }
    actions.saveFeeConfig({
      accountId,
      commissionIncludesRegFee: form.includesRegFee,
      buy: { commissionRateBp: buyRate, minCommission: buyMin, transferFee: form.buy.transfer },
      sell: {
        commissionRateBp: sellRate,
        minCommission: sellMin,
        transferFee: form.sell.transfer,
        stampDuty: form.sell.stamp,
      },
    })
    onClose()
  }

  return (
    <Sheet
      visible={visible}
      title="交易费率"
      onClose={onClose}
      footer={
        <>
          <Button label="取消" variant="secondary" onPress={onClose} />
          <Button label="保存" onPress={submit} />
        </>
      }
    >
      <Text style={styles.groupLabel}>买入</Text>
      <Field
        label="佣金率（万分之）"
        value={form.buy.rate}
        onChangeText={(text) => patchBuy({ rate: text })}
        keyboardType="decimal-pad"
        placeholder={`例如 ${REFERENCE_COMMISSION_BP}，即万 ${REFERENCE_COMMISSION_BP}`}
      />
      <Field
        label="最低佣金（元）"
        value={form.buy.min}
        onChangeText={(text) => patchBuy({ min: text })}
        keyboardType="decimal-pad"
        placeholder={`例如 ${REFERENCE_MIN_COMMISSION}；留空表示不设最低`}
      />
      <SwitchRow
        label="收过户费"
        description={`费率固定 ${TRANSFER_FEE_RATE_PERCENT}%，沪深 A 股双边收取`}
        value={form.buy.transfer}
        onToggle={(value) => patchBuy({ transfer: value })}
      />

      <Text style={styles.groupLabel}>卖出</Text>
      <Field
        label="佣金率（万分之）"
        value={form.sell.rate}
        onChangeText={(text) => patchSell({ rate: text })}
        keyboardType="decimal-pad"
        placeholder={`例如 ${REFERENCE_COMMISSION_BP}，即万 ${REFERENCE_COMMISSION_BP}`}
      />
      <Field
        label="最低佣金（元）"
        value={form.sell.min}
        onChangeText={(text) => patchSell({ min: text })}
        keyboardType="decimal-pad"
        placeholder={`例如 ${REFERENCE_MIN_COMMISSION}；留空表示不设最低`}
      />
      <SwitchRow
        label="收过户费"
        description={`费率固定 ${TRANSFER_FEE_RATE_PERCENT}%，沪深 A 股双边收取`}
        value={form.sell.transfer}
        onToggle={(value) => patchSell({ transfer: value })}
      />
      <SwitchRow
        label="收印花税"
        description={`费率固定 ${STAMP_DUTY_RATE_PERCENT}%，只在卖出单边征收`}
        value={form.sell.stamp}
        onToggle={(value) => patchSell({ stamp: value })}
      />

      <Divider />
      <SwitchRow
        label="佣金已含规费"
        description={`全佣账户保持开启；净佣账户关闭，计算时另加规费 ${REG_FEE_RATE_PERCENT}%`}
        value={form.includesRegFee}
        onToggle={(value) => {
          setForm((current) => ({ ...current, includesRegFee: value }))
          setError('')
        }}
      />
      {error ? <Text style={styles.error}>{error}</Text> : null}
    </Sheet>
  )
}

export function TransactionForm({
  visible,
  stockId,
  editing,
  onClose,
}: {
  visible: boolean
  stockId: string
  editing: TransactionTrade | null
  onClose: () => void
}) {
  const { state, actions } = useTrade()
  const [date, setDate] = useState(todayString())
  const [type, setType] = useState<TransactionKind>('买入')
  const [price, setPrice] = useState('')
  const [shares, setShares] = useState('')
  const [commission, setCommission] = useState('')
  /**
   * 手续费由谁决定：`auto` 跟随规则重算、`manual` 用户手填后锁定、
   * `blank` 刚被清空但还没失焦（此时保持空白，不立刻回填）。
   * 这是表单内的会话状态，不进数据模型。
   */
  const [feeMode, setFeeMode] = useState<FeeMode>('auto')
  const [dividend, setDividend] = useState('')
  const [note, setNote] = useState('')
  const [useExpected, setUseExpected] = useState(false)
  const [ratio, setRatio] = useState('0.015-0.02')
  const [buyLow, setBuyLow] = useState('')
  const [buyHigh, setBuyHigh] = useState('')
  const [sellLow, setSellLow] = useState('')
  const [sellHigh, setSellHigh] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})

  // 费率跟着股票所属账户走；账户没配过费率就是 undefined，一律不自动计算
  const feeConfig = useMemo(() => {
    const stock = state.stocks.find((item) => item.id === stockId && !item.deletedAt)
    return stock ? activeFeeConfig(state, stock.accountId) : undefined
  }, [state, stockId])

  // 导入与 OCR 手续费来自对账单，历史交易编辑时也保持用户已有的数字
  const autoAllowed = canAutoCalcFee({
    source: editing?.source ?? 'manual',
    editing: editing !== null,
  })

  const autoFee = useMemo(
    () =>
      calculateFee({
        side: type === '卖出' ? 'sell' : 'buy',
        price: parseNumber(price) ?? 0,
        shares: parseNumber(shares) ?? 0,
        config: feeConfig,
      }),
    [type, price, shares, feeConfig],
  )

  useEffect(() => {
    if (!visible) return
    setErrors({})
    setFeeMode('auto')
    if (editing) {
      setDate(editing.date)
      setType(editing.type)
      setPrice(editing.price ? String(editing.price) : '')
      setShares(editing.shares ? String(Math.abs(editing.shares)) : '')
      setCommission(editing.commission ? String(editing.commission) : '')
      setDividend(editing.dividend != null ? String(editing.dividend) : '')
      setNote(editing.note ?? '')
      setUseExpected(editing.expectedRange != null)
      setRatio(editing.expectedRange ?? '0.015-0.02')
      setBuyLow(editing.expectedBuyLow != null ? String(editing.expectedBuyLow) : '')
      setBuyHigh(editing.expectedBuyHigh != null ? String(editing.expectedBuyHigh) : '')
      setSellLow(editing.expectedSellLow != null ? String(editing.expectedSellLow) : '')
      setSellHigh(editing.expectedSellHigh != null ? String(editing.expectedSellHigh) : '')
    } else {
      setDate(todayString())
      setType('买入')
      setPrice('')
      setShares('')
      setCommission('')
      setDividend('')
      setNote('')
      setUseExpected(false)
      setRatio('0.015-0.02')
      setBuyLow('')
      setBuyHigh('')
      setSellLow('')
      setSellHigh('')
    }
  }, [visible, editing])

  const isDividend = type === '股息'

  // 价格、股数、买卖方向或费率一变就重算；用户手填过（manual）或刚清空（blank）时不覆盖
  useEffect(() => {
    if (!visible || isDividend || !autoAllowed || feeMode !== 'auto') return
    setCommission(feeText(autoFee))
  }, [visible, isDividend, autoAllowed, feeMode, autoFee])

  /** 手填任意值（含 0）即进入 manual，不再被覆盖；清空则进入 blank，等失焦再重算 */
  function changeCommission(text: string) {
    setCommission(text)
    setFeeMode(text.trim() === '' ? 'blank' : 'manual')
  }

  function blurCommission() {
    // 只有「清空后失焦」才按规则补；不参与自动计算的来源保持空白
    if (feeMode !== 'blank' || !autoAllowed) return
    setFeeMode('auto')
    setCommission(feeText(autoFee))
  }

  function recalcFee() {
    setFeeMode('auto')
    setCommission(feeText(autoFee))
  }

  /** 手续费那一行下面的说明：说清现在是谁在决定这个数字 */
  function feeHint(): string {
    if (!feeConfig) return '该账户未配置交易费率，手续费请手动填写'
    if (!autoAllowed) {
      return editing ? '历史交易不自动计算，保留原有手续费' : '该来源的交易不自动计算手续费'
    }
    if (feeMode === 'manual') return '手续费已手动填写，改价格或股数不会覆盖'
    if (feeMode === 'blank') return '手续费已清空，离开输入框后按规则重算'
    if (!autoFee) return '填好价格与股数后自动计算'
    const parts = [`佣金 ${formatNumber(autoFee.commission, 2)}`]
    if (autoFee.transferFee > 0) parts.push(`过户费 ${formatNumber(autoFee.transferFee, 2)}`)
    if (autoFee.stampDuty > 0) parts.push(`印花税 ${formatNumber(autoFee.stampDuty, 2)}`)
    return parts.join(' + ')
  }

  function calculateFromRatio(nextPrice = price, nextRatio = ratio) {
    const base = parseNumber(nextPrice)
    const parts = nextRatio.trim().split('-')
    if (!base || base <= 0 || parts.length !== 2) return
    const low = parseNumber(parts[0])
    const high = parseNumber(parts[1])
    if (low == null || high == null) return
    setBuyLow(fixed(base * (1 - low)))
    setBuyHigh(fixed(base * (1 - high)))
    setSellLow(fixed(base * (1 + low)))
    setSellHigh(fixed(base * (1 + high)))
  }

  function calculateFromPrice(nextBuyLow: string, nextSellHigh: string) {
    const base = parseNumber(price)
    const low = parseNumber(nextBuyLow)
    const high = parseNumber(nextSellHigh)
    if (!base || base <= 0 || low == null || high == null) return
    setRatio(`${fixed(1 - low / base)}-${fixed(high / base - 1)}`)
  }

  function toggleExpected(next: boolean) {
    setUseExpected(next)
    if (next) calculateFromRatio()
  }

  function submit() {
    const nextErrors: Record<string, string> = {}
    if (!isValidDateString(date)) nextErrors.date = '日期格式应为 YYYY-MM-DD'

    let parsedPrice = 0
    let parsedShares = 0
    let parsedCommission = 0
    let parsedDividend = 0

    if (isDividend) {
      parsedDividend = parseNumber(dividend) ?? NaN
      // 股息允许负数（红利税/调整），导入的历史记录编辑时必须能原样保存
      if (!Number.isFinite(parsedDividend) || parsedDividend === 0) {
        nextErrors.dividend = '请输入非 0 的股息金额（红利税可填负数）'
      }
    } else {
      parsedPrice = parseNumber(price) ?? NaN
      parsedShares = parseNumber(shares) ?? NaN
      parsedCommission = parseNumber(commission) ?? 0
      if (!Number.isFinite(parsedPrice) || parsedPrice <= 0) nextErrors.price = '请输入价格'
      if (!Number.isInteger(parsedShares) || parsedShares <= 0) {
        nextErrors.shares = '请输入正整数股数'
      }
      if (!Number.isFinite(parsedCommission) || parsedCommission < 0) {
        nextErrors.commission = '手续费不能为负数'
      }
    }

    setErrors(nextErrors)
    if (Object.keys(nextErrors).length > 0) return

    const payload = {
      stockId,
      date,
      type,
      price: isDividend ? 0 : parsedPrice,
      shares: isDividend ? 0 : type === '买入' ? parsedShares : -parsedShares,
      commission: isDividend ? 0 : parsedCommission,
      dividend: isDividend ? parsedDividend : undefined,
      expectedRange: !isDividend && useExpected ? ratio.trim() : undefined,
      expectedBuyLow: !isDividend && useExpected ? parseNumber(buyLow) : undefined,
      expectedBuyHigh: !isDividend && useExpected ? parseNumber(buyHigh) : undefined,
      expectedSellLow: !isDividend && useExpected ? parseNumber(sellLow) : undefined,
      expectedSellHigh: !isDividend && useExpected ? parseNumber(sellHigh) : undefined,
      note: note.trim() || undefined,
    }

    if (editing) {
      actions.editTransaction({ ...editing, ...payload })
    } else {
      actions.createTransaction(payload)
    }
    onClose()
  }

  const previewCost = useMemo(() => {
    const parsedPrice = parseNumber(price) ?? 0
    const parsedShares = parseNumber(shares) ?? 0
    if (isDividend) return parseNumber(dividend) ?? 0
    return -parsedPrice * parsedShares - (parseNumber(commission) ?? 0)
  }, [price, shares, commission, dividend, isDividend])

  return (
    <Sheet
      visible={visible}
      title={editing ? '编辑交易' : '添加交易'}
      onClose={onClose}
      footer={
        <>
          <Button label="取消" variant="secondary" onPress={onClose} />
          <Button label="保存" onPress={submit} />
        </>
      }
    >
      <Field
        label="日期"
        value={date}
        onChangeText={setDate}
        placeholder="YYYY-MM-DD"
        error={errors.date}
      />
      <View style={{ flexDirection: 'row', gap: spacing.sm, marginBottom: spacing.md }}>
        <Button label="今天" variant="ghost" small onPress={() => setDate(todayString())} />
      </View>

      <Text style={styles.fieldLabel}>类型</Text>
      <Segmented options={TYPE_OPTIONS} value={type} onChange={setType} />

      <View style={{ height: spacing.lg }} />

      {isDividend ? (
        <Field
          label="股息金额"
          value={dividend}
          onChangeText={setDividend}
          keyboardType="decimal-pad"
          placeholder="0.00"
          error={errors.dividend}
        />
      ) : (
        <>
          <View style={styles.row}>
            <View style={styles.half}>
              <Field
                label="价格"
                value={price}
                onChangeText={(text) => {
                  setPrice(text)
                  if (useExpected) calculateFromRatio(text, ratio)
                }}
                keyboardType="decimal-pad"
                placeholder="0.000"
                error={errors.price}
              />
            </View>
            <View style={styles.half}>
              <Field
                label="股数"
                value={shares}
                onChangeText={setShares}
                keyboardType="numeric"
                placeholder="0"
                error={errors.shares}
              />
            </View>
          </View>
          <Field
            label="手续费"
            value={commission}
            onChangeText={changeCommission}
            onBlur={blurCommission}
            keyboardType="decimal-pad"
            placeholder="0.00"
            error={errors.commission}
          />
          <View style={styles.feeHintRow}>
            <Text style={styles.feeHint}>{feeHint()}</Text>
            {autoAllowed && feeConfig ? (
              <Button label="按规则重算" variant="ghost" small onPress={recalcFee} />
            ) : null}
          </View>

          <SwitchRow
            label="预期价格"
            description="按比例自动计算买入/卖出区间"
            value={useExpected}
            onToggle={toggleExpected}
          />
          {useExpected ? (
            <View style={{ gap: spacing.sm, marginTop: spacing.sm }}>
              <Field
                label="预期比例范围"
                value={ratio}
                onChangeText={(text) => {
                  setRatio(text)
                  calculateFromRatio(price, text)
                }}
                placeholder="0.015-0.02"
              />
              <View style={styles.row}>
                <View style={styles.half}>
                  <Field
                    label="预期买入低"
                    value={buyLow}
                    onChangeText={(text) => {
                      setBuyLow(text)
                      calculateFromPrice(text, sellHigh)
                    }}
                    keyboardType="decimal-pad"
                  />
                </View>
                <View style={styles.half}>
                  <Field label="预期买入高" value={buyHigh} onChangeText={setBuyHigh} keyboardType="decimal-pad" />
                </View>
              </View>
              <View style={styles.row}>
                <View style={styles.half}>
                  <Field label="预期卖出低" value={sellLow} onChangeText={setSellLow} keyboardType="decimal-pad" />
                </View>
                <View style={styles.half}>
                  <Field
                    label="预期卖出高"
                    value={sellHigh}
                    onChangeText={(text) => {
                      setSellHigh(text)
                      calculateFromPrice(buyLow, text)
                    }}
                    keyboardType="decimal-pad"
                  />
                </View>
              </View>
            </View>
          ) : null}
        </>
      )}

      <Field label="备注" value={note} onChangeText={setNote} placeholder="可选" />

      <View style={styles.preview}>
        <Text style={styles.previewLabel}>本笔费用</Text>
        <Text
          style={[
            styles.previewValue,
            typography.number,
            { color: previewCost >= 0 ? colors.profit : colors.loss },
          ]}
        >
          {previewCost >= 0 ? '+' : ''}
          {formatNumber(previewCost, 2)}
        </Text>
      </View>
    </Sheet>
  )
}

/** 账户单选：账户数量不定，用可换行的 chip 而不是分段控件 */
function AccountChips({
  accounts,
  value,
  onChange,
}: {
  accounts: { id: string; name: string }[]
  value: string
  onChange: (id: string) => void
}) {
  return (
    <View style={styles.chips}>
      {accounts.map((account) => {
        const active = account.id === value
        return (
          <Pressable
            key={account.id}
            onPress={() => onChange(account.id)}
            style={[styles.chip, active && styles.chipActive]}
          >
            <Text style={[styles.chipText, active && styles.chipTextActive]}>{account.name}</Text>
          </Pressable>
        )
      })}
    </View>
  )
}

/**
 * 记录一笔银证转账。金额恒为正数，方向由分段控件单独存；
 * 校验规则在 `data/transfer.ts` 里，页面只负责把错误文案显示出来。
 */
export function TransferForm({ visible, onClose }: { visible: boolean; onClose: () => void }) {
  const { state, actions } = useTrade()
  const accounts = useMemo(
    () => state.accounts.filter((account) => !account.deletedAt),
    [state.accounts],
  )
  const [accountId, setAccountId] = useState('')
  const [direction, setDirection] = useState<TransferDirection>('in')
  const [amount, setAmount] = useState('')
  const [date, setDate] = useState(todayString())
  const [note, setNote] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})

  useEffect(() => {
    if (!visible) return
    setAccountId(accounts[0]?.id ?? '')
    setDirection('in')
    setAmount('')
    setDate(todayString())
    setNote('')
    setErrors({})
    // 只在打开时重置：accounts 变化（如保存后刷新）不该打断正在填的表单
  }, [visible])

  function submit() {
    const nextErrors: Record<string, string> = {}
    if (!accountId) nextErrors.account = '请选择账户'
    const parsedAmount = parseTransferAmount(amount)
    if (parsedAmount === null) {
      nextErrors.amount = '金额需大于 0、最多两位小数，且不超过 1 亿'
    }
    if (!isTransferDateAllowed(date, todayString())) {
      nextErrors.date = '日期需为 YYYY-MM-DD，且不能晚于今天'
    }
    setErrors(nextErrors)
    if (Object.keys(nextErrors).length > 0 || parsedAmount === null) return

    actions.createTransfer({
      accountId,
      direction,
      amount: parsedAmount,
      date,
      note: note.trim() || undefined,
    })
    onClose()
  }

  return (
    <Sheet
      visible={visible}
      title="记录转账"
      onClose={onClose}
      footer={
        <>
          <Button label="取消" variant="secondary" onPress={onClose} />
          <Button label="保存" onPress={submit} disabled={accounts.length === 0} />
        </>
      }
    >
      {accounts.length === 0 ? (
        <Text style={styles.hint}>还没有账户，请先在首页创建一个证券账户。</Text>
      ) : (
        <>
          <Text style={styles.fieldLabel}>账户</Text>
          <AccountChips
            accounts={accounts}
            value={accountId}
            onChange={(id) => {
              setAccountId(id)
              setErrors((prev) => ({ ...prev, account: '' }))
            }}
          />
          {errors.account ? <Text style={styles.error}>{errors.account}</Text> : null}
          <View style={{ height: spacing.lg }} />

          <Text style={styles.fieldLabel}>方向</Text>
          <Segmented options={DIRECTION_OPTIONS} value={direction} onChange={setDirection} />
          <View style={{ height: spacing.lg }} />

          <Field
            label="金额"
            value={amount}
            onChangeText={(text) => {
              setAmount(text)
              setErrors((prev) => ({ ...prev, amount: '' }))
            }}
            keyboardType="decimal-pad"
            placeholder="0.00"
            error={errors.amount}
          />
          <Field
            label="日期"
            value={date}
            onChangeText={(text) => {
              setDate(text)
              setErrors((prev) => ({ ...prev, date: '' }))
            }}
            placeholder="YYYY-MM-DD"
            error={errors.date}
          />
          <View style={{ flexDirection: 'row', gap: spacing.sm, marginBottom: spacing.md }}>
            <Button label="今天" variant="ghost" small onPress={() => setDate(todayString())} />
          </View>
          <Field label="备注" value={note} onChangeText={setNote} placeholder="可选，例如：工资卡转入" />
        </>
      )}
    </Sheet>
  )
}

export function TTradeForm({
  visible,
  stockId,
  sell,
  onClose,
}: {
  visible: boolean
  stockId: string
  sell: TransactionTrade | null
  onClose: () => void
}) {
  const { state, actions } = useTrade()
  const [selectedBuyId, setSelectedBuyId] = useState<string | null>(null)
  const [shares, setShares] = useState('')
  const [error, setError] = useState('')

  const buys = useMemo(
    () => (sell ? availableBuys(state, stockId, sell.id) : []),
    [state, stockId, sell],
  )

  useEffect(() => {
    if (!visible || !sell) return
    setSelectedBuyId(buys[0]?.id ?? null)
    setShares(String(Math.abs(sell.shares)))
    setError('')
  }, [visible, sell, buys])

  if (!sell) return null

  const currentSell = sell
  const selectedBuy = buys.find((buy) => buy.id === selectedBuyId) ?? null

  function submit() {
    const parsed = parseNumber(shares) ?? 0
    if (!selectedBuy) {
      setError('请选择关联的买入记录')
      return
    }
    if (!Number.isInteger(parsed) || parsed <= 0) {
      setError('请输入正整数股数')
      return
    }
    const remaining = selectedBuy.shares - linkedShares(selectedBuy.id)
    if (parsed > remaining) {
      setError(`T出股数不能超过可关联股数（${formatNumber(remaining, 0)} 股）`)
      return
    }
    if (parsed > Math.abs(currentSell.shares)) {
      setError('T出股数不能超过卖出股数')
      return
    }
    actions.createTTrade({
      buyTransactionId: selectedBuy.id,
      sellTransactionId: currentSell.id,
      shares: parsed,
    })
    onClose()
  }

  function linkedShares(buyId: string): number {
    return state.tTrades
      .filter(
        (tt) => tt.buyTransactionId === buyId && tt.sellTransactionId !== currentSell.id && !tt.deletedAt,
      )
      .reduce((sum, tt) => sum + tt.shares, 0)
  }

  return (
    <Sheet
      visible={visible}
      title="做T关联"
      onClose={onClose}
      footer={
        <>
          <Button label="取消" variant="secondary" onPress={onClose} />
          <Button label="确认关联" onPress={submit} disabled={!selectedBuy} />
        </>
      }
    >
      <View style={styles.sellInfo}>
        <Pill label="卖出" tone="sell" />
        <Text style={styles.sellText}>
          {shortDate(sell.date)} · {formatNumber(Math.abs(sell.shares), 0)} 股 @
          {formatPrice(sell.price)}
        </Text>
      </View>

      <Text style={styles.fieldLabel}>选择关联买入记录</Text>
      {buys.length === 0 ? (
        <Text style={styles.hint}>暂无可关联的买入记录</Text>
      ) : (
        <View style={{ gap: spacing.sm }}>
          {buys.map((buy) => {
            const remaining = buy.shares - linkedShares(buy.id)
            const active = buy.id === selectedBuyId
            return (
              <RowButton
                key={buy.id}
                onPress={() => {
                  setSelectedBuyId(buy.id)
                  setError('')
                }}
                style={{
                  borderWidth: 1,
                  borderColor: active ? colors.accent : colors.line,
                  backgroundColor: active ? colors.accentSoft : colors.surface,
                  padding: spacing.md,
                  borderRadius: radius.md,
                }}
              >
                <View style={styles.buyRow}>
                  <View style={styles.flex}>
                    <Text style={styles.buyTitle}>
                      {shortDate(buy.date)} 买入 {formatNumber(buy.shares, 0)} 股 @
                      {formatPrice(buy.price)}
                    </Text>
                    <Text style={styles.buySub}>可关联 {formatNumber(remaining, 0)} 股</Text>
                  </View>
                  <View style={[styles.radio, active && styles.radioActive]} />
                </View>
              </RowButton>
            )
          })}
        </View>
      )}

      <View style={{ height: spacing.md }} />
      <Field
        label="T出股数"
        value={shares}
        onChangeText={(text) => {
          setShares(text)
          setError('')
        }}
        keyboardType="numeric"
        error={error}
      />

      {tTradesBySell(state, sell.id).length > 0 ? (
        <Text style={styles.hint}>
          该卖出已有 {tTradesBySell(state, sell.id).length} 条做T关联，可继续追加。
        </Text>
      ) : null}
    </Sheet>
  )
}

const styles = {
  fieldLabel: {
    ...typography.label,
    color: colors.inkSecondary,
    marginBottom: 6,
  } as const,
  row: { flexDirection: 'row' as const, gap: spacing.md },
  half: { flex: 1 },
  flex: { flex: 1 },
  preview: {
    flexDirection: 'row' as const,
    justifyContent: 'space-between' as const,
    alignItems: 'center' as const,
    marginTop: spacing.sm,
    padding: spacing.md,
    borderRadius: radius.md,
    backgroundColor: colors.surfaceMuted,
  },
  previewLabel: { ...typography.label, color: colors.inkSecondary } as const,
  previewValue: { fontSize: 16, fontWeight: '700' as const },
  sellInfo: {
    flexDirection: 'row' as const,
    alignItems: 'center' as const,
    gap: spacing.sm,
    marginBottom: spacing.lg,
  },
  sellText: { ...typography.body, color: colors.ink } as const,
  hint: { ...typography.caption, color: colors.inkTertiary } as const,
  feeHintRow: {
    flexDirection: 'row' as const,
    alignItems: 'center' as const,
    justifyContent: 'space-between' as const,
    gap: spacing.sm,
    marginTop: -spacing.sm,
    marginBottom: spacing.md,
  },
  feeHint: { ...typography.caption, color: colors.inkTertiary, flex: 1 } as const,
  groupLabel: {
    ...typography.label,
    color: colors.inkSecondary,
    marginTop: spacing.lg,
    marginBottom: spacing.sm,
  } as const,
  error: { ...typography.caption, color: colors.profit, marginTop: 4 } as const,
  chips: { flexDirection: 'row' as const, flexWrap: 'wrap' as const, gap: spacing.sm },
  chip: {
    paddingHorizontal: spacing.md,
    paddingVertical: 8,
    borderRadius: radius.pill,
    borderWidth: 1,
    borderColor: colors.line,
    backgroundColor: colors.surface,
  },
  chipActive: { borderColor: colors.accent, backgroundColor: colors.accentSoft },
  chipText: { fontSize: 13, color: colors.inkSecondary },
  chipTextActive: { color: colors.accent, fontWeight: '600' as const },
  buyRow: { flexDirection: 'row' as const, alignItems: 'center' as const, gap: spacing.md },
  buyTitle: { ...typography.body, color: colors.ink } as const,
  buySub: { ...typography.caption, color: colors.inkTertiary, marginTop: 2 } as const,
  radio: {
    width: 18,
    height: 18,
    borderRadius: 9,
    borderWidth: 1,
    borderColor: colors.inkTertiary,
  },
  radioActive: { borderWidth: 5, borderColor: colors.accent },
}
