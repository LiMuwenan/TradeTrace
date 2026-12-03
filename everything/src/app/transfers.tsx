import { router } from 'expo-router'
import { useMemo, useState } from 'react'
import { StyleSheet, Text, View } from 'react-native'

import { TransferForm } from '@/components/forms'
import {
  ActionSheet,
  Button,
  Card,
  ChipSelect,
  ConfirmDialog,
  EmptyState,
  Fab,
  IconButton,
  Loading,
  Money,
  Pill,
  RowButton,
  Screen,
  TopBar,
} from '@/components/ui'
import type { ActionItem } from '@/components/ui'
import { sortTransfersDesc } from '@/data/stats'
import { useTrade } from '@/data/trade-context'
import {
  filterTransfers,
  signedTransferAmount,
  transferDirectionLabel,
  transferFilterOptions,
  transferTotals,
} from '@/data/transfer'
import type { Transfer } from '@/data/types'
import { colors, spacing, typography } from '@/theme/tokens'
import { formatNumber, formatSigned } from '@/utils/format'
import { goBack } from '@/utils/navigation'

/**
 * 银证转账：按账户筛选，看转入 / 转出 / 净额三个数，并维护每一笔记录。
 *
 * 三个汇总数由 `data/transfer.ts` 的纯函数产出，页面只负责渲染与切换筛选；
 * 编辑复用 `TransferForm`，删除写墓碑并二次确认。
 */
export default function TransfersScreen() {
  const { state, ready, actions } = useTrade()
  const [filterId, setFilterId] = useState<string | null>(null)
  const [formVisible, setFormVisible] = useState(false)
  const [editing, setEditing] = useState<Transfer | null>(null)
  const [menu, setMenu] = useState<Transfer | null>(null)
  const [pendingDelete, setPendingDelete] = useState<Transfer | null>(null)

  const options = useMemo(() => transferFilterOptions(state.accounts), [state.accounts])
  // 选中的账户被删掉后回落到「全部」，避免停在一个查不到任何记录的筛选上
  const filter = options.some((option) => option.accountId === filterId) ? filterId : null
  const filterLabel = options.find((option) => option.accountId === filter)?.label ?? '全部'

  const totalCount = useMemo(
    () => filterTransfers(state.transfers ?? [], null).length,
    [state.transfers],
  )
  const rows = useMemo(
    () => sortTransfersDesc(filterTransfers(state.transfers ?? [], filter)),
    [state.transfers, filter],
  )
  const totals = useMemo(() => transferTotals(rows), [rows])

  const accountNames = useMemo(
    () => new Map(state.accounts.map((account) => [account.id, account.name])),
    [state.accounts],
  )
  const hasAccounts = state.accounts.some((account) => !account.deletedAt)

  function openCreate() {
    setEditing(null)
    setFormVisible(true)
  }

  function openEdit(transfer: Transfer) {
    setEditing(transfer)
    setFormVisible(true)
  }

  if (!ready) {
    return (
      <Screen>
        <Loading />
      </Screen>
    )
  }

  const menuItems: ActionItem[] = menu
    ? [
        { label: '编辑转账', onPress: () => openEdit(menu) },
        { label: '删除转账', danger: true, onPress: () => setPendingDelete(menu) },
      ]
    : []

  return (
    <Screen scroll fab={hasAccounts ? <Fab label="记录转账" onPress={openCreate} /> : undefined}>
      <TopBar title="银证转账" subtitle="不计入收益" onBack={goBack} />

      {options.length > 1 ? (
        <ChipSelect
          scroll
          options={options.map((option) => ({ value: option.accountId, label: option.label }))}
          value={filter}
          onChange={setFilterId}
        />
      ) : null}

      {totalCount === 0 ? (
        <Card muted style={styles.emptyCard}>
          <EmptyState
            title="还没有转账记录"
            description="记录银行转入证券账户、或从证券账户转回银行的资金。这些钱不参与任何收益计算。"
            action={
              hasAccounts ? (
                <Button label="记录一笔" onPress={openCreate} />
              ) : (
                <Button label="先去创建账户" onPress={() => router.push('/accounts')} />
              )
            }
          />
        </Card>
      ) : (
        <>
          <Card style={styles.summary}>
            <View style={styles.summaryItem}>
              <Text style={styles.summaryLabel}>转入</Text>
              <Text style={styles.summaryValue}>{formatNumber(totals.inflow, 2)}</Text>
            </View>
            <View style={styles.summaryDivider} />
            <View style={styles.summaryItem}>
              <Text style={styles.summaryLabel}>转出</Text>
              <Text style={styles.summaryValue}>{formatNumber(totals.outflow, 2)}</Text>
            </View>
            <View style={styles.summaryDivider} />
            <View style={styles.summaryItem}>
              <Text style={styles.summaryLabel}>净额</Text>
              <Money value={totals.net} style={styles.summaryValue} />
            </View>
          </Card>

          {rows.length === 0 ? (
            <Card muted style={styles.emptyCard}>
              <EmptyState
                title={`「${filterLabel}」还没有转账记录`}
                description="换个账户看看，或者在当前账户上记一笔。"
                action={hasAccounts ? <Button label="记录一笔" onPress={openCreate} /> : undefined}
              />
            </Card>
          ) : (
            <View style={styles.list}>
              {rows.map((transfer) => {
                const accountLabel = accountNames.get(transfer.accountId) ?? '已删除账户'
                // 全部视图才显示账户名，单账户视图里同一列全一样，属于噪音
                const meta = [filter === null ? accountLabel : null, transfer.note]
                  .filter(Boolean)
                  .join(' · ')
                return (
                  <RowButton key={transfer.id} onPress={() => openEdit(transfer)}>
                    <Card style={styles.row}>
                      <View style={styles.flex}>
                        <View style={styles.rowTitle}>
                          <Text style={styles.date}>{transfer.date}</Text>
                          <Pill
                            label={transferDirectionLabel(transfer.direction)}
                            tone={transfer.direction === 'in' ? 'buy' : 'sell'}
                          />
                        </View>
                        {meta ? <Text style={styles.meta}>{meta}</Text> : null}
                      </View>
                      <Text style={styles.amount}>
                        {formatSigned(signedTransferAmount(transfer), 2)}
                      </Text>
                      <IconButton
                        glyph="···"
                        label="转账操作"
                        onPress={() => setMenu(transfer)}
                      />
                    </Card>
                  </RowButton>
                )
              })}
            </View>
          )}
        </>
      )}

      <Text style={styles.footerNote}>
        转账只是资金进出的记录，不进入累计收益、持仓成本与做T 分摊。
      </Text>

      <TransferForm
        visible={formVisible}
        editing={editing}
        onClose={() => setFormVisible(false)}
      />

      <ActionSheet
        visible={menu !== null}
        title="转账操作"
        items={menuItems}
        onClose={() => setMenu(null)}
      />

      <ConfirmDialog
        visible={pendingDelete !== null}
        title="删除转账"
        message={`确定删除 ${pendingDelete?.date ?? ''} 这笔${
          pendingDelete ? transferDirectionLabel(pendingDelete.direction) : ''
        } ${formatNumber(pendingDelete?.amount ?? 0, 2)}？删除后净额会立即变化。`}
        onCancel={() => setPendingDelete(null)}
        onConfirm={() => {
          if (pendingDelete) actions.removeTransfer(pendingDelete.id)
          setPendingDelete(null)
        }}
      />
    </Screen>
  )
}

const styles = StyleSheet.create({
  flex: { flex: 1 },
  emptyCard: { marginTop: spacing.lg },
  summary: { flexDirection: 'row', alignItems: 'center', marginTop: spacing.sm },
  summaryItem: { flex: 1, alignItems: 'center' },
  summaryLabel: { ...typography.caption, color: colors.inkTertiary },
  summaryValue: {
    ...typography.number,
    fontSize: typography.title.fontSize,
    fontWeight: '700',
    marginTop: spacing.xs,
  },
  summaryDivider: { width: 1, height: spacing.xxl, backgroundColor: colors.line },
  list: { gap: spacing.sm, marginTop: spacing.md },
  row: { flexDirection: 'row', alignItems: 'center', gap: spacing.md },
  rowTitle: { flexDirection: 'row', alignItems: 'center', gap: spacing.sm },
  date: { ...typography.body, color: colors.ink },
  meta: { ...typography.caption, color: colors.inkTertiary, marginTop: spacing.xs },
  amount: {
    ...typography.body,
    ...typography.number,
    fontWeight: '600',
    color: colors.ink,
  },
  footerNote: {
    ...typography.caption,
    color: colors.inkTertiary,
    textAlign: 'center',
    marginTop: spacing.xxl,
  },
})
