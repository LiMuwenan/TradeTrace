import { router } from 'expo-router'
import { useMemo, useState } from 'react'
import { StyleSheet, Text, View } from 'react-native'

import { TransferForm } from '@/components/forms'
import { Button, Card, EmptyState, Fab, Loading, Screen, TopBar } from '@/components/ui'
import { transfersDesc } from '@/data/stats'
import { useTrade } from '@/data/trade-context'
import { transferDirectionLabel } from '@/data/transfer'
import { colors, spacing, typography } from '@/theme/tokens'
import { formatNumber } from '@/utils/format'
import { goBack } from '@/utils/navigation'

/**
 * 银证转账：只做「记一笔 + 看列表」。
 * 筛选、汇总、编辑删除与首页小卡都在 03 号票里补，这里不提前实现。
 */
export default function TransfersScreen() {
  const { state, ready } = useTrade()
  const [adding, setAdding] = useState(false)

  const rows = useMemo(() => transfersDesc(state), [state])
  const accountNames = useMemo(
    () => new Map(state.accounts.map((account) => [account.id, account.name])),
    [state.accounts],
  )
  const hasAccounts = state.accounts.some((account) => !account.deletedAt)

  if (!ready) {
    return (
      <Screen>
        <Loading />
      </Screen>
    )
  }

  return (
    <Screen
      scroll
      fab={hasAccounts ? <Fab label="记录转账" onPress={() => setAdding(true)} /> : undefined}
    >
      <TopBar title="银证转账" subtitle="不计入收益" onBack={goBack} />

      {rows.length === 0 ? (
        <Card muted style={styles.emptyCard}>
          <EmptyState
            title="还没有转账记录"
            description="记录银行转入证券账户、或从证券账户转回银行的资金。这些钱不参与任何收益计算。"
            action={
              hasAccounts ? (
                <Button label="记录一笔" onPress={() => setAdding(true)} />
              ) : (
                <Button label="先去创建账户" onPress={() => router.push('/accounts')} />
              )
            }
          />
        </Card>
      ) : (
        <View style={styles.list}>
          {rows.map((transfer) => (
            <Card key={transfer.id} style={styles.row}>
              <View style={styles.flex}>
                <Text style={styles.account}>
                  {accountNames.get(transfer.accountId) ?? '已删除账户'}
                </Text>
                <Text style={styles.meta}>
                  {transfer.date} · {transferDirectionLabel(transfer.direction)}
                  {transfer.note ? ` · ${transfer.note}` : ''}
                </Text>
              </View>
              <View style={styles.amountBox}>
                <Text style={styles.amount}>
                  {transfer.direction === 'in' ? '+' : '-'}
                  {formatNumber(transfer.amount, 2)}
                </Text>
                <Text style={styles.amountLabel}>{transferDirectionLabel(transfer.direction)}</Text>
              </View>
            </Card>
          ))}
        </View>
      )}

      <Text style={styles.footerNote}>
        转账只是资金进出的记录，不进入累计收益、持仓成本与做T 分摊。
      </Text>

      <TransferForm visible={adding} onClose={() => setAdding(false)} />
    </Screen>
  )
}

const styles = StyleSheet.create({
  flex: { flex: 1 },
  emptyCard: { marginTop: spacing.lg },
  list: { gap: spacing.sm, marginTop: spacing.md },
  row: { flexDirection: 'row', alignItems: 'center', gap: spacing.md },
  account: { ...typography.body, fontWeight: '600', color: colors.ink },
  meta: { ...typography.caption, color: colors.inkTertiary, marginTop: 3 },
  amountBox: { alignItems: 'flex-end' },
  amount: { ...typography.number, fontSize: 16, fontWeight: '600', color: colors.ink },
  amountLabel: { ...typography.caption, color: colors.inkTertiary, marginTop: 2 },
  footerNote: {
    ...typography.caption,
    color: colors.inkTertiary,
    textAlign: 'center',
    marginTop: spacing.xxl,
  },
})
