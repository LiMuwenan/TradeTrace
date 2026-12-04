/**
 * 原型取证脚本：用 CDP 驱动一个真实 Chrome，量行高/溢出、点交互、逐态截图。
 *
 * 为什么要这一步：AGENTS 与 expert 规则都要求「可运行产物必须真跑一次」。
 * 静态看一眼不算——31 行到底能不能一屏、下钻后列宽会不会抖、排序会不会把
 * 样本不足的行翻到最前，这些只能量出来。
 *
 * 跑法（先起 chrome，再跑脚本）：
 *   "/c/Program Files/Google/Chrome/Application/chrome.exe" --headless=new \
 *     --remote-debugging-port=9333 --user-data-dir=<临时目录> --hide-scrollbars about:blank
 *   node shoot.mjs
 */
import { writeFileSync } from 'node:fs'

const PORT = 9333
const PAGE_URL = 'file:///F:/Project/TradeTrace/.scratch/industry/prototype/temperature.html'
const OUT = 'F:/Project/TradeTrace/.scratch/industry/prototype'
const VIEWPORT = { width: 1440, height: 900 }

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function wsUrl() {
  for (let i = 0; i < 40; i += 1) {
    try {
      const res = await fetch(`http://127.0.0.1:${PORT}/json/version`)
      const json = await res.json()
      return json.webSocketDebuggerUrl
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
const events = []
ws.onmessage = (msg) => {
  const data = JSON.parse(msg.data)
  if (data.id && pending.has(data.id)) {
    const { resolve, reject } = pending.get(data.id)
    pending.delete(data.id)
    if (data.error) reject(new Error(JSON.stringify(data.error)))
    else resolve(data.result)
    return
  }
  if (data.method) events.push(data)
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
await send('Log.enable', {}, sessionId)
await send('Emulation.setDeviceMetricsOverride', {
  width: VIEWPORT.width,
  height: VIEWPORT.height,
  deviceScaleFactor: 1,
  mobile: false,
}, sessionId)

await send('Page.navigate', { url: PAGE_URL }, sessionId)
await sleep(900)

async function evaluate(expression) {
  const res = await send('Runtime.evaluate', {
    expression: `(() => { ${expression} })()`,
    returnByValue: true,
    awaitPromise: true,
  }, sessionId)
  if (res.exceptionDetails) throw new Error(JSON.stringify(res.exceptionDetails))
  return res.result.value
}

async function shot(name) {
  const { data } = await send('Page.captureScreenshot', { format: 'png' }, sessionId)
  writeFileSync(`${OUT}/${name}.png`, Buffer.from(data, 'base64'))
}

const measure = `
  const sc = document.querySelector('.table-scroll');
  const foot = document.querySelector('.foot-note');
  const ths = [...document.querySelectorAll('thead th')].map((t) => Math.round(t.getBoundingClientRect().width));
  return {
    hashes: location.hash,
    title: document.querySelector('.page-head h1')?.innerText,
    rows: document.querySelectorAll('tbody tr.row').length,
    tableScroll: { scrollHeight: sc.scrollHeight, clientHeight: sc.clientHeight, overflow: sc.scrollHeight - sc.clientHeight },
    doc: { scrollHeight: document.documentElement.scrollHeight, viewport: innerHeight, overflowX: document.documentElement.scrollWidth - innerWidth },
    footerInView: foot ? foot.getBoundingClientRect().bottom <= innerHeight : null,
    colWidths: ths,
    firstRow: [...document.querySelectorAll('tbody tr.row')][0]?.innerText.replace(/\\s+/g, ' ').trim(),
    lastRow: [...document.querySelectorAll('tbody tr.row')].at(-1)?.innerText.replace(/\\s+/g, ' ').trim(),
  };
`

const report = {}

report.main = await evaluate(measure)
await shot('check-01-main')

/* 交互 1：按 20 日排序 */
await evaluate(`
  document.querySelector('[data-sort="20d"]').click();
  return null;
`)
await sleep(150)
report.sort20 = await evaluate(`${measure}`)
await shot('check-02-sort-20d')

/* 交互 2：下钻 电子 */
await evaluate(`
  location.hash = '#/industry/801080';
  return null;
`)
await sleep(250)
report.drill = await evaluate(measure)
report.drillNames = await evaluate(`
  return [...document.querySelectorAll('tbody tr.row .nm')].map((n) => n.innerText);
`)
await shot('check-03-drill-electron')

/* 交互 3：社会服务（含真实「样本不足 2 只」的体育Ⅱ），按当日升序 -> 样本不足必须仍在末尾 */
await evaluate(`location.hash = '#/industry/801210'; return null;`)
await sleep(200)
report.social = await evaluate(measure)
report.socialSortedDesc = await evaluate(`
  return [...document.querySelectorAll('tbody tr.row')].map((r) => r.innerText.replace(/\\s+/g, ' ').trim().slice(0, 16));
`)
await shot('check-03b-drill-social-desc')

await evaluate(`document.querySelector('[data-sort="1d"]').click(); return null;`)
await sleep(200)
report.drillAsc = await evaluate(measure)
report.drillAscOrder = await evaluate(`
  const rows = [...document.querySelectorAll('tbody tr.row')];
  return {
    order: rows.map((r) => r.innerText.replace(/\\s+/g, ' ').trim().slice(0, 16)),
    lastIsInsufficient: /样本不足/.test(rows.at(-1).innerText),
    firstValue: rows[0].innerText.replace(/\\s+/g, ' ').trim().slice(0, 16),
  };
`)
report.socialInsufficient = await evaluate(`
  const hit = [...document.querySelectorAll('tbody tr.row')].find((r) => r.innerText.includes('体育'));
  return hit ? { text: hit.innerText.replace(/\\s+/g, ' ').trim(), naCells: hit.querySelectorAll('.cell-na').length } : null;
`)
await shot('check-04-drill-asc-insufficient-last')

/* 交互 5：说明抽屉（回到一级） */
await evaluate(`location.hash = '#/industry'; return null;`)
await sleep(200)
await evaluate(`document.getElementById('drawerBtn').click(); return null;`)
await sleep(350)
report.drawerOpened = await evaluate(`return document.getElementById('drawer').classList.contains('open');`)
await shot('check-06-drawer')
await evaluate(`document.getElementById('drawerClose').click(); return null;`)

/* 交互 6：状态矩阵四态 */
for (const [state, file] of [
  ['empty', 'check-07-empty'],
  ['noquote', 'check-08-noquote'],
  ['error', 'check-09-error'],
  ['loading', 'check-10-loading'],
]) {
  await evaluate(`
    document.querySelector('[data-state="${state}"]').click();
    return null;
  `)
  await sleep(200)
  report[`state_${state}`] = await evaluate(`
    return {
      heading: document.querySelector('.state-card h2')?.innerText || null,
      errorBar: Boolean(document.querySelector('.error-bar')),
      rows: document.querySelectorAll('tbody tr.row').length,
      sub: document.querySelector('.page-sub')?.innerText.replace(/\\s+/g, ' ').trim() || null,
    };
  `)
  await shot(file)
}
await evaluate(`document.querySelector('[data-state="ok"]').click(); return null;`)

/* 无效路由：三级 / 乱码应回落一级 */
await evaluate(`location.hash = '#/industry/801080-1'; return null;`)
await sleep(250)
report.badRoute = await evaluate(`
  return { hash: location.hash, title: document.querySelector('.page-head h1')?.innerText, rows: document.querySelectorAll('tbody tr.row').length };
`)

/* 运行期异常与资源错误 */
report.errors = events
  .filter((e) => e.method === 'Runtime.exceptionThrown' || (e.method === 'Log.entryAdded' && e.params.entry.level === 'error'))
  .map((e) => (e.method === 'Runtime.exceptionThrown'
    ? e.params.exceptionDetails.text + ' ' + (e.params.exceptionDetails.exception?.description || '')
    : e.params.entry.text))

console.log(JSON.stringify(report, null, 2))
ws.close()
