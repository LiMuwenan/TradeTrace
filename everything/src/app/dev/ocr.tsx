import * as ImagePicker from 'expo-image-picker'
import { useState } from 'react'
import { NativeModules, Platform, StyleSheet, Text, View } from 'react-native'

import { Button, Card, Screen, TopBar } from '@/components/ui'
import { TextRecognitionScript, createMlKitEngine } from '@/data/import/engine/mlkit'
import { prepareImage } from '@/data/import/image-prep'
import type { PreparedImage } from '@/data/import/image-prep'
import type { OcrLine } from '@/data/import/types'
import { colors, spacing, typography } from '@/theme/tokens'
import { goBack } from '@/utils/navigation'

/**
 * 内部诊断屏：OCR 在真机上失败时，用它把「哪一步、什么错」原样显示出来。
 *
 * 产品流程只把原生异常翻成一句人话（`ocrErrorMessage`），排查需要原文，所以这里不做美化：
 * 压缩结果、识别结果、失败的原始 message 与原生栈都照实列出，长按文字可复制。
 * 不读库、不写库，也不属于产品流程。
 */

/** 一步的结果：失败就把原文留下，不翻译 */
interface Step {
  label: string
  ok: boolean
  detail: string
}

interface Row {
  uri: string
  name: string
  steps: Step[]
}

/** 异常原文 + 能拿到的原生栈（Hermes 跨桥时会挂 `nativeStackAndroid`） */
function describe(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error)
  const frames = (
    error as {
      nativeStackAndroid?: { methodName: string; file?: string; lineNumber?: number }[]
    }
  )?.nativeStackAndroid
  if (Array.isArray(frames) && frames.length > 0) {
    const lines = frames
      .slice(0, 12)
      .map((frame) => `  at ${frame.methodName} (${frame.file ?? '?'}:${frame.lineNumber ?? 0})`)
    return `${message}\n${lines.join('\n')}`
  }
  const stack = error instanceof Error ? error.stack : ''
  return stack ? `${message}\n${stack}` : message
}

/** 诊断屏只摊前这么多行：一屏够看清版面，再多也复制不动 */
const MAX_DUMP_LINES = 120

/**
 * 把识别行连同坐标摊平。
 *
 * 只报「多少行」看不出问题出在哪：整行被并成一条、表头没读到、列位置偏了，
 * 都要看原文与坐标才能分辨。逐词坐标（`parts`）只在引擎给了的时候附在行下。
 */
function describeLines(lines: OcrLine[]): string {
  const body = lines.slice(0, MAX_DUMP_LINES).map((line) => {
    const head = `y=${Math.round(line.y)} x=${Math.round(line.x)} w=${Math.round(line.width)} h=${Math.round(line.height)} | ${line.text}`
    if (!line.parts) return head
    const parts = line.parts.map((part) => `[${part.text}]x=${Math.round(part.x)}`).join(' ')
    return `${head}\n    └ ${parts}`
  })
  const more = lines.length > MAX_DUMP_LINES ? `\n…只列前 ${MAX_DUMP_LINES} 行，共 ${lines.length} 行` : ''
  return `${lines.length} 行\n${body.join('\n')}${more}`
}

/** 三步走：压缩 → 识别压缩图 → 识别原图（只在第二步失败时才试原图） */
async function diagnose(
  asset: ImagePicker.ImagePickerAsset,
  engine: ReturnType<typeof createMlKitEngine>,
  push: (step: Step) => void,
): Promise<void> {
  let prepared: PreparedImage | null = null
  try {
    prepared = await prepareImage({ uri: asset.uri, width: asset.width, height: asset.height })
    push({
      label: '压缩',
      ok: true,
      detail: `${prepared.width}×${prepared.height} · 哈希 ${
        prepared.imageHash ? prepared.imageHash.slice(0, 8) : '（未取到）'
      }`,
    })
  } catch (error) {
    push({ label: '压缩', ok: false, detail: describe(error) })
  }

  try {
    const lines = await engine.recognize(prepared?.uri ?? asset.uri)
    push({ label: '识别（压缩图）', ok: true, detail: describeLines(lines) })
  } catch (error) {
    push({ label: '识别（压缩图）', ok: false, detail: describe(error) })
    try {
      const lines = await engine.recognize(asset.uri)
      push({ label: '识别（原图）', ok: true, detail: describeLines(lines) })
    } catch (fallbackError) {
      push({ label: '识别（原图）', ok: false, detail: describe(fallbackError) })
    }
    // 中文模型两次都失败：换拉丁模型再跑一次，区分「中文模型没起来」和「引擎整体坏了」
    try {
      const latin = createMlKitEngine(TextRecognitionScript.LATIN)
      const lines = await latin.recognize(prepared?.uri ?? asset.uri)
      push({
        label: '识别（拉丁对照）',
        ok: true,
        detail: `拉丁能跑，说明是中文模型没加载起来\n${describeLines(lines)}`,
      })
    } catch (latinError) {
      push({
        label: '识别（拉丁对照）',
        ok: false,
        detail: `${describe(latinError)}\n拉丁也失败，说明是引擎/初始化层面的问题`,
      })
    }
  } finally {
    prepared?.dispose()
  }
}

export default function OcrDiagnosticsScreen() {
  const [rows, setRows] = useState<Row[]>([])
  const [running, setRunning] = useState(false)
  const [notice, setNotice] = useState('')

  const engineLinked = Boolean(NativeModules.TextRecognition)

  async function run() {
    if (running) return
    setNotice('')
    let picked: ImagePicker.ImagePickerResult
    try {
      picked = await ImagePicker.launchImageLibraryAsync({
        mediaTypes: ['images'],
        allowsMultipleSelection: true,
        selectionLimit: 3,
        quality: 1,
      })
    } catch (error) {
      setNotice(`打不开相册：${describe(error)}`)
      return
    }
    if (picked.canceled || picked.assets.length === 0) return

    setRunning(true)
    setRows(
      picked.assets.map((asset) => ({
        uri: asset.uri,
        name: asset.fileName ?? '未命名',
        steps: [],
      })),
    )

    const engine = createMlKitEngine()
    for (const [index, asset] of picked.assets.entries()) {
      await diagnose(asset, engine, (step) => {
        setRows((current) =>
          current.map((row, i) => (i === index ? { ...row, steps: [...row.steps, step] } : row)),
        )
      })
    }
    setRunning(false)
  }

  return (
    <Screen scroll>
      <TopBar title="OCR 诊断（内部）" subtitle="把这一屏截图发我就能定位" onBack={goBack} />

      <Card>
        <Text style={styles.cardTitle}>环境自检</Text>
        <Line
          label="识别模块"
          value={engineLinked ? '已加载（NativeModules.TextRecognition）' : '缺失'}
          ok={engineLinked}
        />
        <Line label="系统" value={`Android ${Platform.Version}`} />
        <Line label="包类型" value={__DEV__ ? '调试包（连 Metro）' : '发布包（无 Metro）'} />
        <Text style={styles.hint}>
          选 1～3 张同花顺截图，逐步跑「压缩 → 识别压缩图 → 识别原图」。
          失败的那一步会把原生异常原文与栈照实列出来，长按文字可复制。
        </Text>
        <Button
          label={running ? '诊断中…' : '选图并诊断'}
          onPress={run}
          disabled={running}
          style={styles.action}
        />
        {notice ? <Text style={styles.notice}>{notice}</Text> : null}
      </Card>

      {rows.map((row) => (
        <Card key={row.uri} style={styles.rowCard}>
          <Text style={styles.rowName} numberOfLines={1}>
            {row.name}
          </Text>
          <Text style={styles.rowUri} numberOfLines={2} selectable>
            {row.uri}
          </Text>
          {row.steps.length === 0 ? <Text style={styles.hint}>等待诊断…</Text> : null}
          {row.steps.map((step) => (
            <View key={step.label} style={styles.step}>
              <Text
                style={[styles.stepLabel, { color: step.ok ? colors.inkSecondary : colors.profit }]}
              >
                {step.ok ? '✓' : '✕'} {step.label}
              </Text>
              <Text style={[styles.stepDetail, !step.ok && styles.stepDetailError]} selectable>
                {step.detail}
              </Text>
            </View>
          ))}
        </Card>
      ))}
    </Screen>
  )
}

function Line({ label, value, ok }: { label: string; value: string; ok?: boolean }) {
  return (
    <View style={styles.line}>
      <Text style={styles.lineLabel}>{label}</Text>
      <Text style={[styles.lineValue, ok === false && { color: colors.profit }]} numberOfLines={2}>
        {value}
      </Text>
    </View>
  )
}

const styles = StyleSheet.create({
  cardTitle: { ...typography.body, fontWeight: '600', color: colors.ink, marginBottom: spacing.sm },
  hint: { ...typography.caption, color: colors.inkSecondary, marginTop: spacing.sm, lineHeight: 19 },
  action: { marginTop: spacing.md },
  notice: { ...typography.caption, color: colors.profit, marginTop: spacing.sm },
  line: { flexDirection: 'row', gap: spacing.sm, paddingVertical: 3 },
  lineLabel: { ...typography.caption, color: colors.inkTertiary, width: 64 },
  lineValue: { ...typography.caption, color: colors.ink, flex: 1 },
  rowCard: { marginTop: spacing.md },
  rowName: { ...typography.body, fontWeight: '600', color: colors.ink },
  rowUri: { ...typography.caption, color: colors.inkTertiary, marginTop: 2 },
  step: {
    marginTop: spacing.sm,
    borderTopWidth: 1,
    borderTopColor: colors.line,
    paddingTop: spacing.sm,
  },
  stepLabel: { ...typography.caption, fontWeight: '600' },
  stepDetail: { ...typography.caption, color: colors.inkSecondary, marginTop: 2, lineHeight: 18 },
  stepDetailError: { color: colors.profit },
})
