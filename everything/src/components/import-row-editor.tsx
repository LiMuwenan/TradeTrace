import { useState } from 'react'
import { StyleSheet, Text, View } from 'react-native'

import { Button, Field, Segmented, Sheet } from '@/components/ui'
import { TYPE_OPTIONS } from '@/components/trade-options'
import type { PlanEdit, PlanRow } from '@/data/import/plan'
import { parseAmountInput, parseDateInput, parseTimeInput } from '@/data/import/row-input'
import type { Stock, TransactionKind } from '@/data/types'
import { colors, spacing, typography } from '@/theme/tokens'
import { formatShares } from '@/utils/format'

/**
 * 一笔待确认交易的逐笔编辑。
 *
 * 输入即改：每次改动立刻回写导入计划，警告、勾选建议与组头统计一起重算，
 * 不需要「保存」按钮——核对时最想要的是改完马上看到结论。
 *
 * 数字与日期怎么解析在 `data/import/row-input.ts` 里定（纯函数、有单测）：
 * 空值一律报错不写回，清空手续费绝不能被静默当成 0。
 */

type NumberField = 'price' | 'shares' | 'commission' | 'dividend'

const FIELD_LABEL: Record<NumberField, string> = {
  price: '价格',
  shares: '股数',
  commission: '手续费',
  dividend: '股息金额',
}

/** 出错的高亮位置：数字字段 + 日期 + 时间 */
type FieldKey = NumberField | 'date' | 'time'

/** 股数展示成绝对值：正负由方向决定，不在输入框里让用户填负号 */
function sharesText(shares: number): string {
  return formatShares(Math.abs(shares)).replace(/,/g, '')
}

export function ImportRowEditor({
  row,
  stocks,
  onEdit,
  onCollapse,
}: {
  row: PlanRow
  /** 本账户内未删除的股票：手工指定用 */
  stocks: Stock[]
  /** 回传一次编辑，返回重建后的行（用于切换方向后同步输入框） */
  onEdit: (edit: PlanEdit) => PlanRow | null
  onCollapse: () => void
}) {
  const [date, setDate] = useState(row.date)
  const [time, setTime] = useState(row.time)
  const [price, setPrice] = useState(String(row.price))
  const [shares, setShares] = useState(sharesText(row.shares))
  const [commission, setCommission] = useState(String(row.commission))
  const [dividend, setDividend] = useState(row.dividend === undefined ? '' : String(row.dividend))
  const [error, setError] = useState<{ field: FieldKey; message: string } | null>(null)
  const [picking, setPicking] = useState(false)
  const [creating, setCreating] = useState(false)
  const [newName, setNewName] = useState(row.stockName)
  const [newCode, setNewCode] = useState(row.stockCode)
  /**
   * 切到股息前的价格/股数/手续费：切回来时补回去。
   * 计划层为保住「股息就没有价格股数」这条不变量会把它们清零，用户点错一次方向不该等于重录。
   */
  const [beforeDividend, setBeforeDividend] = useState<{
    price: number
    shares: number
    commission: number
  } | null>(null)

  const isDividend = row.type === '股息'
  const fieldError = (field: FieldKey) => (error?.field === field ? error.message : undefined)

  /** 切换方向后计划会改动多个字段（股息清零价格股数费用、切回来清空股息），输入框要跟着重置 */
  function syncFrom(next: PlanRow) {
    setDate(next.date)
    setTime(next.time)
    setPrice(String(next.price))
    setShares(sharesText(next.shares))
    setCommission(String(next.commission))
    setDividend(next.dividend === undefined ? '' : String(next.dividend))
    setError(null)
  }

  function changeType(value: TransactionKind) {
    if (value === '股息' && row.type !== '股息') {
      setBeforeDividend({ price: row.price, shares: row.shares, commission: row.commission })
    }
    const next = onEdit({ kind: 'type', value })
    if (!next) return
    syncFrom(next)

    if (value !== '股息' && beforeDividend) {
      // 连发三次编辑：页面侧从最新草稿往后叠，三次都会生效
      onEdit({ kind: 'price', value: beforeDividend.price })
      onEdit({ kind: 'shares', value: Math.abs(beforeDividend.shares) })
      const restored = onEdit({ kind: 'commission', value: beforeDividend.commission })
      if (restored) syncFrom(restored)
      setBeforeDividend(null)
    }
  }

  function changeNumber(field: NumberField, text: string, setText: (value: string) => void) {
    setText(text)
    const parsed = parseAmountInput(FIELD_LABEL[field], text)
    if ('error' in parsed) {
      setError({ field, message: parsed.error })
      return
    }
    setError(null)
    onEdit({ kind: field, value: parsed.value })
  }

  function changeDate(text: string) {
    setDate(text)
    const parsed = parseDateInput(text)
    if ('error' in parsed) {
      setError({ field: 'date', message: parsed.error })
      return
    }
    setError(null)
    onEdit({ kind: 'date', value: parsed.value })
  }

  function changeTime(text: string) {
    setTime(text)
    const parsed = parseTimeInput(text)
    if ('error' in parsed) {
      setError({ field: 'time', message: parsed.error })
      return
    }
    setError(null)
    onEdit({ kind: 'time', value: parsed.value })
  }

  return (
    <View style={styles.root}>
      <Text style={styles.label}>方向</Text>
      <Segmented options={TYPE_OPTIONS} value={row.type} onChange={changeType} />

      <Text style={[styles.label, styles.labelSpaced]}>股票</Text>
      <View style={styles.stockRow}>
        <Text style={styles.stockName} numberOfLines={1}>
          {row.stock.name || '（未填）'}
          {row.stock.code ? <Text style={styles.stockCode}> {row.stock.code}</Text> : null}
        </Text>
        <View style={styles.stockActions}>
          <Button label="选已有" variant="secondary" small onPress={() => setPicking(true)} />
          <Button label="新建" variant="secondary" small onPress={() => setCreating(true)} />
        </View>
      </View>
      <Text style={styles.stockHint}>
        {row.stock.status === 'matched'
          ? '已匹配到账户内已有股票'
          : row.confirmCreate
            ? '将按这里的名称新建股票'
            : '库里没有同名股票，先选已有或新建'}
      </Text>

      <View style={styles.grid}>
        <View style={styles.cell}>
          <Field label="日期" value={date} onChangeText={changeDate} autoCapitalize="none" error={fieldError('date')} />
        </View>
        <View style={styles.cell}>
          <Field label="时间" value={time} onChangeText={changeTime} autoCapitalize="none" error={fieldError('time')} />
        </View>
      </View>

      <View style={styles.grid}>
        <View style={styles.cell}>
          <Field
            label="价格"
            value={price}
            onChangeText={(text) => changeNumber('price', text, setPrice)}
            keyboardType="decimal-pad"
            editable={!isDividend}
            error={fieldError('price')}
          />
        </View>
        <View style={styles.cell}>
          <Field
            label="股数"
            value={shares}
            onChangeText={(text) => changeNumber('shares', text, setShares)}
            keyboardType="decimal-pad"
            editable={!isDividend}
            error={fieldError('shares')}
          />
        </View>
      </View>
      <Field
        label="手续费"
        value={commission}
        onChangeText={(text) => changeNumber('commission', text, setCommission)}
        keyboardType="decimal-pad"
        editable={!isDividend}
        error={fieldError('commission')}
      />
      {isDividend ? (
        <Field
          label="股息金额（负数=红利税补缴）"
          value={dividend}
          onChangeText={(text) => changeNumber('dividend', text, setDividend)}
          keyboardType="decimal-pad"
          error={fieldError('dividend')}
        />
      ) : null}

      <Text style={styles.footnote}>
        {isDividend
          ? '股息没有成交价、股数与手续费：上面三项已置灰，只填股息金额；截图上的金额原样保留作参照。'
          : `成交金额 ${row.amount === undefined ? '未读到' : row.amount.toFixed(2)} 是截图读到的值，改价格或股数只重跑校验，手续费按截图原值保留。`}
      </Text>

      <View style={styles.actions}>
        <Button label="收起" variant="secondary" small onPress={onCollapse} />
      </View>

      <Sheet
        visible={picking}
        title="指定账户内已有股票"
        onClose={() => setPicking(false)}
        footer={<Button label="关闭" variant="secondary" onPress={() => setPicking(false)} />}
      >
        {stocks.length === 0 ? (
          <Text style={styles.empty}>这个账户还没有股票，用「新建」加一只。</Text>
        ) : (
          <View style={styles.pickList}>
            {stocks.map((stock) => (
              <Button
                key={stock.id}
                label={stock.code ? `${stock.name}（${stock.code}）` : stock.name}
                variant="secondary"
                onPress={() => {
                  setPicking(false)
                  const next = onEdit({ kind: 'stock', stockId: stock.id })
                  if (next) syncFrom(next)
                }}
              />
            ))}
          </View>
        )}
      </Sheet>

      <Sheet
        visible={creating}
        title="新建股票"
        onClose={() => setCreating(false)}
        footer={
          <>
            <Button label="取消" variant="secondary" onPress={() => setCreating(false)} />
            <Button
              label="用这只"
              onPress={() => {
                const next = onEdit({ kind: 'newStock', name: newName, code: newCode })
                if (next) {
                  setNewName(next.stockName)
                  setNewCode(next.stockCode)
                  syncFrom(next)
                }
                setCreating(false)
              }}
            />
          </>
        }
      >
        <Field
          label="股票名称"
          value={newName}
          onChangeText={setNewName}
          placeholder="例如：贵州茅台"
          autoFocus
        />
        <Field
          label="股票代码"
          value={newCode}
          onChangeText={setNewCode}
          placeholder="可空，例如：600519"
          autoCapitalize="none"
        />
        <Text style={styles.footnote}>名称必填；代码读不到可以留空，之后在个股页补。</Text>
      </Sheet>
    </View>
  )
}

const styles = StyleSheet.create({
  root: {
    marginTop: spacing.md,
    paddingTop: spacing.md,
    borderTopWidth: 1,
    borderTopColor: colors.line,
  },
  label: { ...typography.label, color: colors.inkSecondary, marginBottom: 6 },
  labelSpaced: { marginTop: spacing.lg },
  stockRow: { flexDirection: 'row', alignItems: 'center', gap: spacing.sm },
  stockName: { ...typography.body, color: colors.ink, flex: 1 },
  stockCode: { ...typography.caption, color: colors.inkTertiary },
  stockActions: { flexDirection: 'row', gap: spacing.sm },
  stockHint: { ...typography.caption, color: colors.inkTertiary, marginTop: spacing.xs },
  grid: { flexDirection: 'row', gap: spacing.md, marginTop: spacing.md },
  cell: { flex: 1 },
  footnote: {
    ...typography.caption,
    color: colors.inkTertiary,
    lineHeight: 18,
    marginBottom: spacing.sm,
  },
  actions: { flexDirection: 'row', justifyContent: 'flex-end', marginTop: spacing.xs },
  pickList: { gap: spacing.sm, paddingBottom: spacing.md },
  empty: { ...typography.body, color: colors.inkSecondary, paddingVertical: spacing.md },
})
