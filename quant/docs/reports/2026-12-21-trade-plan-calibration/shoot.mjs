/**
 * 13 号票（校准回写与校准状态呈现）页面取证。
 *
 * 生产构建（web/dist 由 FastAPI 托管）+ 隔离临时数据目录 + CDP 驱动真实 Chrome。
 * 跑法：backend 8150 + chrome 9350 后 `node shoot.mjs`。
 */
import { writeFileSync } from 'node:fs'
import { spawn } from 'node:child_process'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const PORT = 9350
const BASE = 'http://127.0.0.1:8150'
const OUT = 'F:/Project/TradeTrace/quant/docs/reports/2026-12-21-trade-plan-calibration'
const VIEWPORT = { width: 1440, height: 900 }

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

let chrome = null
try {
  await fetch(`http://127.0.0.1:${PORT}/json/version`)
} catch {
  chrome = spawn(
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
    [
      '--headless=new',
      '--disable-gpu',
      '--no-first-run',
      '--no-default-browser-check',
      `--remote-debugging-port=${PORT}`,
      `--user-data-dir=${join(tmpdir(), 'quant-cal-chrome-' + Date.now())}`,
      'about:blank',
    ],
    { stdio: 'ignore' }
  )
}

async function wsUrl() {
  for (let i = 0; i < 80; i += 1) {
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

async function evaluate(expression) {
  const res = await send('Runtime.evaluate', {
    expression: `(async () => { ${expression} })()`,
    returnByValue: true,
    awaitPromise: true,
  }, sessionId)
  if (res.exceptionDetails) throw new Error(JSON.stringify(res.exceptionDetails))
  return res.result.value
}

async function shot(name) {
  const { data } = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }, sessionId)
  writeFileSync(`${OUT}/${name}.png`, Buffer.from(data, 'base64'))
}

async function goto(path, wait = 2500) {
  await send('Page.navigate', { url: `${BASE}${path}` }, sessionId)
  await sleep(wait)
}

async function clickText(text, wait = 800) {
  const clicked = await evaluate(`
    const target = [...document.querySelectorAll('button')].find((b) => b.innerText.trim() === ${JSON.stringify(text)});
    if (!target) return false;
    target.click();
    await new Promise((r) => setTimeout(r, ${wait}));
    return true;
  `)
  if (!clicked) throw new Error(`按钮未找到：${text}`)
}

const report = {}

/* 1. 筛选页：方案校准标注 */
await goto('/screen?preset=trend')
const screeningState = await evaluate(`
  const main = document.querySelector('main');
  const badge = [...(main?.querySelectorAll('div, span') || [])]
    .map((el) => el.innerText?.trim())
    .find((text) => text === '未校准' || text === '已校准' || /^未通过回测验证/.test(text || ''));
  return {
    url: location.pathname + location.search,
    heading: document.querySelector('h1')?.innerText.trim(),
    calibrationBadge: badge || null,
    tabs: [...document.querySelectorAll('main > div button')].map((b) => b.innerText.trim()).slice(0, 5),
  };
`)
await shot('01-screening-uncalibrated')

const presetBadges = {}
for (const preset of ['trend', 'oversold', 'volume', 'value', 'ma_touch']) {
  await goto(`/screen?preset=${preset}`, 1600)
  presetBadges[preset] = await evaluate(`
    const main = document.querySelector('main');
    const badge = [...(main?.querySelectorAll('div, span') || [])]
      .map((el) => el.innerText?.trim())
      .find((text) => text === '未校准' || text === '已校准' || /^未通过回测验证/.test(text || ''));
    return badge || null;
  `)
}
report.screening = { ...screeningState, presetBadges }

/* 2. 建计划弹窗：模板阈值未校准标注 */
await goto('/stocks/sh.601398')
await clickText('加入计划', 1100)
report.addPlanDialog = await evaluate(`
  const dialog = document.querySelector('[role="dialog"]');
  const templateButtons = [...(dialog?.querySelectorAll('button') || [])]
    .map((b) => b.innerText.replace(/\\s+/g, ' ').trim())
    .filter((text) => /趋势突破|均线到线回踩|超跌反弹|网格/.test(text) && !text.startsWith('预检') && !text.startsWith('创建') && !text.startsWith('取消'));
  return {
    open: Boolean(dialog),
    title: dialog?.querySelector('h2')?.innerText.trim(),
    templateButtons,
    uncalibratedCount: templateButtons.filter((text) => text.includes('阈值未校准')).length,
  };
`)
await shot('02-add-plan-template-uncalibrated')

report.errors = errors
writeFileSync(`${OUT}/measurements.json`, JSON.stringify(report, null, 2))
console.log(JSON.stringify(report, null, 2))
ws.close()
chrome?.kill()
