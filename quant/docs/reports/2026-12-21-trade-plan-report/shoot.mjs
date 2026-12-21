/**
 * 10 号票（日报整合）页面取证：CDP 驱动真实 Chrome 对生产构建截图并记录 DOM 读数。
 *
 * 前置：先跑 seed.py 造隔离数据，再以 QUANT_CONFIG=%TEMP%/quant-trade-plan-report/config.toml
 * 启动后端（端口 8141），并启动带 --remote-debugging-port=9341 的 Chrome。
 */
import { writeFileSync } from 'node:fs'

const PORT = 9341
const BASE = 'http://127.0.0.1:8141'
const OUT = 'F:/Project/TradeTrace/quant/docs/reports/2026-12-21-trade-plan-report'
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
    errors.push(data.params.exceptionDetails.text)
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

function businessDays(count, start = '2026-01-05') {
  const day = new Date(`${start}T00:00:00Z`)
  const days = []
  while (days.length < count) {
    const dow = day.getUTCDay()
    if (dow !== 0 && dow !== 6) days.push(day.toISOString().slice(0, 10))
    day.setUTCDate(day.getUTCDate() + 1)
  }
  return days
}

async function capture(path, name) {
  await goto(path)
  const dom = await evaluate(`
    return {
      path: location.pathname,
      heading: document.querySelector('h1')?.innerText.trim(),
      text: (document.querySelector('main')?.innerText || '').replace(/\\s+/g, ' ').trim(),
    };
  `)
  await shotFull(name)
  return dom
}

const days = businessDays(30)
const report = {}
report.fresh = await capture(`/reports/${days[21]}`, '01-report-fresh-plan-alerts-and-holdings')
report.unsynced = await capture(`/reports/${days[5]}`, '02-report-holding-unsynced')
report.stale = await capture(`/reports/${days[23]}`, '03-report-holding-stale')
report.list = await capture('/reports', '04-report-list')
report.errors = errors
writeFileSync(`${OUT}/measurements.json`, JSON.stringify(report, null, 2))
console.log(JSON.stringify(report, null, 2))
ws.close()
