import { File, Paths } from 'expo-file-system'
import * as ImagePicker from 'expo-image-picker'
import { useRef, useState } from 'react'
import { Pressable, StyleSheet, Text, View } from 'react-native'

import { Button, Card, Screen, TopBar } from '@/components/ui'
import { createMlKitEngine } from '@/data/import/engine/mlkit'
import type { OcrLine } from '@/data/import/types'
import { colors, spacing, typography } from '@/theme/tokens'
import { goBack } from '@/utils/navigation'

/**
 * 内部验证屏：给 OCR 引擎跑真实样本用，不属于产品流程。
 *
 * 只做三件事：从相册选图、逐张识别并计时、把识别行导出成 JSON。
 * 结论定案后整页删除（见 01 号票「临时验证屏结论确定后可删除」）。
 */

interface PickedImage {
  uri: string
  name: string
}

interface RunResult extends PickedImage {
  lines: OcrLine[]
  ms: number
  error?: string
}

export default function OcrPocScreen() {
  const [images, setImages] = useState<PickedImage[]>([])
  const [results, setResults] = useState<RunResult[]>([])
  const [running, setRunning] = useState(false)
  const [progress, setProgress] = useState({ done: 0, total: 0 })
  const [exportedPath, setExportedPath] = useState('')
  const [notice, setNotice] = useState('')
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const cancelledRef = useRef(false)

  async function pick() {
    const picked = await ImagePicker.launchImageLibraryAsync({
      mediaTypes: ['images'],
      allowsMultipleSelection: true,
      selectionLimit: 30,
      quality: 1,
    })
    if (picked.canceled) return
    setImages(
      picked.assets.map((asset, index) => ({
        uri: asset.uri,
        name: asset.fileName ?? `image-${index + 1}`,
      })),
    )
    setResults([])
    setExportedPath('')
    setNotice('')
    // 清掉上一轮的进度，否则新选完图还挂着「进度 3 / 3」
    setProgress({ done: 0, total: 0 })
  }

  async function run() {
    if (images.length === 0 || running) return
    const engine = createMlKitEngine()
    const next: RunResult[] = []
    cancelledRef.current = false
    setRunning(true)
    setResults([])
    setNotice('')
    setProgress({ done: 0, total: images.length })

    for (const [index, image] of images.entries()) {
      if (cancelledRef.current) break
      setProgress({ done: index + 1, total: images.length })
      const startedAt = Date.now()
      try {
        const lines = await engine.recognize(image.uri)
        next.push({ ...image, lines, ms: Date.now() - startedAt })
      } catch (error) {
        const detail = error instanceof Error ? error.message : String(error)
        next.push({ ...image, lines: [], ms: Date.now() - startedAt, error: detail })
        setNotice(`识别失败：${detail}`)
      }
      setResults([...next])
    }

    setRunning(false)
    if (cancelledRef.current) setNotice(`已取消，完成 ${next.length} / ${images.length} 张`)
  }

  async function exportJson() {
    const payload = {
      exportedAt: new Date().toISOString(),
      engine: 'mlkit-chinese',
      images: results.map((item) => ({
        name: item.name,
        ms: item.ms,
        lineCount: item.lines.length,
        error: item.error ?? null,
        lines: item.lines,
      })),
    }
    const file = new File(Paths.cache, `ocr-poc-${Date.now()}.json`)
    if (file.exists) file.delete()
    file.create({ overwrite: true })
    await file.write(JSON.stringify(payload, null, 2))
    setExportedPath(file.uri)
  }

  return (
    <Screen scroll>
      <TopBar title="OCR 验证（内部）" subtitle="识别结果只用于评测，不入库" onBack={goBack} />

      <Card>
        <Text style={styles.hint}>
          选同花顺对账单截图 → 逐张识别 → 导出识别行与耗时。全程离线，不上传图片。
        </Text>
        <View style={styles.row}>
          <Button label="从相册选图" variant="secondary" onPress={pick} disabled={running} />
          <Button label="开始识别" onPress={run} disabled={running || images.length === 0} />
          {running ? (
            <Button
              label="取消"
              variant="danger"
              onPress={() => {
                cancelledRef.current = true
              }}
            />
          ) : null}
        </View>
        <Text style={styles.meta}>
          已选 {images.length} 张
          {running || progress.total > 0 ? ` · 进度 ${progress.done} / ${progress.total}` : ''}
        </Text>
        {notice ? <Text style={styles.warn}>{notice}</Text> : null}
      </Card>

      {results.map((item) => (
        <Card key={item.uri}>
          <Pressable
            onPress={() => setExpanded((prev) => ({ ...prev, [item.uri]: !prev[item.uri] }))}
          >
            <Text style={styles.name} numberOfLines={1}>
              {item.name}
            </Text>
            <Text style={styles.meta}>
              {item.ms} ms · {item.lines.length} 行{item.error ? ' · 失败' : ''}
              {expanded[item.uri] ? '' : ' · 点开看识别行'}
            </Text>
          </Pressable>
          {expanded[item.uri]
            ? item.lines.map((line, index) => (
                <Text key={`${item.uri}-${index}`} style={styles.line} numberOfLines={2}>
                  {line.y}/{line.x} · {line.text}
                </Text>
              ))
            : null}
        </Card>
      ))}

      {results.length > 0 ? (
        <Card>
          <Button label="导出 JSON" variant="secondary" onPress={exportJson} />
          {exportedPath ? (
            <Text style={styles.meta}>已写入：{exportedPath}</Text>
          ) : (
            <Text style={styles.meta}>导出到应用缓存目录，可用 adb pull 取回</Text>
          )}
        </Card>
      ) : null}
    </Screen>
  )
}

const styles = StyleSheet.create({
  hint: {
    color: colors.inkSecondary,
    ...typography.body,
    lineHeight: typography.body.fontSize * 1.6,
  },
  row: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: spacing.sm,
    marginTop: spacing.md,
  },
  meta: {
    color: colors.inkTertiary,
    ...typography.caption,
    marginTop: spacing.sm,
  },
  warn: {
    color: colors.profit,
    ...typography.caption,
    marginTop: spacing.sm,
  },
  name: {
    color: colors.ink,
    ...typography.body,
    fontWeight: '600',
  },
  line: {
    color: colors.inkSecondary,
    ...typography.caption,
    ...typography.number,
    marginTop: spacing.xs,
  },
})
