import { useState } from 'react'
import { Pressable, StyleSheet, Text, View } from 'react-native'

import { ImportRowEditor } from '@/components/import-row-editor'
import { typeTone } from '@/components/trade-options'
import { Card, Pill } from '@/components/ui'
import type { ImportPlan, PlanEdit, PlanGroup, PlanRow } from '@/data/import/plan'
import type { Stock } from '@/data/types'
import { colors, radius, spacing, typography } from '@/theme/tokens'
import { formatNumber, formatPrice, formatShares, shortDate } from '@/utils/format'

/**
 * 待确认列表：按截图分组渲染导入计划，页面只管勾选。
 *
 * 这里不判断任何业务规则——默认勾不勾、为什么不能勾、是不是重复、要不要新建股票，
 * 全部由 `buildImportPlan` 算好。页面把用户点的「勾/取消勾」原样交回计划层重建。
 */

function Checkbox({
  checked,
  disabled,
  onPress,
}: {
  checked: boolean
  disabled: boolean
  onPress: () => void
}) {
  return (
    <Pressable
      accessibilityRole="checkbox"
      accessibilityState={{ checked, disabled }}
      disabled={disabled}
      onPress={onPress}
      hitSlop={8}
      style={[styles.checkbox, checked && styles.checkboxOn, disabled && styles.checkboxDisabled]}
    >
      {checked ? <Text style={styles.checkGlyph}>✓</Text> : null}
    </Pressable>
  )
}

/** 一行里能读到的那笔交易：方向、股票、时间、价格股数、费用与金额 */
function RowBody({ row }: { row: PlanRow }) {
  const isDividend = row.type === '股息'
  return (
    <>
      <View style={styles.titleRow}>
        <Pill label={row.type} tone={typeTone(row.type)} />
        <Text style={styles.name} numberOfLines={1}>
          {row.stock.name}
          {row.stock.code ? <Text style={styles.code}> {row.stock.code}</Text> : null}
        </Text>
        {row.stock.status === 'needsCreate' ? (
          <Pill label="需新建股票" tone="neutral" />
        ) : (
          <Text style={styles.matched}>已匹配</Text>
        )}
        {row.duplicate === 'existing' ? <Pill label="疑似已导入" tone="neutral" /> : null}
      </View>

      <Text style={[styles.meta, typography.number]}>
        {shortDate(row.date)} {row.time}
        {isDividend
          ? ` · 股息金额 ${formatNumber(row.dividend ?? 0, 2)}`
          : ` · ${formatPrice(row.price)} × ${formatShares(Math.abs(row.shares))} · 费用 ${formatNumber(row.commission, 2)}`}
      </Text>

      {isDividend ? null : (
        <Text style={[styles.meta, typography.number]}>
          成交金额 {row.amount === undefined ? '未读到' : formatNumber(row.amount, 2)}
        </Text>
      )}

      {row.hints.map((hint) => (
        <Text key={hint} style={styles.hint}>
          · {hint}
        </Text>
      ))}
      {row.warnings.map((warning) => (
        <Text key={warning} style={styles.warning}>
          · {warning}
        </Text>
      ))}
      {row.blockers.map((blocker) => (
        <Text key={blocker} style={styles.blocker}>
          · {blocker}
        </Text>
      ))}
    </>
  )
}

function GroupHeader({ group, note }: { group: PlanGroup; note?: string }) {
  // 三种空法要分清：真的没解析出候选笔 / 整张都与前面的截图重复 / 正常有行
  const hasRows = group.rows.length > 0
  const meta = hasRows
    ? [
        `识别 ${group.recognizedCount} 笔`,
        `${group.reviewCount} 笔待核对`,
        `已勾 ${group.selectedCount} 笔`,
        group.mergedCount > 0 ? `已合并 ${group.mergedCount} 笔` : '',
      ]
        .filter(Boolean)
        .join(' · ')
    : group.recognizedCount === 0
      ? '未解析出候选笔'
      : `${group.recognizedCount} 笔全部与前面的截图重复，已合并`
  return (
    <View style={styles.groupHeader}>
      <Text style={styles.groupTitle}>第 {group.imageIndex + 1} 张</Text>
      <Text style={styles.groupMeta}>{meta}</Text>
      {group.notes.map((line) => (
        <Text key={line} style={styles.groupNote}>
          {line}
        </Text>
      ))}
      {note ? <Text style={styles.groupNote}>{note}</Text> : null}
    </View>
  )
}

export function ImportPlanList({
  plan,
  imageNotes,
  stocks,
  onToggle,
  onEdit,
}: {
  plan: ImportPlan
  /** 与组一一对应：每张图跳过的非交易行汇总 */
  imageNotes?: string[]
  /** 本账户内未删除的股票：逐笔编辑里手工指定用 */
  stocks: Stock[]
  onToggle: (rowId: string, selected: boolean) => void
  /** 回传一次字段编辑，返回重建后的行（编辑期用来同步输入框） */
  onEdit: (rowId: string, edit: PlanEdit) => PlanRow | null
}) {
  const [expandedId, setExpandedId] = useState<string | null>(null)

  return (
    <View style={styles.list}>
      {plan.groups.map((group) => (
        <Card key={group.imageIndex} style={styles.groupCard}>
          <GroupHeader group={group} note={imageNotes?.[group.imageIndex]} />
          {group.rows.map((row, index) => (
            <View
              key={row.id}
              style={[
                styles.row,
                index > 0 && styles.rowDivided,
                row.warnings.length > 0 && styles.rowWarned,
                row.blockers.length > 0 && styles.rowBlocked,
              ]}
            >
              <View style={styles.rowMain}>
                <Checkbox
                  checked={row.selected}
                  disabled={!row.selectable}
                  onPress={() => onToggle(row.id, !row.selected)}
                />
                <View style={styles.rowText}>
                  <RowBody row={row} />
                  <Pressable
                    onPress={() => setExpandedId(expandedId === row.id ? null : row.id)}
                    hitSlop={6}
                    style={styles.editToggle}
                  >
                    <Text style={styles.editToggleText}>
                      {expandedId === row.id ? '收起' : '逐笔改'}
                    </Text>
                  </Pressable>
                </View>
              </View>
              {expandedId === row.id ? (
                <ImportRowEditor
                  key={row.id}
                  row={row}
                  stocks={stocks}
                  onEdit={(edit) => onEdit(row.id, edit)}
                  onCollapse={() => setExpandedId(null)}
                />
              ) : null}
            </View>
          ))}
        </Card>
      ))}
    </View>
  )
}

const styles = StyleSheet.create({
  list: { gap: spacing.md },
  groupCard: { padding: 0, overflow: 'hidden' },
  groupHeader: {
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.md,
    backgroundColor: colors.surfaceMuted,
    gap: 2,
  },
  groupTitle: { ...typography.body, fontWeight: '600', color: colors.ink },
  groupMeta: { ...typography.caption, color: colors.inkSecondary },
  groupNote: { ...typography.caption, color: colors.warning },
  row: { paddingHorizontal: spacing.lg, paddingVertical: spacing.md },
  rowDivided: { borderTopWidth: 1, borderTopColor: colors.line },
  /** 有疑问的行整行染色 + 左侧竖条：扫一眼就知道哪些要人工看 */
  rowWarned: {
    backgroundColor: colors.warningSoft,
    borderLeftWidth: 3,
    borderLeftColor: colors.warning,
  },
  /** 阻断比警告更硬：整行换成偏红的底，勾选框本来就是禁用的 */
  rowBlocked: {
    backgroundColor: colors.dangerSoft,
    borderLeftWidth: 3,
    borderLeftColor: colors.danger,
  },
  rowMain: { flexDirection: 'row', gap: spacing.md },
  rowText: { flex: 1, gap: 3 },
  checkbox: {
    width: 22,
    height: 22,
    borderRadius: radius.sm,
    borderWidth: 1.5,
    borderColor: colors.line,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 2,
  },
  checkboxOn: { backgroundColor: colors.accent, borderColor: colors.accent },
  checkboxDisabled: { backgroundColor: colors.surfaceMuted, borderColor: colors.line },
  checkGlyph: { color: colors.surface, fontSize: 13, fontWeight: '700', lineHeight: 16 },
  titleRow: { flexDirection: 'row', alignItems: 'center', gap: spacing.sm, flexWrap: 'wrap' },
  name: { ...typography.body, fontWeight: '600', color: colors.ink, flexShrink: 1 },
  code: { ...typography.caption, color: colors.inkTertiary, fontWeight: '400' },
  matched: { ...typography.caption, color: colors.inkTertiary },
  meta: { ...typography.caption, color: colors.inkSecondary },
  hint: { ...typography.caption, color: colors.inkSecondary },
  warning: { ...typography.caption, color: colors.warning },
  blocker: { ...typography.caption, color: colors.profit },
  editToggle: { alignSelf: 'flex-start', paddingVertical: 2, marginTop: 2 },
  editToggleText: { ...typography.caption, color: colors.accent, fontWeight: '600' },
})
