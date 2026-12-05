/**
 * 10 号票 · 截图骨架态：导航后不等接口返回立即截帧（CDP，无第三方依赖）。
 *
 * 跑法：先起验收服务（见 README），chrome 以 --remote-debugging-port=9335 起头，
 *   node shoot-skeleton.mjs
 */
import { writeFileSync } from 'node:fs'

const CDP_PORT = 9335
const BASE = 'http://127.0.0.1:8123'
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function wsUrl() {
  for (let i = 0; i < 60; i += 1) {
    try {
      const res = await fetch(`http://127.0.0.1:${CDP_PORT}/json/version`)
      return (await res.json()).webSocketDebuggerUrl
    } catch {
      await sleep(250)
    }
  }
  throw new Error('chrome CDP 不可达')
}

const pages = await (await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`)).json()
const page = pages.find((t) => t.type === 'page')
if (!page) throw new Error('没有可用的页面目标')
const ws = page.webSocketDebuggerUrl
const WebSocket = globalThis.WebSocket

let id = 0
const pending = new Map()
const socket = new WebSocket(ws)
socket.onmessage = (event) => {
  const msg = JSON.parse(event.data)
  if (msg.id && pending.has(msg.id)) {
    pending.get(msg.id)(msg)
    pending.delete(msg.id)
  }
}
await new Promise((resolve) => (socket.onopen = resolve))

function send(method, params = {}) {
  return new Promise((resolve) => {
    id += 1
    pending.set(id, resolve)
    socket.send(JSON.stringify({ id, method, params }))
  })
}

await send('Page.enable')
await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false })
await send('Page.navigate', { url: `${BASE}/industry` })
// 不等 load 完成抖 120ms 抓骨架；fetch 未返回，skeleton 态应可见
await sleep(120)
const shot = await send('Page.captureScreenshot', { format: 'png' })
if (!shot.result) {
  console.error('captureScreenshot failed:', JSON.stringify(shot))
  process.exit(1)
}
writeFileSync('F:/Project/TradeTrace/quant/docs/reports/2026-12-05-industry-acceptance/07-loading-skeleton.png', Buffer.from(shot.result.data, 'base64'))
console.log('skeleton saved')
process.exit(0)
