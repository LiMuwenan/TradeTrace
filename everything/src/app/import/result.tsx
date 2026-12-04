import { router, useLocalSearchParams } from 'expo-router'
import { useMemo } from 'react'
import { StyleSheet, Text, View } from 'react-native'

import { Button, Card, EmptyState, Loading, Pill, Screen, TopBar } from '@/components/ui'
import { typeTone } from '@/components/trade-options'
import { decodeOutcomeCounts, importedTrades, outcomeSkipLines } from '@/data/import/result'
import { useTrade } from '@/data/trade-context'
import { colors, spacing, typography } from '@/theme/tokens'
import { formatNumber, formatPrice, formatShares, shortDate } from '@/utils/format'
import { goBack } from '@/utils/navigation'

/**
 * 导入结果页。
 *
 * 「入了多少笔」不从路由参数拿，而是按批次标识回查库内流水——参数可能过期或被改，
 * 库里的才算数；顺带证明同一批的流水确实共享批次标识、已经落库。
 * 跳过数只能由入库那一刻的结果给出（库里不给「跳过」留痕），所以走参数传过来。
 */

/** 路由参数全是字符串：跳转时由导入页拼好，这里只做解析（用 type 而非 interface，才能匹配 expo-router 的索引签名约束） */
type ImportResultParams = {
  accountId: string
  batchId: string
} & Record<string, string>

export default function ImportResultScreen() {
  const params = useLocalSearchParams<ImportResultParams>()
  const { state, ready } = useTrade()

  const account = state.accounts.find((item) => item.id === params.accountId && !item.deletedAt)
  const counts = useMemo(() => decodeOutcomeCounts(params), [params])
  const inserted = useMemo(() => importedTrades(state, params.batchId ?? ''), [state, params.batchId])
  const skipLines = useMemo(() => outcomeSkipLines(counts), [counts])
  const skippedTotal = skipLines.reduce((sum, line) => sum + line.count, 0)

  /** 这批流水来自哪些图、用的哪个模板：把「溯源可查」摆到界面上，而不是只写在说明里 */
  const trace = useMemo(() => {
    const images = new Set<string>()
    const templates = new Set<string>()
    for (const trade of inserted) {
      if (trade.sourceRef?.imageHash) images.add(trade.sourceRef.imageHash.slice(0, 8))
      if (trade.sourceRef?.templateId) templates.add(trade.sourceRef.templateId)
    }
    return { images: [...images], templates: [...templates] }
  }, [inserted])

  const stockName = useMemo(() => {
    const byId = new Map(state.stocks.map((stock) => [stock.id, stock.name]))
    return (stockId: string) => byId.get(stockId) ?? '（未知股票）'
  }, [state.stocks])

  function goToAccount() {
    if (!account) {
      goBack()
      return
    }
    // 结果页是把导入页整页替换掉的，正常栈里退一步就是账户详情
    if (router.canGoBack()) {
      router.back()
      return
    }
    router.replace({ pathname: '/account/[id]', params: { id: account.id } })
  }

  if (!ready) {
    return (
      <Screen>
        <Loading />
      </Screen>
    )
  }

  if (!params.batchId) {
    return (
      <Screen scroll>
        <TopBar title="导入结果" onBack={goBack} />
        <EmptyState title="没有可显示的结果" description="这一步需要从导入流程进来。" />
      </Screen>
    )
  }

  return (
    <Screen scroll>
      <TopBar title="导入结果" subtitle={account?.name} onBack={goToAccount} />

      <Card style={styles.heroCard}>
        <Text style={styles.heroLabel}>已入库</Text>
        <Text style={[typography.hero, styles.heroValue]}>{inserted.length} 笔</Text>
        <Text style={styles.heroMeta}>
          {counts.createdStocks > 0 ? `新建 ${counts.createdStocks} 只股票 · ` : ''}
          {skippedTotal > 0 ? `跳过 ${skippedTotal} 笔` : '没有跳过'}
          {counts.mergedDuplicates > 0 ? ` · 合并 ${counts.mergedDuplicates} 笔` : ''}
        </Text>
      </Card>

      {skipLines.length > 0 || counts.mergedDuplicates > 0 ? (
        <Card style={styles.block}>
          <Text style={styles.blockTitle}>没入账的都去哪了</Text>
          {skipLines.map((line) => (
            <View key={line.label} style={styles.skipRow}>
              <Text style={styles.skipLabel}>{line.label}</Text>
              <Text style={[styles.skipCount, typography.number]}>{line.count} 笔</Text>
            </View>
          ))}
          {counts.mergedDuplicates > 0 ? (
            <Text style={styles.note}>
              另有 {counts.mergedDuplicates} 笔因截图重叠被合并成同一笔，没有重复入账。
            </Text>
          ) : null}
        </Card>
      ) : null}

      {inserted.length > 0 ? (
        <Card style={styles.block}>
          <Text style={styles.blockTitle}>这批流水</Text>
          {inserted.map((trade) => (
            <View key={trade.id} style={styles.tradeRow}>
              <Pill label={trade.type} tone={typeTone(trade.type)} />
              <Text style={styles.tradeName} numberOfLines={1}>
                {stockName(trade.stockId)}
              </Text>
              <Text style={[styles.tradeMeta, typography.number]}>
                {shortDate(trade.date)}{' '}
                {trade.type === '股息'
                  ? `股息 ${formatNumber(trade.dividend ?? 0, 2)}`
                  : `${formatShares(Math.abs(trade.shares))}股 @${formatPrice(trade.price)}`}
              </Text>
            </View>
          ))}
        </Card>
      ) : (
        <Card muted>
          <EmptyState
            title="这批一笔都没写进去"
            description="勾选的笔都在入库时被跳过了，原因见上面的分类。回去核对后再导一次即可。"
          />
        </Card>
      )}

      <Card style={styles.block}>
        <Text style={styles.blockTitle}>溯源</Text>
        <Text style={styles.note}>
          批次 {params.batchId.slice(0, 8)}
          {trace.images.length > 0
            ? ` · 来自 ${trace.images.length} 张图（${trace.images.join('、')}）`
            : ''}
          {trace.templates.length > 0 ? ` · 模板 ${trace.templates.join('、')}` : ''}
        </Text>
        <Text style={styles.note}>
          每笔都记着图片来源哈希、模板标识与行号，日后要按批追查或做撤销时不必改数据结构。
        </Text>
      </Card>

      <View style={styles.actions}>
        <Button label="去账户查看" onPress={goToAccount} />
      </View>
    </Screen>
  )
}

const styles = StyleSheet.create({
  heroCard: { alignItems: 'center', paddingVertical: spacing.xl },
  heroLabel: { ...typography.caption, color: colors.inkSecondary },
  heroValue: { color: colors.ink, marginTop: spacing.xs },
  heroMeta: { ...typography.caption, color: colors.inkSecondary, marginTop: spacing.xs },
  block: { marginTop: spacing.md },
  blockTitle: { ...typography.body, fontWeight: '600', color: colors.ink, marginBottom: spacing.sm },
  skipRow: { flexDirection: 'row', justifyContent: 'space-between', paddingVertical: spacing.xs },
  skipLabel: { ...typography.body, color: colors.inkSecondary, flex: 1 },
  skipCount: { ...typography.body, color: colors.ink },
  note: { ...typography.caption, color: colors.inkTertiary, marginTop: spacing.xs, lineHeight: 18 },
  tradeRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
    paddingVertical: spacing.sm,
    borderTopWidth: 1,
    borderTopColor: colors.line,
  },
  tradeName: { ...typography.body, color: colors.ink, flex: 1 },
  tradeMeta: { ...typography.caption, color: colors.inkSecondary },
  actions: { marginTop: spacing.lg },
})
