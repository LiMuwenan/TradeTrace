/**
 * 07 号票（持仓对账：快照匹配入场、收口与计划页对照）的页面取证。
 *
 * 用 CDP 驱动真实 Chrome，对生产构建（`web/dist` 由后端托管）截图并记录 DOM/API 读数。
 * 隔离临时 meta.db；fresh 与 stale 两种快照时点分两次运行（中间重置 meta.db 并重启后端）。
 *
 * 跑法：node shoot.mjs fresh | stale
 */
import { writeFileSync } from 'node:fs'

const PORT = 9334
const BASE = 'http://127.0.0.1:8138'
const OUT = 'F:/Project/TradeTrace/quant/docs/reports/2026-12-21-trade-plan-holdings'
const MODE = process.argv[2] || 'fresh'
const VIEWPORT = { width: 1440, height: 900 }

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function wsUrl() {
  for (let i = 0; i < 60; i += 1) {
    try {
      const res = await fetch(`http://127.0.0.1:${PORT}/json/version`)
      return (await res.json()).webSocketDebuggerUrl
    } catch {
      await sleep(250)
    }
  }
  throw new Error('chrome 没起来')
}

const ws = new WebSocket(await wsUrl())
await new Promise((resolve, reject) => {
  ws.onopen = resolve
  ws.onerror = reject
})

let seq = 0
const pending = new Map()
const errors = []
ws.onmessage = (msg) => {
  const data = JSON.parse(msg.data)
  if (data.id && pending.has(data.id)) {
    const { resolve, reject } = pending.get(data.id)
    pending.delete(data.id)
    if (data.error) reject(new Error(JSON.stringify(data.error)))
    else resolve(data.result)
    return
  }
  if (data.method === 'Runtime.exceptionThrown') {
    errors.push(data.params.exceptionDetails.text + ' ' + (data.params.exceptionDetails.exception?.description || ''))
  }
}

function send(method, params = {}, sessionId) {
  seq += 1
  const id = seq
  const payload = { id, method, params }
  if (sessionId) payload.sessionId = sessionId
  ws.send(JSON.stringify(payload))
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }))
}

const { targetId } = await send('Target.createTarget', { url: 'about:blank' })
const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true })
await send('Page.enable', {}, sessionId)
await send('Runtime.enable', {}, sessionId)
await send('Network.enable', {}, sessionId)
await send('Network.setCacheDisabled', { cacheDisabled: true }, sessionId)
await send('Emulation.setDeviceMetricsOverride', { ...VIEWPORT, deviceScaleFactor: 1, mobile: false }, sessionId)

async function viewport(width, height = 900) {
  await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false }, sessionId)
}

async function evaluate(expression) {
  const res = await send('Runtime.evaluate', {
    expression: `(async () => { ${expression} })()`,
    returnByValue: true,
    awaitPromise: true,
  }, sessionId)
  if (res.exceptionDetails) throw new Error(JSON.stringify(res.exceptionDetails))
  return res.result.value
}

async function shotFull(name) {
  const metrics = await send('Page.getLayoutMetrics', {}, sessionId)
  const size = metrics.cssContentSize
  const { data } = await send('Page.captureScreenshot', {
    format: 'png',
    captureBeyondViewport: true,
    clip: { x: 0, y: 0, width: Math.ceil(size.width), height: Math.ceil(size.height), scale: 1 },
  }, sessionId)
  writeFileSync(`${OUT}/${name}.png`, Buffer.from(data, 'base64'))
}

async function goto(path, wait = 2200) {
  await send('Page.navigate', { url: `${BASE}${path}` }, sessionId)
  await sleep(wait)
}

async function api(path, options = {}) {
  const res = await fetch(`${BASE}/api/v1${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  })
  const body = await res.json()
  if (!res.ok || body.code !== 0) throw new Error(`${path}: ${body.message}`)
  return body.data
}

function utcText(moment) {
  return moment.toISOString().replace(/\.\d{3}Z$/, 'Z')
}

function holding({
  accountId = 'acc-1',
  accountName = '浙商证券',
  code = '600519',
  name = '贵州茅台',
  shares = 100,
  avgCost = 1520.3456,
  cycleCost = -152034.56,
  cycleStartDate = '2026-12-21',
}) {
  return { accountId, accountName, code, name, shares, avgCost, cycleCost, cycleStartDate }
}

async function pushSnapshot(rows, snapshotId, generatedAt, revision = 1) {
  const data = await api('/holdings/snapshot', {
    method: 'POST',
    body: JSON.stringify({
      schemaVersion: 1,
      snapshotId,
      generatedAt: utcText(generatedAt),
      dataRevision: revision,
      holdings: rows,
    }),
  })
  if (data.outcome !== 'accepted') throw new Error(`${snapshotId} outcome=${data.outcome}`)
  return data
}

async function createPlan(code, template = 'trend_breakout') {
  return api('/plans', {
    method: 'POST',
    body: JSON.stringify({ code, template, params: {} }),
  })
}

async function capturePlan(planId, name) {
  await viewport(1440, 1080)
  await goto(`/plans/${planId}`)
  const apiDetail = await api(`/plans/${planId}`)
  const dom = await evaluate(`
    const main = document.querySelector('main');
    const cards = [...document.querySelectorAll('main > div > div')].map((el) => el.innerText.replace(/\\s+/g, ' ').trim());
    return {
      url: location.pathname,
      heading: document.querySelector('h1')?.innerText.trim(),
      main: main?.innerText.replace(/\\s+/g, ' ').trim(),
    };
  `)
  await shotFull(name)
  return {
    id: planId,
    status: apiDetail.status,
    statusReason: apiDetail.statusReason,
    entryDate: apiDetail.entryDate,
    entrySource: apiDetail.entrySource,
    wasHeld: apiDetail.wasHeld,
    hints: apiDetail.hints,
    holdings: apiDetail.holdings,
    events: apiDetail.events.map((e) => ({ type: e.type, tradeDate: e.tradeDate, payload: e.payload, pushedAt: e.pushedAt })),
    dom,
  }
}

const report = { mode: MODE, steps: {} }

if (MODE === 'fresh') {
  const now = new Date()

  // 1. 从未同步持仓：待入场计划详情
  const planA = await createPlan('sh.600519')
  report.steps.unsynced = await capturePlan(planA.id, '01-holdings-unsynced')

  // 2. 同步快照（跨账户合并）：计划仍待入场，展示持仓对照与「请确认是否已入场」
  await pushSnapshot(
    [
      holding({ accountId: 'acc-a', accountName: 'A 证券', name: '茅台A', shares: 100, avgCost: 10, cycleCost: -1000, cycleStartDate: '2026-12-20' }),
      holding({ accountId: 'acc-b', accountName: 'B 证券', name: '茅台B', shares: 300, avgCost: 4, cycleCost: 200, cycleStartDate: '2026-12-20' }),
    ],
    'snap-1',
    new Date(now.getTime() + 1000),
  )
  report.steps.normalPending = await capturePlan(planA.id, '02-holdings-normal-pending')

  // 3. 新计划建计划时未持有 → 新快照出现且 cycleStartDate 不早于建档日 → 自动匹配入场
  const planB = await createPlan('sh.600036')
  await pushSnapshot(
    [
      holding({ accountId: 'acc-a', accountName: 'A 证券', name: '茅台A', shares: 100, avgCost: 10, cycleCost: -1000, cycleStartDate: '2026-12-20' }),
      holding({ accountId: 'acc-b', accountName: 'B 证券', name: '茅台B', shares: 300, avgCost: 4, cycleCost: 200, cycleStartDate: '2026-12-20' }),
      holding({ accountId: 'acc-a', accountName: 'A 证券', code: '600036', name: '招商银行', shares: 200, avgCost: 36.5, cycleCost: -7300, cycleStartDate: '2026-12-21' }),
    ],
    'snap-2',
    new Date(now.getTime() + 2000),
  )
  report.steps.autoEntry = await capturePlan(planB.id, '03-auto-entry-holding')

  // 4. 快照里代码消失：snapshot 来源波段计划自动收口（只记事件，不推送）
  await pushSnapshot(
    [
      holding({ accountId: 'acc-a', accountName: 'A 证券', name: '茅台A', shares: 100, avgCost: 10, cycleCost: -1000, cycleStartDate: '2026-12-20' }),
      holding({ accountId: 'acc-b', accountName: 'B 证券', name: '茅台B', shares: 300, avgCost: 4, cycleCost: 200, cycleStartDate: '2026-12-20' }),
    ],
    'snap-3',
    new Date(now.getTime() + 3000),
  )
  report.steps.autoExitSnapshot = await capturePlan(planB.id, '04-auto-exit-snapshot')

  // 5. 新周期收口：旧计划手动入场后，快照 cycleStartDate 晚于入场日 → 旧计划离场 newCycle
  await api(`/plans/${planA.id}/entry/confirm`, {
    method: 'POST',
    body: JSON.stringify({ entryDate: '2026-12-20' }),
  })
  await pushSnapshot(
    [
      holding({ accountId: 'acc-a', accountName: 'A 证券', name: '茅台A', shares: 100, avgCost: 10, cycleCost: -1000, cycleStartDate: '2026-12-21' }),
      holding({ accountId: 'acc-b', accountName: 'B 证券', name: '茅台B', shares: 300, avgCost: 4, cycleCost: 200, cycleStartDate: '2026-12-21' }),
    ],
    'snap-4',
    new Date(now.getTime() + 4000),
  )
  report.steps.autoExitNewCycle = await capturePlan(planA.id, '05-auto-exit-new-cycle')

  // 6. 手动来源计划不因快照缺失自动收口，只提示手动确认离场
  const planC = await createPlan('sz.000001')
  await api(`/plans/${planC.id}/entry/confirm`, {
    method: 'POST',
    body: JSON.stringify({ entryDate: '2026-12-21' }),
  })
  await pushSnapshot(
    [
      holding({ accountId: 'acc-a', accountName: 'A 证券', name: '茅台A', shares: 100, avgCost: 10, cycleCost: -1000, cycleStartDate: '2026-12-21' }),
      holding({ accountId: 'acc-b', accountName: 'B 证券', name: '茅台B', shares: 300, avgCost: 4, cycleCost: 200, cycleStartDate: '2026-12-21' }),
    ],
    'snap-5',
    new Date(now.getTime() + 5000),
  )
  report.steps.manualHoldingMissing = await capturePlan(planC.id, '06-manual-holding-missing')

  // 7. 手动确认离场优先于快照：快照仍显示持有时只提示差异，不回退状态
  const planD = await createPlan('sz.000002')
  await api(`/plans/${planD.id}/entry/confirm`, {
    method: 'POST',
    body: JSON.stringify({ entryDate: '2026-12-21' }),
  })
  await api(`/plans/${planD.id}/exit/confirm`, { method: 'POST' })
  await pushSnapshot(
    [
      holding({ accountId: 'acc-a', accountName: 'A 证券', name: '茅台A', shares: 100, avgCost: 10, cycleCost: -1000, cycleStartDate: '2026-12-21' }),
      holding({ accountId: 'acc-b', accountName: 'B 证券', name: '茅台B', shares: 300, avgCost: 4, cycleCost: 200, cycleStartDate: '2026-12-21' }),
      holding({ accountId: 'acc-a', accountName: 'A 证券', code: '000002', name: '万科A', shares: 100, avgCost: 9.8, cycleCost: -980, cycleStartDate: '2026-12-21' }),
    ],
    'snap-6',
    new Date(now.getTime() + 6000),
  )
  report.steps.manualExitDiscrepancy = await capturePlan(planD.id, '07-manual-exit-discrepancy')
} else {
  const now = new Date()
  const planE = await createPlan('sh.600519')
  await pushSnapshot(
    [
      holding({ accountId: 'acc-a', accountName: 'A 证券', code: '600519', name: '贵州茅台', shares: 100, avgCost: 1450.25, cycleCost: -145025, cycleStartDate: '2026-12-10' }),
    ],
    'snap-old',
    new Date(now.getTime() - 8 * 24 * 3600 * 1000),
  )
  report.steps.stale = await capturePlan(planE.id, '08-holdings-stale')
}

report.errors = errors
writeFileSync(`${OUT}/measurements-${MODE}.json`, JSON.stringify(report, null, 2))
console.log(JSON.stringify(report, null, 2))
ws.close()
