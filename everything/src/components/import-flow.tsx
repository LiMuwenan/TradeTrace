import * as ImagePicker from 'expo-image-picker'
import { router } from 'expo-router'
import { useEffect, useMemo, useRef, useState } from 'react'
import { BackHandler, StyleSheet, Text, View } from 'react-native'

import { AccountRow } from '@/components/account-row'
import { ImportPlanList } from '@/components/import-plan-list'
import {
  Button,
  Card,
  ConfirmDialog,
  EmptyState,
  Loading,
  Pill,
  RowButton,
  Screen,
  TopBar,
} from '@/components/ui'
import { accountHintStatus } from '@/data/import/account-hint'
import { createMlKitEngine } from '@/data/import/engine/mlkit'
import { prepareImage } from '@/data/import/image-prep'
import type { SourceImage } from '@/data/import/image-prep'
import {
  applyPlanEdit,
  buildImportPlan,
  createPlanDraft,
  selectedBatchTrades,
  switchDraftAccount,
} from '@/data/import/plan'
import type { ImportImage, PlanDraft, PlanEdit, PlanRow } from '@/data/import/plan'
import { emptyImageNote, recognizeBatch, skippedSummary, totalRows } from '@/data/import/pipeline'
import type { BatchImage } from '@/data/import/pipeline'
import { encodeOutcomeCounts, summarizeImport } from '@/data/import/result'
import { accountRows } from '@/data/stats'
import { useTrade } from '@/data/trade-context'
import type { BatchIngestResult } from '@/data/types'
import { colors, spacing, typography } from '@/theme/tokens'
import { errorMessage } from '@/utils/errors'
import { todayString } from '@/utils/format'
import { goBack } from '@/utils/navigation'

/**
 * 截图导入的整条链路：选账户 → 选图 → 识别 → 逐笔核对 → 入库。
 *
 * 账户有两种来路：账户详情页发起的直接带进来（跳过选账户这一屏），
 * 首页/账户管理页发起的先在这一屏选一个；两者之后完全一样。
 * 待确认笔只存在内存：退出即丢弃，本组件不写库——写库要等用户点「确认入库」。
 */

/** 一次最多选多少张：图多耗时长、内存压力大，先给个明确上限而不是让应用被拖死 */
const MAX_IMAGES = 30

type Phase = 'account' | 'pick' | 'recognizing' | 'review'

/** 识别结果 → 计划输入：首次建草稿与换账户重建都走这一份口径 */
function toImportImages(images: BatchImage[]): ImportImage[] {
  return images.map((image) => ({ imageHash: image.imageHash, rows: image.rows }))
}

export function ImportFlow({ initialAccountId = '' }: { initialAccountId?: string }) {
  const { state, ready, actions } = useTrade()

  /** 账户在这一屏里可以被换掉，所以它是状态而不是只读的入参 */
  const [accountId, setAccountId] = useState(initialAccountId)
  const [phase, setPhase] = useState<Phase>(initialAccountId ? 'pick' : 'account')
  const [progress, setProgress] = useState({ current: 0, total: 0 })
  const [images, setImages] = useState<BatchImage[]>([])
  const [draft, setDraft] = useState<PlanDraft | null>(null)
  const [notice, setNotice] = useState('')
  const [footerNotice, setFooterNotice] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [pendingExit, setPendingExit] = useState(false)
  const [pendingSwitch, setPendingSwitch] = useState(false)

  const cancelledRef = useRef(false)
  const aliveRef = useRef(true)
  /** 连点保护：`submitting` 要等下一次渲染才生效，同一帧里两次点击都会穿过去 */
  const submittingRef = useRef(false)
  /**
   * 与 `draft` 同步的引用：逐笔编辑可能在一个事件里连发多次（切方向后回填价格/股数/手续费），
   * 用渲染期的 `draft` 会让后一次把前一次覆盖掉，所以每次编辑都从最新草稿往后叠。
   */
  const draftRef = useRef<PlanDraft | null>(null)

  function setDraftState(next: PlanDraft | null) {
    draftRef.current = next
    setDraft(next)
  }

  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
    }
  }, [])

  const account = state.accounts.find((item) => item.id === accountId && !item.deletedAt)
  const accountList = useMemo(() => accountRows(state), [state])
  /** 「今天」在整页只算一次：日期上限校验与识别解析必须用同一个值，跨午夜也不会前后不一致 */
  const today = useMemo(() => todayString(), [])
  const plan = useMemo(
    () => (draft ? buildImportPlan(state, draft, today) : null),
    [state, draft, today],
  )
  /** 账户内未删除的股票：逐笔编辑里手工指定用 */
  const stocks = useMemo(
    () => state.stocks.filter((stock) => stock.accountId === accountId && !stock.deletedAt),
    [state, accountId],
  )
  /** 截图读到的账户信息与当前账户对不上时提示一句，但不挡路；多张图可能读到不同账户，全都列出来 */
  const mismatchedHints = useMemo(() => {
    const hints = [...new Set(images.map((image) => image.accountHint).filter(Boolean))]
    if (!account) return []
    return hints.filter((hint) => accountHintStatus(account.name, hint) === 'mismatch')
  }, [images, account])
  /**
   * 与组一一对应：识别失败的写原因，其余写跳过了哪些非交易行，
   * 再补上解析层对这张图的提醒（比如没读到表头、列位按流水行推断）。
   */
  const imageNotes = useMemo(
    () =>
      images.map((image) => {
        if (image.error) return `识别失败：${image.error}`
        return [skippedSummary(image.skipped), ...image.warnings].filter(Boolean).join('\n')
      }),
    [images],
  )

  /** 已经有识别结果（可能 0 笔）：换完账户应当直接回核对，而不是重新选图 */
  const hasBatch = images.length > 0

  /**
   * 选好账户：把这一批（如果有）绑上去。
   *
   * 换了账户就必须重建草稿——股票实体与幂等键都按账户算，只换一个展示字段会算错匹配；
   * 重建用的是识别结果本身，所以改过的字段、指定的股票、勾选都回到初始（换账户前的提示已说明）。
   * 点回原账户不重建：什么都没变，不该因为点开选择器又点回来就把编辑丢掉。
   */
  function chooseAccount(nextId: string) {
    setFooterNotice('')
    if (nextId !== accountId) {
      setAccountId(nextId)
      const current = draftRef.current
      setDraftState(current ? switchDraftAccount(current, nextId, toImportImages(images)) : null)
    }
    setPhase(hasBatch ? 'review' : 'pick')
  }

  function handleBack() {
    if (phase === 'account') {
      // 从确认页退回来换账户：这一步只是选择，回核对页不会丢任何东西
      if (hasBatch) {
        setPhase('review')
        return
      }
      goBack()
      return
    }
    if (phase !== 'pick') {
      setPendingExit(true)
      return
    }
    goBack()
  }

  // 识别中或已有待确认笔时，返回要先问一句：这些内容都在内存里，走了就没了
  useEffect(() => {
    if (phase === 'pick') return
    const subscription = BackHandler.addEventListener('hardwareBackPress', () => {
      handleBack()
      return true
    })
    return () => subscription.remove()
    // handleBack 只读 phase 与 hasBatch，两者都在依赖里
  }, [phase, hasBatch])

  async function run(assets: ImagePicker.ImagePickerAsset[], leadingNotice = '') {
    const sources: SourceImage[] = assets.map((asset) => ({
      uri: asset.uri,
      width: asset.width,
      height: asset.height,
    }))

    cancelledRef.current = false
    setImages([])
    setDraftState(null)
    setNotice(leadingNotice)
    setPhase('recognizing')
    setProgress({ current: 0, total: sources.length })

    const result = await recognizeBatch(sources, {
      prepare: prepareImage,
      engine: createMlKitEngine(),
      today,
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
      setDraftState(createPlanDraft(accountId, toImportImages(result.images)))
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

  /**
   * 逐笔编辑的唯一入口：改草稿 → 整体重建计划 → 把新行回给编辑器。
   * 回传新行是因为切方向会连带清空价格/股数/手续费，编辑框必须跟着重置。
   */
  function edit(rowId: string, change: PlanEdit): PlanRow | null {
    // 改到与前面某张图撞键时这行会被合并掉；这时不再抛错，交给下次重建渲染
    const base = draftRef.current
    if (!base || !base.rows.some((row) => row.id === rowId)) return null
    const result = applyPlanEdit(state, base, rowId, change, today)
    setDraftState(result.draft)
    return result.plan.groups.flatMap((group) => group.rows).find((row) => row.id === rowId) ?? null
  }

  function toggle(rowId: string, selected: boolean) {
    setFooterNotice('')
    edit(rowId, { kind: 'select', selected })
  }

  /**
   * 确认入库：一次提交整批，成功后整页替换成结果页。
   *
   * 用 replace 而不是 push，是为了让「返回」回到账户详情而不是回到这张还能再点一次的确认页；
   * 提交期间按钮禁用，避免连点写出两批。
   */
  function confirmIngest() {
    if (submittingRef.current || !plan) return
    const trades = selectedBatchTrades(plan)
    if (trades.length === 0) return

    // 账户在这一页可能已经不存在了（同步覆盖了库）：没有账户就没有入库的地方
    if (!account) {
      setFooterNotice('账户已不存在，换一个账户再入库。')
      return
    }

    submittingRef.current = true
    setSubmitting(true)
    setFooterNotice('')

    let result: BatchIngestResult
    try {
      result = actions.ingestBatch({ accountId, trades })
    } catch (error) {
      // 入库入口要么产出完整状态要么抛错，不会留下半批；这里只把原因显示在按钮旁
      setFooterNotice(`入库失败：${errorMessage(error)}`)
      submittingRef.current = false
      setSubmitting(false)
      return
    }

    const outcome = summarizeImport(plan, result)
    router.replace({
      pathname: '/import/result',
      params: {
        accountId,
        batchId: result.batchId,
        ...encodeOutcomeCounts(outcome),
      },
    })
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

  // 带进来的账户被删了：别卡在死路上，引导重新选一个
  if (!account && phase !== 'account') {
    return (
      <Screen scroll>
        <TopBar title="导入截图" onBack={goBack} />
        <EmptyState
          title="账户不存在"
          description="该账户可能已被删除，没法导入到它名下。"
          action={
            <Button
              label="选择其他账户"
              onPress={() => {
                setAccountId('')
                setPhase('account')
              }}
            />
          }
        />
      </Screen>
    )
  }

  const reviewTotal = plan ? plan.selectedCount + plan.skippedCount : 0

  return (
    <Screen scroll>
      <TopBar
        title="导入截图"
        subtitle={phase === 'account' ? '选择账户' : account?.name}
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

      {phase === 'account' ? (
        accountList.length === 0 ? (
          <Card muted>
            <EmptyState
              title="还没有账户"
              description="导入要落到一个证券账户名下：股票匹配、去重与收益都按账户算。先建一个再回来导。"
              action={<Button label="去创建账户" onPress={() => router.push('/accounts')} />}
            />
          </Card>
        ) : (
          <>
            <Card style={styles.accountLeadCard}>
              <Text style={styles.lead}>这批截图导入到哪个账户？</Text>
              <Text style={styles.hint}>
                同一只股票在不同账户是两笔独立记录，所以导入前先定账户。
                不按截图上的券商与尾号自动匹配；选错了在确认页还能换。
              </Text>
            </Card>
            <View style={styles.accountList}>
              {accountList.map((row) => (
                <RowButton key={row.accountId} onPress={() => chooseAccount(row.accountId)}>
                  <AccountRow
                    name={row.name}
                    meta={`${row.stockCount} 只股票 · 持仓 ${row.holdingCount} 只`}
                    chevron
                    right={
                      row.accountId === accountId ? <Pill label="当前" tone="neutral" /> : undefined
                    }
                  />
                </RowButton>
              ))}
            </View>
          </>
        )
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

      {phase === 'review' && account ? (
        <Card style={styles.targetCard}>
          <View style={styles.flex}>
            <Text style={styles.targetLabel}>导入到</Text>
            <Text style={styles.targetName}>{account.name}</Text>
          </View>
          <Button label="换账户" variant="ghost" small onPress={() => setPendingSwitch(true)} />
        </Card>
      ) : null}

      {phase === 'review' && (!plan || reviewTotal === 0) ? (
        <>
          <Card muted>
            <EmptyState
              title="这批图没有识别到交易"
              description="可能截的不是对账单流水，或图太糊。下面写了每张图的情况，换几张继续，或返回。"
              action={<Button label="重新选图" onPress={pick} />}
            />
          </Card>
          {images.length > 0 ? (
            <View style={styles.imageNotes}>
              {images.map((image) => (
                <Text key={`${image.index}-${image.uri}`} style={styles.imageNote}>
                  第 {image.index + 1} 张：{emptyImageNote(image)}
                </Text>
              ))}
            </View>
          ) : null}
        </>
      ) : null}

      {phase === 'review' && plan && reviewTotal > 0 ? (
        <>
          {mismatchedHints.length > 0 ? (
            <Card style={styles.hintCard}>
              <Text style={styles.hintTitle}>账户可能不对</Text>
              <Text style={styles.hintBody}>
                截图读到的是「{mismatchedHints.join('」「')}」，当前导入到「{account?.name}」。
                不影响继续，进错账户的话点上面的「换账户」。
              </Text>
            </Card>
          ) : null}
          <Card style={styles.summaryCard}>
            <Text style={styles.summaryText}>
              共 {reviewTotal} 笔待核对 · 已勾选 {plan.selectedCount} 笔
            </Text>
            <Text style={styles.summaryHint}>
              尚未入库。有疑问的行默认不勾，逐行写明原因
              {plan.createStockCount > 0 ? `；其中 ${plan.createStockCount} 只股票库里还没有` : ''}。
            </Text>
          </Card>
          <ImportPlanList
            plan={plan}
            imageNotes={imageNotes}
            stocks={stocks}
            onToggle={toggle}
            onEdit={edit}
          />
          <Card style={styles.confirmCard}>
            <View style={styles.flex}>
              <Text style={styles.confirmTitle}>已勾选 {plan.selectedCount} 笔</Text>
              <Text style={styles.confirmHint}>
                {footerNotice ||
                  (plan.selectedCount > 0
                    ? '未勾的行不会入库，可以之后再导一次。'
                    : '还没有勾选任何一笔：没勾的行不会入库。')}
              </Text>
            </View>
            <Button
              label={submitting ? '入库中…' : '确认入库'}
              onPress={confirmIngest}
              disabled={!account || plan.selectedCount === 0 || submitting}
            />
          </Card>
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

      <ConfirmDialog
        visible={pendingSwitch}
        title="换个账户？"
        message="已做的修改将丢弃：改过的字段、指定过的股票、勾选状态都会回到初始。截图与识别结果保留，换完之后按新账户重算股票匹配与去重。"
        confirmLabel="去选账户"
        onCancel={() => setPendingSwitch(false)}
        onConfirm={() => {
          setPendingSwitch(false)
          setPhase('account')
        }}
      />
    </Screen>
  )
}

const styles = StyleSheet.create({
  flex: { flex: 1 },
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
  accountLeadCard: { marginBottom: spacing.md },
  accountList: { gap: spacing.sm },
  imageNotes: { marginTop: spacing.md, gap: spacing.xs },
  imageNote: {
    ...typography.caption,
    color: colors.inkTertiary,
    lineHeight: 19,
  },
  targetCard: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
    marginBottom: spacing.md,
  },
  targetLabel: { ...typography.caption, color: colors.inkTertiary },
  targetName: { ...typography.body, fontWeight: '600', color: colors.ink, marginTop: 2 },
  summaryCard: { marginBottom: spacing.md },
  summaryText: { ...typography.body, fontWeight: '600', color: colors.ink },
  summaryHint: {
    ...typography.caption,
    color: colors.inkSecondary,
    marginTop: spacing.xs,
    lineHeight: 18,
  },
  hintCard: { marginBottom: spacing.md, backgroundColor: colors.warningSoft, borderColor: colors.warningSoft },
  hintTitle: { ...typography.body, fontWeight: '600', color: colors.warning },
  hintBody: { ...typography.caption, color: colors.inkSecondary, marginTop: spacing.xs, lineHeight: 18 },
  confirmCard: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
    marginTop: spacing.lg,
  },
  confirmTitle: { ...typography.body, fontWeight: '600', color: colors.ink },
  confirmHint: { ...typography.caption, color: colors.inkSecondary, marginTop: spacing.xs, lineHeight: 18 },
})
