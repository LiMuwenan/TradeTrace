/**
 * 05 号票（交易计划 Web 页面与「加入计划」入口）的页面取证。
 *
 * 用 CDP 驱动真实 Chrome，对生产构建（`web/dist` 由后端托管）截图并记录 DOM 读数。
 * 前端没有自动测试基建（spec 明写「前端不做自动测试」），这一层就是验收。
 *
 * 跑法（先起作用隔离的临时数据目录 + 后端 8137 + chrome 9334）：
 *   chrome --headless=new --remote-debugging-port=9334 --user-data-dir=<临时目录> about:blank
 *   node shoot.mjs
 */
import { writeFileSync } from 'node:fs'

const PORT = 9334
const BASE = 'http://127.0.0.1:8137'
const OUT = 'F:/Project/TradeTrace/quant/docs/reports/2026-12-21-trade-plan-web'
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

async function shot(name) {
  const { data } = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }, sessionId)
  writeFileSync(`${OUT}/${name}.png`, Buffer.from(data, 'base64'))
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

async function goto(path, wait = 2400) {
  await send('Page.navigate', { url: `${BASE}${path}` }, sessionId)
  await sleep(wait)
}

async function clickText(text, wait = 500) {
  const clicked = await evaluate(`
    const target = [...document.querySelectorAll('button')].find((b) => b.innerText.trim() === ${JSON.stringify(text)});
    if (!target) return false;
    target.click();
    await new Promise((r) => setTimeout(r, ${wait}));
    return true;
  `)
  if (!clicked) throw new Error(`按钮未找到：${text}`)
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

const report = {}

/* 1. 空态：尚无交易计划 */
await goto('/plans')
report.empty = await evaluate(`
  return {
    url: location.pathname,
    heading: document.querySelector('h1')?.innerText.trim(),
    body: document.querySelector('main')?.innerText.replace(/\\s+/g, ' ').trim(),
  };
`)
await shot('01-plans-empty')

/* 2. 个股详情页的「加入计划」入口 */
await goto('/stocks/sh.601398')
report.stockEntry = await evaluate(`
  const btn = [...document.querySelectorAll('button')].find((b) => b.innerText.trim() === '加入计划');
  return {
    url: location.pathname,
    title: document.querySelector('h1')?.innerText.trim(),
    button: btn ? { text: btn.innerText.trim(), disabled: btn.disabled } : null,
  };
`)
await shot('02-stock-entry-add-plan')

/* 3. 建计划弹窗：模板、校准标注、默认参数 */
await clickText('加入计划', 900)
report.dialog = await evaluate(`
  const dialog = document.querySelector('[role="dialog"]');
  const labels = [...dialog.querySelectorAll('button')].map((b) => b.innerText.replace(/\\s+/g, ' ').trim()).filter((t) => t && !t.startsWith('预检') && !t.startsWith('创建') && !t.startsWith('取消'));
  const templates = [...dialog.querySelectorAll('button')].filter((b) => /未校准|已校准|未通过/.test(b.innerText)).map((b) => b.innerText.replace(/\\s+/g, ' ').trim());
  return {
    open: Boolean(dialog),
    title: dialog?.querySelector('h2')?.innerText.trim(),
    templates,
    fields: [...dialog.querySelectorAll('label')].map((l) => l.innerText.replace(/\\s+/g, ' ').trim()),
    firstTemplateButtons: labels.slice(0, 3),
  };
`)
await shot('03-add-plan-dialog')

/* 4. 预检参数 */
await clickText('预检参数', 1000)
report.preview = await evaluate(`
  const dialog = document.querySelector('[role="dialog"]');
  const text = dialog?.innerText.replace(/\\s+/g, ' ').trim();
  const okPanel = dialog?.querySelector('.border-success');
  okPanel?.scrollIntoView({ block: 'center' });
  await new Promise((r) => setTimeout(r, 400));
  return {
    text,
    ok: Boolean(okPanel),
  };
`)
await shot('04-add-plan-preview')

/* 5. 提交创建 → 自动进入计划详情（待入场） */
await clickText('创建计划', 1800)
const created = await evaluate(`
  return {
    url: location.pathname,
    heading: document.querySelector('h1')?.innerText.trim(),
    badges: [...document.querySelectorAll('main span, main div')].map((el) => el.innerText).filter((t) => t === '待入场').length > 0,
    main: document.querySelector('main')?.innerText.replace(/\\s+/g, ' ').trim(),
  };
`)
const plan1Id = Number(created.url.split('/').pop())
report.createdPending = { ...created, planId: plan1Id }
await viewport(1440, 1020)
await shotFull('05-plan-detail-pending')

/* 6. 手动确认入场：日期选择弹窗 */
await clickText('已入场', 600)
report.entryDialog = await evaluate(`
  const dialog = document.querySelector('[role="dialog"]');
  const input = dialog?.querySelector('input[type="date"]');
  return {
    open: Boolean(dialog),
    title: dialog?.querySelector('h2')?.innerText.trim(),
    dateType: input?.type || null,
    defaultValue: input?.value || null,
    text: dialog?.innerText.replace(/\\s+/g, ' ').trim(),
  };
`)
await viewport(1440, 900)
await shot('06-entry-date-dialog')

/* 7. 确认入场 → 持有中详情与事件历史 */
await clickText('确认入场', 1600)
report.holdingDetail = await evaluate(`
  return {
    url: location.pathname,
    statusBadges: [...document.querySelectorAll('main div')].map((el) => el.innerText).filter((t) => t === '持有中').length > 0,
    buttons: [...document.querySelectorAll('main button')].map((b) => b.innerText.replace(/\\s+/g, ' ').trim()),
    main: document.querySelector('main')?.innerText.replace(/\\s+/g, ' ').trim(),
  };
`)
await viewport(1440, 1020)
await shotFull('07-plan-detail-holding')

/* 8. 用接口补齐其余三种状态，验证列表与筛选 */
const plan2 = await api('/plans', { method: 'POST', body: JSON.stringify({ code: 'sh.600015', template: 'trend_breakout', params: {} }) })
const plan3 = await api('/plans', { method: 'POST', body: JSON.stringify({ code: 'sh.688475', template: 'oversold_rebound', params: {} }) })
await api(`/plans/${plan3.id}/entry/confirm`, { method: 'POST', body: JSON.stringify({ entryDate: '2026-06-10' }) })
await api(`/plans/${plan3.id}/exit/confirm`, { method: 'POST' })
const plan4 = await api('/plans', { method: 'POST', body: JSON.stringify({ code: 'sh.600036', template: 'ma_pullback', params: {} }) })
await api(`/plans/${plan4.id}/cancel`, { method: 'POST' })

await viewport(1440, 900)
await goto('/plans')
report.list = await evaluate(`
  return {
    url: location.pathname + location.search,
    subtitle: document.querySelector('h1 + p')?.innerText.replace(/\\s+/g, ' ').trim(),
    tabs: [...document.querySelectorAll('main > div button')].map((b) => b.innerText.trim()).slice(0, 5),
    headers: [...document.querySelectorAll('thead th')].map((th) => th.innerText.trim()).filter(Boolean),
    rows: [...document.querySelectorAll('tbody tr')].map((tr) => [...tr.querySelectorAll('td')].map((td) => td.innerText.replace(/\\s+/g, ' ').trim())),
  };
`)
await shot('08-plans-list')

/* 9. 按状态筛选：持有中 */
await evaluate(`
  const tab = [...document.querySelectorAll('main button')].find((b) => b.innerText.trim() === '持有中');
  tab?.click();
  await new Promise((r) => setTimeout(r, 900));
`)
report.listHolding = await evaluate(`
  return {
    url: location.pathname + location.search,
    subtitle: document.querySelector('h1 + p')?.innerText.replace(/\\s+/g, ' ').trim(),
    rows: [...document.querySelectorAll('tbody tr')].map((tr) => [...tr.querySelectorAll('td')].map((td) => td.innerText.replace(/\\s+/g, ' ').trim())),
  };
`)
await shot('09-plans-list-holding')

/* 10. 已有计划提示：个股详情入口置灰 */
await goto('/stocks/sh.600015')
report.stockHasPlan = await evaluate(`
  const btn = [...document.querySelectorAll('button')].find((b) => b.innerText.trim() === '已有计划');
  return {
    url: location.pathname,
    title: document.querySelector('h1')?.innerText.trim(),
    button: btn ? { text: btn.innerText.trim(), disabled: btn.disabled, title: btn.title } : null,
  };
`)
await shot('10-stock-entry-has-plan')

/* 11. 自选条目入口：控制台自选列表里的「已有计划」 */
await goto('/dashboard#watchlist', 2600)
await evaluate(`
  document.getElementById('watchlist')?.scrollIntoView({ block: 'center' });
  await new Promise((r) => setTimeout(r, 400));
`)
report.watchlistEntry = await evaluate(`
  return [...document.querySelectorAll('#watchlist .grid')].slice(1).map((row) => row.innerText.replace(/\\s+/g, ' ').trim())
    .filter((text) => text.includes('sh.600015') || text.includes('sh.601398'));
`)
await shot('11-dashboard-watchlist-has-plan')

/* 12. 错误态：不存在的计划 */
await goto('/plans/99999')
report.notFound = await evaluate(`
  return { url: location.pathname, main: document.querySelector('main')?.innerText.replace(/\\s+/g, ' ').trim() };
`)
await shot('12-plan-detail-error')

/* 13. 已离场详情与事件历史 */
await goto(`/plans/${plan3.id}`)
report.exitedDetail = await evaluate(`
  return {
    url: location.pathname,
    main: document.querySelector('main')?.innerText.replace(/\\s+/g, ' ').trim(),
  };
`)
await viewport(1440, 1020)
await shotFull('13-plan-detail-exited')

/* 14. 详情页「加入自选」按钮直接调用现有接口 */
await goto(`/plans/${plan4.id}`)
const beforeAdd = await evaluate(`
  return [...document.querySelectorAll('main button')].map((b) => ({ text: b.innerText.trim(), disabled: b.disabled }));
`)
await evaluate(`
  const btn = [...document.querySelectorAll('main button')].find((b) => b.innerText.trim() === '加入自选');
  btn?.click();
  await new Promise((r) => setTimeout(r, 900));
`)
report.addWatchlist = {
  before: beforeAdd,
  after: await evaluate(`
    return {
      buttons: [...document.querySelectorAll('main button')].map((b) => ({ text: b.innerText.trim(), disabled: b.disabled })),
      main: document.querySelector('main')?.innerText.replace(/\\s+/g, ' ').trim(),
    };
  `),
  watchlistHasCode: (await api('/watchlist')).items.some((item) => item.code === 'sh.600036'),
}
await viewport(1440, 900)
await shot('14-plan-detail-add-watchlist')

report.errors = errors
writeFileSync(`${OUT}/measurements.json`, JSON.stringify(report, null, 2))
console.log(JSON.stringify(report, null, 2))
ws.close()
