/**
 * 06 号实现票（筛选页的比较范围与百分位列）的页面取证。
 *
 * 用 CDP 驱动真实 Chrome，对生产构建（`web/dist` 由后端托管）截图并量数值。
 * 前端没有自动测试基建（spec 明写「前端不做自动测试」），这一层就是验收。
 *
 * 两个实例：
 *   8321 = 满量合成数据（5216 只 × 70 日），看布局与两态
 *   8322 = 6 个行业 × 50 只的小数据集，让亏损股落在 100 只截断线以内，看破折号
 *
 * 跑法（先起两个服务与 chrome）：
 *   QUANT_CONFIG=<满量 config> python -m app
 *   QUANT_CONFIG=<小数据 config> python -m app
 *   chrome --headless=new --remote-debugging-port=9334 --user-data-dir=<临时目录> about:blank
 *   node shoot.mjs
 */
import { writeFileSync } from 'node:fs'

const PORT = 9334
const FULL = 'http://127.0.0.1:8321'
const SMALL = 'http://127.0.0.1:8322'
const OUT = 'F:/Project/TradeTrace/quant/docs/reports/2026-12-05-screening-scope'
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

async function goto(base, path, wait = 2200) {
  await send('Page.navigate', { url: `${base}${path}` }, sessionId)
  await sleep(wait)
}

const measure = `
  const table = document.querySelector('table');
  const wrap = table.parentElement;
  const ths = [...document.querySelectorAll('thead th')];
  const rows = [...document.querySelectorAll('tbody tr')];
  return {
    url: location.pathname + location.search,
    subtitle: document.querySelector('h1 + p')?.innerText.replace(/\\s+/g, ' ').trim() || null,
    toolbar: [...document.querySelectorAll('div')]
      .map((d) => d.innerText.trim())
      .find((t) => t.startsWith('按') || t.startsWith('已按')) || null,
    headers: ths.map((th) => th.innerText.replace(/\\s+/g, ' ').trim()),
    hiddenHeaders: ths.filter((th) => th.getBoundingClientRect().width === 0)
      .map((th) => th.innerText.replace(/\\s+/g, ' ').trim()),
    tableWidth: Math.round(table.getBoundingClientRect().width),
    containerWidth: wrap.clientWidth,
    scrollWidth: wrap.scrollWidth,
    canScrollX: wrap.scrollWidth > wrap.clientWidth,
    rowHeights: [...new Set(rows.slice(0, 8).map((tr) => Math.round(tr.getBoundingClientRect().height)))],
    params: [...document.querySelectorAll('#screen-scope, #screen-pct')].map((el) => ({
      id: el.id,
      label: document.querySelector('label[for="' + el.id + '"]')?.innerText.trim(),
      value: el.value,
      options: [...el.options].map((o) => o.innerText.trim()),
    })),
    firstRows: rows.slice(0, 3).map((tr) => [...tr.querySelectorAll('td')]
      .map((td) => td.innerText.replace(/\\s+/g, ' ').trim())),
  };
`

const report = {}

/* 1. 行业内：1440 主视图 */
await viewport(1440)
await goto(FULL, '/screen?preset=value&pct=20&scope=industry')
report.industry = await evaluate(measure)
await shot('01-industry-1440')

/* 2. 「为什么」里的行业 PE 百分位要与列里那个数一致 */
report.why = await evaluate(`
  const row = document.querySelector('tbody tr');
  const cell = row.querySelectorAll('td')[6].innerText.trim();
  row.querySelector('button[aria-label$="的命中明细"]').click();
  await new Promise((r) => setTimeout(r, 400));
  const detail = row.nextElementSibling?.innerText.replace(/\\s+/g, ' ').trim() || '';
  const m = detail.match(/行业 PE 百分位\\s*(-?\\d+|—)/);
  return { code: row.querySelector('td').innerText.trim(), column: cell, detail, fromDetail: m ? m[1] : null };
`)
await shot('02-why-percentile')

/* 3. 说明面板：行业内文案 */
report.explainIndustry = await evaluate(`
  [...document.querySelectorAll('button')].find((b) => b.innerText.includes('这套条件在找什么'))?.click();
  await new Promise((r) => setTimeout(r, 300));
  return document.getElementById('preset-explain-body')?.innerText.replace(/\\s+/g, ' ').trim() || null;
`)
await shot('03-explain-industry')

/* 4. 切到全市场：结果与排序、说明、参数标签一起变 */
await goto(FULL, '/screen?preset=value&pct=20&scope=market')
report.market = await evaluate(measure)
await shot('04-market-1440')
report.explainMarket = await evaluate(`
  [...document.querySelectorAll('button')].find((b) => b.innerText.includes('这套条件在找什么'))?.click();
  await new Promise((r) => setTimeout(r, 300));
  return document.getElementById('preset-explain-body')?.innerText.replace(/\\s+/g, ' ').trim() || null;
`)
await shot('05-explain-market')

/* 5. 交互换范围：选控件 -> 开始筛选 -> 地址带 scope；刷新后仍在 */
await goto(FULL, '/screen?preset=value&pct=20&scope=market')
report.switch = await evaluate(`
  const select = document.querySelector('#screen-scope');
  select.value = 'industry';
  select.dispatchEvent(new Event('change'));
  await new Promise((r) => setTimeout(r, 200));
  [...document.querySelectorAll('button')].find((b) => b.innerText.trim() === '开始筛选')?.click();
  await new Promise((r) => setTimeout(r, 2200));
  return {
    url: location.pathname + location.search,
    scope: document.querySelector('#screen-scope')?.value,
    subtitle: document.querySelector('h1 + p')?.innerText.replace(/\\s+/g, ' ').trim(),
  };
`)
await send('Page.reload', { ignoreCache: true }, sessionId)
await sleep(2400)
report.afterReload = await evaluate(`
  return {
    url: location.pathname + location.search,
    scope: document.querySelector('#screen-scope')?.value,
    pct: document.querySelector('#screen-pct')?.value,
    subtitle: document.querySelector('h1 + p')?.innerText.replace(/\\s+/g, ' ').trim(),
  };
`)
await shot('06-url-after-reload')

/* 6. 窄屏：表头与数字不换行、成交额与换手率仍在、靠横向滚动 */
for (const width of [1280, 1024, 900]) {
  await viewport(width)
  await goto(FULL, '/screen?preset=value&pct=20&scope=industry')
  report[`narrow${width}`] = await evaluate(measure)
  await shot(`0${width === 1280 ? 7 : width === 1024 ? 8 : 9}-narrow-${width}`)
}

/* 7. 亏损股：小数据集里让末段落在截断线以内 */
await viewport(1440)
await goto(SMALL, '/screen?preset=value&pct=20&scope=industry')
report.loss = await evaluate(`
  const rows = [...document.querySelectorAll('tbody tr')];
  const last = rows.at(-1);
  last.scrollIntoView({ block: 'center' });
  await new Promise((r) => setTimeout(r, 300));
  const pick = rows.slice(-6).map((tr) => {
    const tds = [...tr.querySelectorAll('td')];
    return { code: tds[0]?.innerText.trim(), pePercentile: tds[6]?.innerText.trim(), evidence: tds[7]?.innerText.replace(/\\s+/g, ' ').trim() };
  });
  return {
    subtitle: document.querySelector('h1 + p')?.innerText.replace(/\\s+/g, ' ').trim(),
    total: rows.length,
    tail: pick,
    dashCount: pick.filter((row) => row.pePercentile === '—').length,
  };
`)
await shot('10-loss-dash')

report.errors = errors
writeFileSync(`${OUT}/measurements.json`, JSON.stringify(report, null, 2))
console.log(JSON.stringify(report, null, 2))
ws.close()
