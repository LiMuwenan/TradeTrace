import { router, useLocalSearchParams } from 'expo-router'
import { useMemo, useState } from 'react'
import { StyleSheet, Text, View } from 'react-native'

import {
  ActionSheet,
  Button,
  Card,
  ConfirmDialog,
  Divider,
  EmptyState,
  Fab,
  Field,
  IconButton,
  Loading,
  Money,
  RowButton,
  Screen,
  Sheet,
  SwitchRow,
  TopBar,
} from '@/components/ui'
import type { ActionItem } from '@/components/ui'
import {
  DEFAULT_FEE_FLAGS,
  REFERENCE_COMMISSION_BP,
  REFERENCE_MIN_COMMISSION,
  activeFeeConfig,
  describeFeeConfig,
  formatCommissionRateBp,
  formatMoneyInput,
  parseCommissionRateBp,
  parseMoneyInput,
} from '@/data/fee-config'
import { accountProfit, stockCycleSummary, stockProfit, stockTransactions } from '@/data/stats'
import { useTrade } from '@/data/trade-context'
import type { AccountFeeConfig, Stock } from '@/data/types'
import { colors, spacing, typography } from '@/theme/tokens'
import { formatNumber, formatPrice } from '@/utils/format'
import { goBack } from '@/utils/navigation'

interface FeeForm {
  buyRate: string
  buyMin: string
  buyTransfer: boolean
  sellRate: string
  sellMin: string
  sellTransfer: boolean
  sellStamp: boolean
  includesRegFee: boolean
}

/** 未配置时不预填任何默认值：佣金率留空、最低佣金留空，只有开关给初值 */
function feeFormOf(config: AccountFeeConfig | undefined): FeeForm {
  if (!config) {
    return {
      buyRate: '',
      buyMin: '',
      buyTransfer: DEFAULT_FEE_FLAGS.transferFee,
      sellRate: '',
      sellMin: '',
      sellTransfer: DEFAULT_FEE_FLAGS.transferFee,
      sellStamp: DEFAULT_FEE_FLAGS.stampDuty,
      includesRegFee: DEFAULT_FEE_FLAGS.commissionIncludesRegFee,
    }
  }
  return {
    buyRate: formatCommissionRateBp(config.buy.commissionRateBp),
    buyMin: formatMoneyInput(config.buy.minCommission),
    buyTransfer: config.buy.transferFee,
    sellRate: formatCommissionRateBp(config.sell.commissionRateBp),
    sellMin: formatMoneyInput(config.sell.minCommission),
    sellTransfer: config.sell.transferFee,
    sellStamp: config.sell.stampDuty,
    includesRegFee: config.commissionIncludesRegFee,
  }
}

export default function AccountDetailScreen() {
  const { id } = useLocalSearchParams<{ id: string }>()
  const accountId = id
  const { state, ready, actions } = useTrade()

  const [formStock, setFormStock] = useState<Stock | null>(null)
  const [formVisible, setFormVisible] = useState(false)
  const [stockName, setStockName] = useState('')
  const [stockCode, setStockCode] = useState('')
  const [formError, setFormError] = useState('')
  const [menuStock, setMenuStock] = useState<Stock | null>(null)
  const [pendingDelete, setPendingDelete] = useState<Stock | null>(null)
  const [feeVisible, setFeeVisible] = useState(false)
  const [feeForm, setFeeForm] = useState<FeeForm>(() => feeFormOf(undefined))
  const [feeError, setFeeError] = useState('')

  const account = state.accounts.find((item) => item.id === accountId && !item.deletedAt)

  const stocks = useMemo(() => {
    return state.stocks
      .filter((stock) => stock.accountId === accountId && !stock.deletedAt)
      .map((stock) => {
        const transactions = stockTransactions(state, stock.id)
        return {
          stock,
          summary: stockCycleSummary(transactions),
          profit: stockProfit(state, stock.id),
        }
      })
      .sort((a, b) => {
        if (b.summary.totalShares !== a.summary.totalShares) {
          return b.summary.totalShares - a.summary.totalShares
        }
        return b.stock.createdAt.localeCompare(a.stock.createdAt)
      })
  }, [state, accountId])

  const profit = useMemo(() => accountProfit(state, accountId), [state, accountId])
  const feeConfig = useMemo(() => activeFeeConfig(state, accountId), [state, accountId])
  const holdingCount = stocks.filter((row) => row.summary.totalShares > 0).length

  function openCreate() {
    setFormStock(null)
    setStockName('')
    setStockCode('')
    setFormError('')
    setFormVisible(true)
  }

  function openEdit(stock: Stock) {
    setFormStock(stock)
    setStockName(stock.name)
    setStockCode(stock.code)
    setFormError('')
    setFormVisible(true)
  }

  function openFee() {
    setFeeForm(feeFormOf(feeConfig))
    setFeeError('')
    setFeeVisible(true)
  }

  function submitFee() {
    const buyRate = parseCommissionRateBp(feeForm.buyRate)
    if (buyRate === null) {
      setFeeError('买入佣金率请填 0～30 的数字，单位是万分之（万 2.5 填 2.5）')
      return
    }
    const sellRate = parseCommissionRateBp(feeForm.sellRate)
    if (sellRate === null) {
      setFeeError('卖出佣金率请填 0～30 的数字，单位是万分之（万 2.5 填 2.5）')
      return
    }
    // 留空表示不设最低佣金，不是「还没填」——真正没配过费率是整份配置都不存在
    const buyMin = feeForm.buyMin.trim() ? parseMoneyInput(feeForm.buyMin) : 0
    if (buyMin === null) {
      setFeeError('买入最低佣金请填不小于 0 的金额，最多两位小数')
      return
    }
    const sellMin = feeForm.sellMin.trim() ? parseMoneyInput(feeForm.sellMin) : 0
    if (sellMin === null) {
      setFeeError('卖出最低佣金请填不小于 0 的金额，最多两位小数')
      return
    }
    actions.saveFeeConfig({
      accountId,
      commissionIncludesRegFee: feeForm.includesRegFee,
      buy: { commissionRateBp: buyRate, minCommission: buyMin, transferFee: feeForm.buyTransfer },
      sell: {
        commissionRateBp: sellRate,
        minCommission: sellMin,
        transferFee: feeForm.sellTransfer,
        stampDuty: feeForm.sellStamp,
      },
    })
    setFeeVisible(false)
  }

  function submitStock() {
    const name = stockName.trim()
    const code = stockCode.trim()
    if (!name) {
      setFormError('请输入股票名称')
      return
    }
    if (formStock) {
      actions.editStock({ ...formStock, name, code })
    } else {
      actions.createStock({ accountId, name, code })
    }
    setFormVisible(false)
  }

  if (!ready) return <Screen><Loading /></Screen>
  if (!account) {
    return (
      <Screen scroll>
        <TopBar title="账户" onBack={goBack} />
        <EmptyState title="账户不存在" description="该账户可能已被删除。" />
      </Screen>
    )
  }

  const menuItems: ActionItem[] = menuStock
    ? [
        { label: '编辑股票', onPress: () => openEdit(menuStock) },
        {
          label: '删除股票',
          danger: true,
          onPress: () => setPendingDelete(menuStock),
        },
      ]
    : []

  return (
    <Screen scroll fab={<Fab label="添加股票" onPress={openCreate} />}>
      <TopBar title={account.name} subtitle="账户详情" onBack={goBack} />

      <Card style={styles.summaryCard}>
        <View style={styles.summaryItem}>
          <Text style={styles.summaryLabel}>累计收益</Text>
          <Money value={profit} style={styles.summaryValue} />
        </View>
        <View style={styles.summaryDivider} />
        <View style={styles.summaryItem}>
          <Text style={styles.summaryLabel}>股票</Text>
          <Text style={[styles.summaryValue, typography.number]}>{stocks.length}</Text>
        </View>
        <View style={styles.summaryDivider} />
        <View style={styles.summaryItem}>
          <Text style={styles.summaryLabel}>持仓</Text>
          <Text style={[styles.summaryValue, typography.number]}>{holdingCount}</Text>
        </View>
      </Card>

      <RowButton onPress={openFee}>
        <Card style={styles.feeCard}>
          <View style={styles.flex}>
            <Text style={styles.feeLabel}>交易费率</Text>
            <Text style={styles.feeValue}>
              {feeConfig ? describeFeeConfig(feeConfig) : '未配置 · 点此设置买入与卖出费率'}
            </Text>
          </View>
          <Text style={styles.feeChevron}>›</Text>
        </Card>
      </RowButton>

      <Text style={styles.sectionLabel}>股票</Text>

      {stocks.length === 0 ? (
        <Card muted>
          <EmptyState
            title="暂无股票"
            description="添加股票后即可录入买入、卖出与股息记录。"
            action={<Button label="添加股票" onPress={openCreate} />}
          />
        </Card>
      ) : (
        <View style={styles.list}>
          {stocks.map(({ stock, summary, profit: stockProfitValue }) => (
            <RowButton
              key={stock.id}
              onPress={() =>
                router.push({ pathname: '/stock/[id]', params: { id: stock.id } })
              }
            >
              <Card style={styles.stockCard}>
                <View style={styles.flex}>
                  <View style={styles.stockTitleRow}>
                    <Text style={styles.stockName}>{stock.name}</Text>
                    <Text style={styles.stockCode}>{stock.code}</Text>
                  </View>
                  <Text style={styles.stockMeta}>
                    持仓 {formatNumber(summary.totalShares, 0)} 股 · 成本{' '}
                    {formatPrice(summary.avgCost)}
                  </Text>
                  <Text
                    style={[
                      styles.stockCycle,
                      { color: summary.cycleCost >= 0 ? colors.profit : colors.loss },
                    ]}
                  >
                    持仓收益 {summary.cycleCost >= 0 ? '+' : '-'}
                    {formatNumber(Math.abs(summary.cycleCost), 2)}
                  </Text>
                </View>
                <View style={styles.stockRight}>
                  <Money value={stockProfitValue} />
                  <Text style={styles.stockProfitLabel}>累计</Text>
                </View>
                <IconButton
                  glyph="···"
                  label="股票操作"
                  onPress={() => setMenuStock(stock)}
                />
              </Card>
            </RowButton>
          ))}
        </View>
      )}

      <Sheet
        visible={formVisible}
        title={formStock ? '编辑股票' : '添加股票'}
        onClose={() => setFormVisible(false)}
        footer={
          <>
            <Button label="取消" variant="secondary" onPress={() => setFormVisible(false)} />
            <Button label="保存" onPress={submitStock} />
          </>
        }
      >
        <Field
          label="股票名称"
          value={stockName}
          onChangeText={(text) => {
            setStockName(text)
            setFormError('')
          }}
          placeholder="例如：贵州茅台"
          autoFocus
          error={formError}
        />
        <Field label="股票代码" value={stockCode} onChangeText={setStockCode} placeholder="例如：600519" />
      </Sheet>

      <Sheet
        visible={feeVisible}
        title="交易费率"
        onClose={() => setFeeVisible(false)}
        footer={
          <>
            <Button label="取消" variant="secondary" onPress={() => setFeeVisible(false)} />
            <Button label="保存" onPress={submitFee} />
          </>
        }
      >
        <Text style={styles.feeGroup}>买入</Text>
        <Field
          label="佣金率（万分之）"
          value={feeForm.buyRate}
          onChangeText={(text) => {
            setFeeForm((form) => ({ ...form, buyRate: text }))
            setFeeError('')
          }}
          keyboardType="decimal-pad"
          placeholder={`例如 ${REFERENCE_COMMISSION_BP}，即万 ${REFERENCE_COMMISSION_BP}`}
        />
        <Field
          label="最低佣金（元）"
          value={feeForm.buyMin}
          onChangeText={(text) => {
            setFeeForm((form) => ({ ...form, buyMin: text }))
            setFeeError('')
          }}
          keyboardType="decimal-pad"
          placeholder={`例如 ${REFERENCE_MIN_COMMISSION}；留空表示不设最低`}
        />
        <SwitchRow
          label="收过户费"
          description="费率固定 0.001%，沪深 A 股双边收取"
          value={feeForm.buyTransfer}
          onToggle={(value) => setFeeForm((form) => ({ ...form, buyTransfer: value }))}
        />

        <Text style={styles.feeGroup}>卖出</Text>
        <Field
          label="佣金率（万分之）"
          value={feeForm.sellRate}
          onChangeText={(text) => {
            setFeeForm((form) => ({ ...form, sellRate: text }))
            setFeeError('')
          }}
          keyboardType="decimal-pad"
          placeholder={`例如 ${REFERENCE_COMMISSION_BP}，即万 ${REFERENCE_COMMISSION_BP}`}
        />
        <Field
          label="最低佣金（元）"
          value={feeForm.sellMin}
          onChangeText={(text) => {
            setFeeForm((form) => ({ ...form, sellMin: text }))
            setFeeError('')
          }}
          keyboardType="decimal-pad"
          placeholder={`例如 ${REFERENCE_MIN_COMMISSION}；留空表示不设最低`}
        />
        <SwitchRow
          label="收过户费"
          description="费率固定 0.001%，沪深 A 股双边收取"
          value={feeForm.sellTransfer}
          onToggle={(value) => setFeeForm((form) => ({ ...form, sellTransfer: value }))}
        />
        <SwitchRow
          label="收印花税"
          description="费率固定 0.05%，只在卖出单边征收"
          value={feeForm.sellStamp}
          onToggle={(value) => setFeeForm((form) => ({ ...form, sellStamp: value }))}
        />

        <Divider />
        <SwitchRow
          label="佣金已含规费"
          description="全佣账户保持开启；净佣账户关闭，计算时另加规费 0.00541%"
          value={feeForm.includesRegFee}
          onToggle={(value) => setFeeForm((form) => ({ ...form, includesRegFee: value }))}
        />
        {feeError ? <Text style={styles.feeError}>{feeError}</Text> : null}
      </Sheet>

      <ActionSheet
        visible={menuStock !== null}
        title={menuStock?.name}
        items={menuItems}
        onClose={() => setMenuStock(null)}
      />

      <ConfirmDialog
        visible={pendingDelete !== null}
        title="删除股票"
        message={`确定删除「${pendingDelete?.name ?? ''}」？该股票下所有交易记录与做T关联将被一并删除。`}
        onCancel={() => setPendingDelete(null)}
        onConfirm={() => {
          if (pendingDelete) actions.removeStock(pendingDelete.id)
          setPendingDelete(null)
        }}
      />
    </Screen>
  )
}

const styles = StyleSheet.create({
  flex: { flex: 1 },
  summaryCard: { flexDirection: 'row', alignItems: 'center', marginTop: spacing.sm },
  summaryItem: { flex: 1, alignItems: 'center' },
  summaryLabel: { ...typography.caption, color: colors.inkTertiary },
  summaryValue: { fontSize: 18, fontWeight: '700', marginTop: 4 },
  summaryDivider: { width: 1, height: 32, backgroundColor: colors.line },
  sectionLabel: {
    ...typography.section,
    color: colors.inkSecondary,
    marginTop: spacing.xl,
    marginBottom: spacing.md,
  },
  feeCard: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
    marginTop: spacing.md,
  },
  feeLabel: { ...typography.body, fontWeight: '600', color: colors.ink },
  feeValue: { ...typography.caption, color: colors.inkSecondary, marginTop: 4 },
  feeChevron: { fontSize: 22, color: colors.inkTertiary },
  feeGroup: {
    ...typography.label,
    color: colors.inkSecondary,
    marginTop: spacing.lg,
    marginBottom: spacing.sm,
  },
  feeError: { ...typography.caption, color: colors.profit, marginTop: spacing.sm },
  list: { gap: spacing.sm },
  stockCard: { flexDirection: 'row', alignItems: 'center', gap: spacing.md },
  stockTitleRow: { flexDirection: 'row', alignItems: 'baseline', gap: spacing.sm },
  stockName: { ...typography.body, fontWeight: '600', color: colors.ink },
  stockCode: { ...typography.caption, color: colors.inkTertiary, ...typography.number },
  stockMeta: { ...typography.caption, color: colors.inkSecondary, marginTop: 4 },
  stockCycle: { ...typography.caption, marginTop: 3, fontWeight: '500' },
  stockRight: { alignItems: 'flex-end', marginLeft: spacing.sm },
  stockProfitLabel: { ...typography.caption, color: colors.inkTertiary, marginTop: 2 },
})
