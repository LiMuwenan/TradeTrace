import { StyleSheet, Text, View } from 'react-native'

import { Card } from '@/components/ui'
import { colors, spacing, typography } from '@/theme/tokens'

/**
 * 账户行：首页总览、账户管理、导入时选账户三处共用。
 *
 * 三处要的东西不一样（收益、删除按钮、是否当前账户），所以右侧内容由调用方给，
 * 这里只管「名称 + 一行元信息」这套排版，避免同一份样式抄三遍。
 */
export function AccountRow({
  name,
  meta,
  right,
  chevron = false,
}: {
  name: string
  meta: string
  /** 右侧内容：收益、操作按钮、状态标记等 */
  right?: React.ReactNode
  /** 这一行点了会进下一页时给个箭头 */
  chevron?: boolean
}) {
  return (
    <Card style={styles.row}>
      <View style={styles.main}>
        <Text style={styles.name}>{name}</Text>
        <Text style={styles.meta}>{meta}</Text>
      </View>
      {right}
      {chevron ? <Text style={styles.chevron}>›</Text> : null}
    </Card>
  )
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', alignItems: 'center', gap: spacing.md },
  main: { flex: 1 },
  name: { ...typography.body, fontWeight: '600', color: colors.ink },
  meta: { ...typography.caption, color: colors.inkTertiary, marginTop: 3 },
  chevron: { fontSize: 22, color: colors.inkTertiary, marginLeft: spacing.xs },
})
