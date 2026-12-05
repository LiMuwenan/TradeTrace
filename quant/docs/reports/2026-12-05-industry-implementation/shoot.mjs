/**
 * 行业维度实现的页面取证（03 / 04 / 05 / 07 四张票的前端部分）。
 *
 * 用 CDP 驱动真实 Chrome：导航、点列头、选文件、截图、量行数与列宽。
 * 前端没有自动测试基建（spec 明写），这一层就是验收。
 *
 * 跑法（先起服务与 chrome）：
 *   QUANT_CONFIG=<临时 config> python -m app
 *   chrome --headless=new --remote-debugging-port=9334 --user-data-dir=<临时目录> about:blank
 *   node shoot.mjs
 */
import { writeFileSync } from 'node:fs'

const PORT = 9334
const BASE = 'http://127.0.0.1:8321'
const OUT = 'F:/Project/TradeTrace/quant/docs/reports/2026-12-05-industry-implementation'
const WORKBOOK = 'F:/Project/TradeTrace/docs/data/申万行业分类2021.xlsx'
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
await send('DOM.enable', {}, sessionId)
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
  const { data } = await send('Page.captureScreenshot', { format: 'png' }, sessionId)
  writeFileSync(`${OUT}/${name}.png`, Buffer.from(data, 'base64'))
}

async function goto(path, wait = 1400) {
  await send('Page.navigate', { url: `${BASE}${path}` }, sessionId)
  await sleep(wait)
}

const rows = `
  const rows = [...document.querySelectorAll('tbody tr')];
  return {
    url: location.pathname + location.search,
    title: document.querySelector('h1')?.innerText?.trim(),
    breadcrumb: document.querySelector('nav[aria-label="面包屑"]')?.innerText?.replace(/\\s+/g, ' ').trim() || null,
    subtitle: document.querySelector('h1 + p')?.innerText?.replace(/\\s+/g, ' ').trim() || null,
    headers: [...document.querySelectorAll('thead th')].map((th) => th.innerText.replace(/\\s+/g, ' ').trim()),
    rowCount: rows.length,
    first: rows[0]?.innerText.replace(/\\s+/g, ' ').trim().slice(0, 120) || null,
    last: rows.at(-1)?.innerText.replace(/\\s+/g, ' ').trim().slice(0, 120) || null,
    hasBackButton: [...document.querySelectorAll('button')].some((b) => b.innerText.trim() === '返回一级'),
  };
`

const report = {}

/* 1. 一级全景 */
await goto('/industry')
report.panorama = await evaluate(rows)
await shot('01-panorama')

/* 2. 二级下钻：银行（480000） */
await goto('/industry/480000')
report.drill = await evaluate(rows)
report.drillAll = await evaluate(`
  return [...document.querySelectorAll('tbody tr')].map((r) => r.innerText.replace(/\\s+/g, ' ').trim());
`)
await shot('02-drill-bank')

/* 3. 下钻后点列头排序：地址应带 ?sort=20d，路径仍是二级页 */
await evaluate(`
  const ths = [...document.querySelectorAll('thead th')];
  const target = ths.find((th) => th.innerText.includes('20 日'));
  target.querySelector('button').click();
  return null;
`)
await sleep(500)
report.drillSorted = await evaluate(rows)
await shot('03-drill-sorted-20d')

/* 4. 非法代码：三级代码 480301 应回落一级并改写地址 */
await goto('/industry/480301')
report.badCode = await evaluate(rows)

/* 5. 面包屑回一级 */
await goto('/industry/480000')
await evaluate(`
  document.querySelector('nav[aria-label="面包屑"] a').click();
  return null;
`)
await sleep(700)
report.backFromBreadcrumb = await evaluate(rows)

/* 6. 筛选：行业内 */
await goto('/screen?preset=value&pct=20&scope=industry', 2000)
report.screenIndustry = await evaluate(rows)
report.screenIndustryExtra = await evaluate(`
  const heads = [...document.querySelectorAll('thead th')].map((th) => th.innerText.trim());
  const cells = [...document.querySelectorAll('tbody tr')].slice(0, 5).map((tr) =>
    [...tr.querySelectorAll('td')].map((td) => td.innerText.replace(/\\s+/g, ' ').trim()));
  const select = document.querySelector('#screen-scope');
  const pctSelect = document.querySelector('#screen-pct');
  const toolbar = [...document.querySelectorAll('div')]
    .map((d) => d.innerText.trim())
    .find((text) => text.startsWith('已按') || text.startsWith('按方案推荐顺序'));
  return {
    heads,
    firstRows: cells,
    scopeValue: select?.value,
    scopeOptions: [...(select?.options || [])].map((o) => o.innerText.trim()),
    pctLabel: document.querySelector('label[for="screen-pct"]')?.innerText.trim(),
    pctOptions: [...(pctSelect?.options || [])].map((o) => o.innerText.trim()),
    toolbar,
  };
`)
await shot('04-screen-industry-scope')

/* 7. 筛选：全市场（对照） */
await goto('/screen?preset=value&pct=20&scope=market', 2000)
report.screenMarket = await evaluate(rows)
await shot('05-screen-market-scope')

/* 8. 脏 scope：应回落全市场且地址被改写 */
await goto('/screen?preset=value&pct=20&scope=bogus', 2000)
report.screenBadScope = await evaluate(rows)

/* 9. 控制台数据状态：上传入口 */
await goto('/dashboard', 1800)
await evaluate(`
  document.getElementById('data-status').scrollIntoView();
  return null;
`)
await sleep(500)
report.dataStatus = await evaluate(`
  const section = document.getElementById('data-status');
  return {
    text: section.innerText.replace(/\\s+/g, ' ').trim().slice(0, 300),
    hasUpload: [...section.querySelectorAll('button')].some((b) => b.innerText.includes('上传行业分类')),
  };
`)
await shot('06-dashboard-data-status')

/* 10. 选一份工作簿 -> 预览（不写库） */
const doc = await send('DOM.getDocument', {}, sessionId)
const { nodeId } = await send('DOM.querySelector', {
  nodeId: doc.root.nodeId,
  selector: '#data-status input[type=file]',
}, sessionId)
await send('DOM.setFileInputFiles', { nodeId, files: [WORKBOOK] }, sessionId)
await sleep(3000)
report.preview = await evaluate(`
  const section = document.getElementById('data-status');
  const buttons = [...section.querySelectorAll('button')].map((b) => b.innerText.trim());
  return {
    text: section.innerText.replace(/\\s+/g, ' ').trim().slice(0, 600),
    buttons,
  };
`)
await shot('07-upload-preview')

/* 11. 确认导入：同一份文件已在库里 -> duplicate，不重复写 */
await evaluate(`
  const button = [...document.querySelectorAll('#data-status button')].find((b) => b.innerText.trim() === '确认导入');
  button?.click();
  return null;
`)
await sleep(2500)
report.afterConfirm = await evaluate(`
  const section = document.getElementById('data-status');
  return { text: section.innerText.replace(/\\s+/g, ' ').trim().slice(0, 400) };
`)
await shot('08-upload-duplicate')

/* 12. 日报详情：行业异动卡片 */
await goto('/reports/2026-12-07', 1800)
report.report = await evaluate(`
  const cards = [...document.querySelectorAll('h3, [class*="CardTitle"]')].map((n) => n.innerText.trim());
  const card = [...document.querySelectorAll('div')].find((d) => /行业异动/.test(d.className || ''));
  return {
    titles: [...document.querySelectorAll('h1, h3')].map((n) => n.innerText.replace(/\\s+/g, ' ').trim()),
    body: document.body.innerText.replace(/\\s+/g, ' ').trim().slice(0, 900),
    cardRows: card ? card.querySelectorAll('li').length : null,
  };
`)
await shot('09-report-industry-card')

report.errors = errors
console.log(JSON.stringify(report, null, 2))
ws.close()
