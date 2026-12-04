import * as ImagePicker from 'expo-image-picker'
import { useLocalSearchParams } from 'expo-router'
import { useEffect, useMemo, useRef, useState } from 'react'
import { BackHandler, StyleSheet, Text, View } from 'react-native'

import { ImportPlanList } from '@/components/import-plan-list'
import { Button, Card, ConfirmDialog, EmptyState, Loading, Screen, TopBar } from '@/components/ui'
import { createMlKitEngine } from '@/data/import/engine/mlkit'
import { prepareImage } from '@/data/import/image-prep'
import type { SourceImage } from '@/data/import/image-prep'
import { applyPlanEdit, buildImportPlan, createPlanDraft } from '@/data/import/plan'
import type { PlanDraft } from '@/data/import/plan'
import { recognizeBatch, skippedSummary, totalRows } from '@/data/import/pipeline'
import type { BatchImage } from '@/data/import/pipeline'
import { useTrade } from '@/data/trade-context'
import { colors, spacing, typography } from '@/theme/tokens'
import { errorMessage } from '@/utils/errors'
import { todayString } from '@/utils/format'
import { goBack } from '@/utils/navigation'

/**
 * 导入链路的选图、识别与待确认列表。
 *
 * 账户从路由参数带进来（账户详情页发起的），这条链路里不再问账户。
 * 待确认笔只存在内存：退出即丢弃，本页不写库——写库要等用户在确认页点「确认入库」。
 */

/** 一次最多选多少张：图多耗时长、内存压力大，先给个明确上限而不是让应用被拖死 */
const MAX_IMAGES = 30

type Phase = 'pick' | 'recognizing' | 'review'

export default function ImportScreen() {
  const { accountId } = useLocalSearchParams<{ accountId: string }>()
  const { state, ready } = useTrade()

  const [phase, setPhase] = useState<Phase>('pick')
  const [progress, setProgress] = useState({ current: 0, total: 0 })
  const [images, setImages] = useState<BatchImage[]>([])
  const [draft, setDraft] = useState<PlanDraft | null>(null)
  const [notice, setNotice] = useState('')
  const [pendingExit, setPendingExit] = useState(false)

  const cancelledRef = useRef(false)
  const aliveRef = useRef(true)

  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
    }
  }, [])

  const account = state.accounts.find((item) => item.id === accountId && !item.deletedAt)
  const plan = useMemo(() => (draft ? buildImportPlan(state, draft) : null), [state, draft])
  /** 与组一一对应：识别失败的写原因，其余写跳过了哪些非交易行 */
  const imageNotes = useMemo(
    () => images.map((image) => (image.error ? `识别失败：${image.error}` : skippedSummary(image.skipped))),
    [images],
  )
  /** 整批 0 笔时列表不渲染组，跳过汇总单独落在空状态下面，避免「一笔没读到」把跳过原因也吞了 */
  const skippedNote = useMemo(
    () => skippedSummary(images.flatMap((image) => image.skipped)),
    [images],
  )

  // 识别中或已有待确认笔时，返回要先问一句：这些内容都在内存里，走了就没了
  const needsConfirm = phase !== 'pick'
  useEffect(() => {
    if (!needsConfirm) return
    const subscription = BackHandler.addEventListener('hardwareBackPress', () => {
      setPendingExit(true)
      return true
    })
    return () => subscription.remove()
  }, [needsConfirm])

  async function run(assets: ImagePicker.ImagePickerAsset[], leadingNotice = '') {
    const sources: SourceImage[] = assets.map((asset) => ({
      uri: asset.uri,
      width: asset.width,
      height: asset.height,
    }))

    cancelledRef.current = false
    setImages([])
    setDraft(null)
    setNotice(leadingNotice)
    setPhase('recognizing')
    setProgress({ current: 0, total: sources.length })

    const result = await recognizeBatch(sources, {
      prepare: prepareImage,
      engine: createMlKitEngine(),
      today: todayString(),
      onProgress: (current, total) => {
        if (aliveRef.current) setProgress({ current, total })
      },
      shouldCancel: () => cancelledRef.current,
    })

    // 用户已取消并退页：不再回写状态，识别结果直接丢弃
    if (!aliveRef.current || result.cancelled) return

    const failed = result.images.filter((image) => image.error)
    if (failed.length > 0) {
      const message = `${failed.length} 张没识别成功：${failed
        .map((image) => `第 ${image.index + 1} 张（${image.error}）`)
        .join('、')}`
      setNotice(leadingNotice ? `${leadingNotice}；${message}` : message)
    }
    setImages(result.images)
    setPhase('review')
    if (totalRows(result.images) > 0) {
      setDraft(
        createPlanDraft(
          accountId,
          result.images.map((image) => ({ imageHash: image.imageHash, rows: image.rows })),
        ),
      )
    }
  }

  async function pick() {
    setNotice('')
    let picked: ImagePicker.ImagePickerResult
    try {
      picked = await ImagePicker.launchImageLibraryAsync({
        mediaTypes: ['images'],
        allowsMultipleSelection: true,
        selectionLimit: MAX_IMAGES,
        quality: 1,
      })
    } catch (error) {
      setNotice(`打不开相册：${errorMessage(error)}`)
      return
    }
    if (picked.canceled) return
    const assets = picked.assets.slice(0, MAX_IMAGES)
    if (assets.length === 0) return
    const leading =
      picked.assets.length > MAX_IMAGES
        ? `一次最多 ${MAX_IMAGES} 张，本次只处理前 ${MAX_IMAGES} 张`
        : ''
    await run(assets, leading)
  }

  function toggle(rowId: string, selected: boolean) {
    if (!draft) return
    setDraft(applyPlanEdit(state, draft, rowId, { kind: 'select', selected }).draft)
  }

  function handleBack() {
    if (needsConfirm) {
      setPendingExit(true)
      return
    }
    goBack()
  }

  function discardAndExit() {
    cancelledRef.current = true
    setPendingExit(false)
    goBack()
  }

  if (!ready) {
    return (
      <Screen>
        <Loading />
      </Screen>
    )
  }

  if (!account) {
    return (
      <Screen scroll>
        <TopBar title="导入截图" onBack={goBack} />
        <EmptyState title="账户不存在" description="该账户可能已被删除，无法导入到它名下。" />
      </Screen>
    )
  }

  const reviewTotal = plan ? plan.selectedCount + plan.skippedCount : 0

  return (
    <Screen scroll>
      <TopBar
        title="导入截图"
        subtitle={account.name}
        onBack={handleBack}
        right={
          phase === 'review' ? (
            <Button label="重选" variant="ghost" small onPress={pick} />
          ) : undefined
        }
      />

      {notice ? (
        <Card style={styles.noticeCard}>
          <Text style={styles.notice}>{notice}</Text>
        </Card>
      ) : null}

      {phase === 'pick' ? (
        <Card>
          <Text style={styles.lead}>选同花顺对账单截图（可多选）</Text>
          <Text style={styles.hint}>
            逐张离线识别，只在本机算出待确认的交易，不入库、不上传。
            识别完成后按截图逐笔核对，确认前写不进账户。
          </Text>
          <Button label="从相册选图" onPress={pick} style={styles.action} />
        </Card>
      ) : null}

      {phase === 'recognizing' ? (
        <Card>
          <Text style={styles.lead}>
            正在识别 第 {progress.current} / 共 {progress.total} 张
          </Text>
          <View style={styles.progressTrack}>
            <View
              style={[
                styles.progressFill,
                { width: `${progress.total > 0 ? Math.round((progress.current / progress.total) * 100) : 0}%` },
              ]}
            />
          </View>
          <Text style={styles.hint}>
            逐张串行识别，中途返回会丢弃已识别内容，不会在后台继续跑。
          </Text>
          <Button
            label="取消识别"
            variant="secondary"
            onPress={() => setPendingExit(true)}
            style={styles.action}
          />
        </Card>
      ) : null}

      {phase === 'review' && (!plan || reviewTotal === 0) ? (
        <>
          <Card muted>
            <EmptyState
              title="这批图没有识别到交易"
              description="可能截的不是对账单流水，或图太糊。换几张继续，或返回账户。"
              action={<Button label="重新选图" onPress={pick} />}
            />
          </Card>
          {skippedNote ? <Text style={styles.skippedNote}>{skippedNote}</Text> : null}
        </>
      ) : null}

      {phase === 'review' && plan && reviewTotal > 0 ? (
        <>
          <Card style={styles.summaryCard}>
            <Text style={styles.summaryText}>
              共 {reviewTotal} 笔待核对 · 已勾选 {plan.selectedCount} 笔
            </Text>
            <Text style={styles.summaryHint}>
              尚未入库。有疑问的行默认不勾，逐行写明原因
              {plan.createStockCount > 0 ? `；其中 ${plan.createStockCount} 只股票库里还没有` : ''}。
            </Text>
          </Card>
          <ImportPlanList plan={plan} imageNotes={imageNotes} onToggle={toggle} />
        </>
      ) : null}

      <View style={styles.footer} />

      <ConfirmDialog
        visible={pendingExit}
        title={phase === 'recognizing' ? '放弃这次识别？' : '放弃这些待确认笔？'}
        message={
          phase === 'recognizing'
            ? '返回会丢弃已选的图片和已识别的内容，不在后台继续识别。'
            : '待确认笔只存在内存里，返回后全部丢弃，需要重新选图识别。'
        }
        confirmLabel="放弃"
        onCancel={() => setPendingExit(false)}
        onConfirm={discardAndExit}
      />
    </Screen>
  )
}

const styles = StyleSheet.create({
  lead: { ...typography.body, fontWeight: '600', color: colors.ink },
  hint: {
    ...typography.caption,
    color: colors.inkSecondary,
    marginTop: spacing.sm,
    lineHeight: 19,
  },
  action: { marginTop: spacing.lg },
  footer: { height: spacing.xxl },
  progressTrack: {
    height: 6,
    borderRadius: 3,
    backgroundColor: colors.surfaceMuted,
    overflow: 'hidden',
    marginTop: spacing.md,
  },
  progressFill: { height: 6, borderRadius: 3, backgroundColor: colors.accent },
  noticeCard: { marginBottom: spacing.md },
  notice: { ...typography.caption, color: colors.warning, lineHeight: 19 },
  skippedNote: {
    ...typography.caption,
    color: colors.inkTertiary,
    marginTop: spacing.md,
    textAlign: 'center',
  },
  summaryCard: { marginBottom: spacing.md },
  summaryText: { ...typography.body, fontWeight: '600', color: colors.ink },
  summaryHint: {
    ...typography.caption,
    color: colors.inkSecondary,
    marginTop: spacing.xs,
    lineHeight: 18,
  },
})
