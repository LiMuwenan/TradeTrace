import { router } from 'expo-router'
import { useEffect, useState } from 'react'
import { StyleSheet, Text, View } from 'react-native'

import { Button, Card, ConfirmDialog, Field, Loading, Screen, TopBar } from '@/components/ui'
import { holdingsSync, loadHoldingsSyncStatus } from '@/data/holdings-sync'
import type { HoldingsSyncStatus } from '@/data/holdings-sync'
import { loadMarketConfig, saveMarketConfig, validateMarketUrl } from '@/data/market-config'
import type { MarketConfig } from '@/data/market-config'
import { loadStockDictionary, testMarketConnection } from '@/data/market-service'
import { applyPull, preparePull, pushToCloud } from '@/data/sync'
import type { PendingPull } from '@/data/sync'
import {
  DEFAULT_WEBDAV_URL,
  loadSyncConfig,
  normalizeBaseUrl,
  remotePath,
  saveSyncConfig,
} from '@/data/sync-config'
import type { SyncConfig } from '@/data/sync-config'
import { useTrade } from '@/data/trade-context'
import { colors, spacing, typography } from '@/theme/tokens'
import { nowIso } from '@/utils/format'
import { goBack } from '@/utils/navigation'

export default function SettingsScreen() {
  const { state, actions, ready } = useTrade()
  const [config, setConfig] = useState<SyncConfig | null>(null)
  const [url, setUrl] = useState(DEFAULT_WEBDAV_URL)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [remoteDeviceId, setRemoteDeviceId] = useState('')
  const [busy, setBusy] = useState<'upload' | 'download' | null>(null)
  const [notice, setNotice] = useState('')
  const [noticeOk, setNoticeOk] = useState(true)
  const [confirming, setConfirming] = useState(false)
  /** 已下载待裁决的云端库；有值时弹窗才应该出现 */
  const [pending, setPending] = useState<PendingPull | null>(null)
  const [pendingDetail, setPendingDetail] = useState('')
  const [market, setMarket] = useState<MarketConfig | null>(null)
  const [marketUrl, setMarketUrl] = useState('')
  const [marketBusy, setMarketBusy] = useState<'test' | 'refresh' | null>(null)
  const [dictInfo, setDictInfo] = useState('')
  const [holdingsStatus, setHoldingsStatus] = useState<HoldingsSyncStatus | null>(null)
  const [holdingsBusy, setHoldingsBusy] = useState(false)
  const [holdingsNotice, setHoldingsNotice] = useState<{ text: string; ok: boolean } | null>(null)

  useEffect(() => {
    let alive = true
    loadHoldingsSyncStatus().then((loaded) => {
      if (!alive) return
      setHoldingsStatus(loaded)
    })
    return () => {
      alive = false
    }
  }, [])

  useEffect(() => {
    let alive = true
    loadMarketConfig().then((loaded) => {
      if (!alive) return
      setMarket(loaded)
      setMarketUrl(loaded.baseUrl)
    })
    return () => {
      alive = false
    }
  }, [])

  useEffect(() => {
    let alive = true
    loadSyncConfig().then((loaded) => {
      if (!alive) return
      setConfig(loaded)
      setUrl(loaded.webdavUrl)
      setUsername(loaded.username)
      setPassword(loaded.password)
      setRemoteDeviceId(loaded.remoteDeviceId)
    })
    return () => {
      alive = false
    }
  }, [])

  function showNotice(message: string, ok: boolean) {
    setNotice(message)
    setNoticeOk(ok)
  }

  /** 保存当前表单，返回保存后的配置（校验失败返回 null） */
  async function persist(): Promise<SyncConfig | null> {
    if (!config) return null
    if (!username.trim() || !password.trim()) {
      showNotice('请填写坚果云账号与应用密码', false)
      return null
    }
    const next: SyncConfig = {
      ...config,
      webdavUrl: normalizeBaseUrl(url),
      username: username.trim(),
      password: password.trim(),
      remoteDeviceId: remoteDeviceId.trim(),
    }
    await saveSyncConfig(next)
    setConfig(next)
    setUrl(next.webdavUrl)
    return next
  }

  async function saveOnly() {
    const saved = await persist()
    if (saved) showNotice('配置已保存', true)
  }

  async function upload() {
    if (!ready) {
      showNotice('本机数据仍在加载，请稍候再同步', false)
      return
    }
    const saved = await persist()
    if (!saved) return
    setBusy('upload')
    try {
      const result = await pushToCloud(saved, state.revision)
      if (result.ok) {
        const next = { ...saved, lastSyncAt: nowIso() }
        await saveSyncConfig(next)
        setConfig(next)
      }
      showNotice(result.message, result.ok)
    } catch (error) {
      // 兜底：任何未预料的异常也不能把按钮永久卡在「上传中」
      console.warn('[TradeTrace] 上传流程异常', error)
      showNotice(`上传失败：${error instanceof Error ? error.message : String(error)}`, false)
    } finally {
      setBusy(null)
    }
  }

  /**
   * 第一步：把云端库拉下来看清楚版本关系，**不动本机数据**。
   * 需要覆盖时再弹窗让用户点头——整库替换是不可逆的。
   */
  async function checkRemote() {
    setConfirming(false)
    if (!ready) {
      showNotice('本机数据仍在加载，请稍候再同步', false)
      return
    }
    const saved = await persist()
    if (!saved) return
    setBusy('download')
    try {
      const result = await preparePull(saved, state.revision)
      if (!result.ok) {
        showNotice(result.message, false)
        return
      }
      if (!result.pending) {
        showNotice(result.message, true)
        return
      }
      setPending(result.pending)
      setPendingDetail(result.detail ?? '')
      setConfirming(true)
    } catch (error) {
      console.warn('[TradeTrace] 下载流程异常', error)
      showNotice(`下载失败：${error instanceof Error ? error.message : String(error)}`, false)
    } finally {
      setBusy(null)
    }
  }

  /** 第二步：用户确认后整体替换本机库 */
  async function confirmDownload() {
    setConfirming(false)
    if (!pending) return
    setBusy('download')
    try {
      const saved = await persist()
      if (!saved) {
        // 配置没保存成功就不替换；云端的字节只存在内存里，丢掉 pending 即可
        return
      }
      const result = await applyPull(saved, pending)
      if (result.ok && result.state) {
        actions.replaceState(result.state)
        const next = { ...saved, lastSyncAt: nowIso() }
        await saveSyncConfig(next)
        setConfig(next)
      }
      showNotice(result.message, result.ok)
    } catch (error) {
      console.warn('[TradeTrace] 覆盖流程异常', error)
      showNotice(`替换失败：${error instanceof Error ? error.message : String(error)}`, false)
    } finally {
      setPending(null)
      setBusy(null)
    }
  }

  function cancelDownload() {
    setConfirming(false)
    // 没有临时文件要清：云端字节随 pending 一起被丢弃
    setPending(null)
  }

  async function persistMarket(): Promise<MarketConfig | null> {
    if (!market) return null
    try {
      const baseUrl = validateMarketUrl(marketUrl)
      const next: MarketConfig = { ...market, baseUrl }
      await saveMarketConfig(next)
      setMarket(next)
      setMarketUrl(next.baseUrl)
      return next
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '地址不合法', false)
      return null
    }
  }

  async function testMarket() {
    const saved = await persistMarket()
    if (!saved) return
    setMarketBusy('test')
    const result = await testMarketConnection(saved.baseUrl)
    setMarketBusy(null)
    if (result.ok) {
      const reloaded = await loadMarketConfig()
      setMarket(reloaded)
    }
    showNotice(result.message, result.ok)
  }

  async function syncHoldingsNow() {
    if (!ready) {
      setHoldingsNotice({ text: '本机数据仍在加载，请稍候再同步', ok: false })
      return
    }
    setHoldingsBusy(true)
    try {
      const result = await holdingsSync.push(state, { force: true })
      const latest = await loadHoldingsSyncStatus()
      setHoldingsStatus(latest)
      setHoldingsNotice({ text: result.message, ok: result.ok })
    } catch (error) {
      console.warn('[TradeTrace] 持仓同步异常', error)
      setHoldingsNotice({
        text: `持仓同步失败：${error instanceof Error ? error.message : String(error)}`,
        ok: false,
      })
    } finally {
      setHoldingsBusy(false)
    }
  }

  async function refreshDictionary() {
    const saved = await persistMarket()
    if (!saved) return
    setMarketBusy('refresh')
    try {
      const dict = await loadStockDictionary({ force: true })
      setDictInfo(
        `股票 ${dict.stocks.length} 只，快照生成于 ${dict.generatedAt.slice(0, 10)}` +
          (dict.stale ? '（离线缓存，可能不是最新）' : ''),
      )
      showNotice('股票字典已刷新', true)
    } catch (error) {
      setDictInfo('')
      showNotice(error instanceof Error ? error.message : '刷新失败', false)
    } finally {
      setMarketBusy(null)
    }
  }

  if (!config) {
    return (
      <Screen>
        <TopBar title="应用设置" onBack={goBack} />
        <Loading />
      </Screen>
    )
  }

  return (
    <Screen scroll>
      <TopBar title="应用设置" subtitle="坚果云同步" onBack={goBack} />

      <Card style={styles.card}>
        <Text style={styles.cardTitle}>本设备</Text>
        <Text style={styles.deviceId}>{config.deviceId}</Text>
        <Text style={styles.hint}>
          把此 ID 填到另一台设备的「远程设备 ID」里，对方即可下载本机数据。
        </Text>
        <Text style={styles.hint}>云端文件：{remotePath(config.deviceId)}</Text>
      </Card>

      <Card style={styles.card}>
        <Text style={styles.cardTitle}>坚果云 WebDAV</Text>
        <Text style={styles.hint}>两端填写同一个坚果云账号，使用「安全设置」里生成的应用密码。</Text>
        <Field
          label="WebDAV 地址"
          value={url}
          onChangeText={setUrl}
          placeholder={DEFAULT_WEBDAV_URL}
          autoCapitalize="none"
        />
        <Field
          label="坚果云账号"
          value={username}
          onChangeText={setUsername}
          placeholder="注册邮箱或手机号"
          autoCapitalize="none"
        />
        <Field
          label="应用密码"
          value={password}
          onChangeText={setPassword}
          placeholder="安全设置中生成的应用密码"
          secure
          autoCapitalize="none"
        />
        <Field
          label="远程设备 ID"
          value={remoteDeviceId}
          onChangeText={setRemoteDeviceId}
          placeholder="例如：a3f2c8b1"
          autoCapitalize="none"
          maxLength={8}
        />
        <Button label="保存配置" variant="secondary" onPress={saveOnly} />
      </Card>

      {market ? (
        <Card style={styles.card}>
          <Text style={styles.cardTitle}>行情服务</Text>
          <Text style={styles.hint}>
            填电脑的局域网地址，例如 http://192.168.1.10:8000；手机与电脑需在同一 Wi-Fi。
          </Text>
          <Field
            label="服务地址"
            value={marketUrl}
            onChangeText={setMarketUrl}
            placeholder="http://192.168.1.10:8000"
            autoCapitalize="none"
          />
          <View style={styles.syncActions}>
            <View style={styles.syncButton}>
              <Button
                label={marketBusy === 'test' ? '测试中…' : '保存并测试连接'}
                onPress={testMarket}
                disabled={marketBusy !== null}
              />
            </View>
            <View style={styles.syncButton}>
              <Button
                label={marketBusy === 'refresh' ? '刷新中…' : '刷新股票字典'}
                variant="secondary"
                onPress={refreshDictionary}
                disabled={marketBusy !== null}
              />
            </View>
          </View>
          <Text style={styles.hint}>
            {market.lastHealthStatus === 'ok'
              ? `最近连通：${market.lastConnectedAt.slice(0, 19).replace('T', ' ')}`
              : '尚未连通'}
          </Text>
          {dictInfo ? <Text style={styles.hint}>{dictInfo}</Text> : null}
        </Card>
      ) : null}

      <Card style={styles.card}>
        <Text style={styles.cardTitle}>持仓同步</Text>
        <Text style={styles.hint}>
          把本机持仓快照推送给 quant 服务（用于交易计划与提醒），地址沿用上方「行情服务」。
        </Text>
        <View style={styles.syncActions}>
          <View style={styles.syncButton}>
            <Button
              label={holdingsBusy ? '同步中…' : '立即同步持仓'}
              onPress={syncHoldingsNow}
              disabled={holdingsBusy || !ready}
            />
          </View>
        </View>
        <Text style={styles.hint}>
          {holdingsStatus?.lastSuccessAt
            ? `最近成功同步：${holdingsStatus.lastSuccessAt.slice(0, 19).replace('T', ' ')}`
            : '尚未成功同步过'}
        </Text>
        {holdingsStatus?.lastAttemptAt ? (
          <Text style={styles.hint}>
            最近尝试：{holdingsStatus.lastAttemptAt.slice(0, 19).replace('T', ' ')}
          </Text>
        ) : null}
        {holdingsStatus?.lastError ? (
          <Text style={[styles.hint, styles.errorText]}>最近错误：{holdingsStatus.lastError}</Text>
        ) : null}
        {holdingsStatus?.lastDiagnostic ? (
          <Text style={styles.hint}>{holdingsStatus.lastDiagnostic}</Text>
        ) : null}
        {holdingsNotice ? (
          <Text
            style={[
              styles.notice,
              { color: holdingsNotice.ok ? colors.inkSecondary : colors.danger },
            ]}
          >
            {holdingsNotice.text}
          </Text>
        ) : null}
      </Card>

      <Card style={styles.card}>
        <Text style={styles.cardTitle}>同步</Text>
        <Text style={styles.hint}>
          {config.lastSyncAt ? `上次同步：${config.lastSyncAt.slice(0, 19).replace('T', ' ')}` : '尚未同步过'}
        </Text>
        <View style={styles.syncActions}>
          <View style={styles.syncButton}>
            <Button
              label={busy === 'upload' ? '上传中…' : '上传到云端'}
              onPress={upload}
              disabled={busy !== null || !ready}
            />
          </View>
          <View style={styles.syncButton}>
            <Button
              label={busy === 'download' ? '下载中…' : '下载云端数据'}
              variant="secondary"
              onPress={checkRemote}
              disabled={busy !== null || !ready || !remoteDeviceId.trim()}
            />
          </View>
        </View>
        {notice ? (
          <Text style={[styles.notice, { color: noticeOk ? colors.inkSecondary : colors.profit }]}>
            {notice}
          </Text>
        ) : null}
      </Card>

      <Card muted style={styles.card}>
        <Text style={styles.cardTitle}>说明</Text>
        <Text style={styles.steps}>
          1. 坚果云官网登录后，在「安全设置」生成应用密码{'\n'}
          2. A 端填写账号与应用密码后点击「上传到云端」{'\n'}
          3. B 端填写同一账号，并在「远程设备 ID」填入 A 端 ID{'\n'}
          4. B 端点击「下载云端数据」，比对版本后由你决定是否用云端覆盖本机——覆盖不可撤销{'\n'}
          5. 同步文件是完整的数据库（{remotePath('{设备ID}')}），仅含交易数据，不含账号与应用密码{'\n'}
          6. 两台设备都改过数据时，只能用一端的版本覆盖另一端，不再自动合并
        </Text>
      </Card>

      {/* 内部入口：截图识别在真机上出问题时，用它把「哪一步、什么错」原样拿出来 */}
      <Button
        label="OCR 诊断（内部）"
        variant="ghost"
        small
        onPress={() => router.push('/dev/ocr')}
        style={styles.diagnostic}
      />

      <ConfirmDialog
        visible={confirming}
        title="用云端数据覆盖本机"
        message={`${pendingDetail}\n\n覆盖后本机现有记录会被云端整库替换，无法撤销。`}
        confirmLabel="覆盖本机"
        onConfirm={confirmDownload}
        onCancel={cancelDownload}
      />
    </Screen>
  )
}

const styles = StyleSheet.create({
  card: { marginBottom: spacing.md },
  cardTitle: { ...typography.body, fontWeight: '600', color: colors.ink, marginBottom: spacing.sm },
  deviceId: {
    ...typography.number,
    fontSize: 22,
    fontWeight: '700',
    color: colors.accent,
    letterSpacing: 2,
  },
  hint: { ...typography.caption, color: colors.inkTertiary, marginTop: 4, lineHeight: 18 },
  errorText: { color: colors.danger },
  syncActions: { flexDirection: 'row', gap: spacing.sm, marginTop: spacing.md },
  syncButton: { flex: 1 },
  notice: { ...typography.caption, marginTop: spacing.md, lineHeight: 18 },
  steps: { ...typography.caption, color: colors.inkSecondary, lineHeight: 20 },
  diagnostic: { alignSelf: 'center', marginTop: spacing.sm },
})
