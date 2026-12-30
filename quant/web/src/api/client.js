/**
 * 后端接口封装：统一 baseURL、响应解包与错误信息，避免各页面各写一套 fetch。
 */
const BASE_URL = '/api/v1'

export class ApiError extends Error {
  constructor(message, status) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function request(path, options = {}) {
  let response
  try {
    response = await fetch(`${BASE_URL}${path}`, {
      headers: { 'Content-Type': 'application/json' },
      ...options,
    })
  } catch {
    throw new ApiError('无法连接后端服务，请确认服务已启动', 0)
  }

  let body
  try {
    body = await response.json()
  } catch {
    throw new ApiError(`响应不是合法 JSON（HTTP ${response.status}）`, response.status)
  }

  if (!response.ok || body.code !== 0) {
    throw new ApiError(body.message || `请求失败（HTTP ${response.status}）`, response.status)
  }
  return body.data
}

export function fetchHealth() {
  return request('/health')
}

export function fetchDataStatus() {
  return request('/data/status')
}

// --- 行业分类上传（04 号票）-----------------------------------------------

/**
 * multipart 上传：与 `request` 共用解包与错误口径，但不设 JSON 头——
 * 浏览器要自己带 boundary，手写 Content-Type 会让后端解析不出文件。
 */
async function upload(path, file) {
  const form = new FormData()
  form.append('file', file)
  let response
  try {
    response = await fetch(`${BASE_URL}${path}`, { method: 'POST', body: form })
  } catch {
    throw new ApiError('无法连接后端服务，请确认服务已启动', 0)
  }

  let body
  try {
    body = await response.json()
  } catch {
    throw new ApiError(`响应不是合法 JSON（HTTP ${response.status}）`, response.status)
  }
  if (!response.ok || body.code !== 0) {
    throw new ApiError(body.message || `请求失败（HTTP ${response.status}）`, response.status)
  }
  return body.data
}

/** 只看会发生什么：不写库、不留审计。结构错误也走 200，结果里带 E1–E7 清单。 */
export function previewIndustryImport(file) {
  return upload('/industries/import/preview', file)
}

/** 确认导入：整表替换。同一份文件重复确认只会返回 `duplicate: true`。 */
export function commitIndustryImport(file) {
  return upload('/industries/import', file)
}

export function fetchWatchlist() {
  return request('/watchlist')
}

export function addToWatchlist(code) {
  return request('/watchlist', {
    method: 'POST',
    body: JSON.stringify({ code }),
  })
}

export function removeFromWatchlist(code) {
  return request(`/watchlist/${encodeURIComponent(code)}`, { method: 'DELETE' })
}

/** 指数历史回补：后台任务，立刻返回运行态；加入自选时后端会自动触发一次。 */
export function startIndexHistory(code) {
  return request(`/stocks/${encodeURIComponent(code)}/history`, { method: 'POST' })
}

export function searchStocks(keyword) {
  return request(`/stocks/search?q=${encodeURIComponent(keyword)}`)
}

/**
 * 均线位置快照（01 号票）：`code` 给了就只算这一只，不要求已加自选；
 * 不给则按自选里的股票算。`date` 缺省取库内最近已入库交易日。
 */
export function fetchMaPositions({ code, date } = {}) {
  const params = new URLSearchParams()
  if (code) params.set('code', code)
  if (date) params.set('date', date)
  const suffix = params.toString() ? `?${params.toString()}` : ''
  return request(`/ma-positions${suffix}`)
}

/** 个股详情：日 K 与均线，`range` 为 3m / 1y / all，`adjust` 为 back（后复权）/ raw（不复权）（04 号票）。 */
export function fetchStockDetail(code, range = '1y', adjust = 'back') {
  const params = new URLSearchParams({ range })
  params.set('adjust', adjust)
  return request(`/stocks/${encodeURIComponent(code)}/detail?${params.toString()}`)
}

// --- 预警（07 号票）-------------------------------------------------------

export function fetchAlerts({ read, code, ruleType, page = 1, pageSize = 20 } = {}) {
  const params = new URLSearchParams({ page: String(page), pageSize: String(pageSize) })
  if (read === true || read === false) params.set('read', String(read))
  if (code) params.set('code', code)
  if (ruleType) params.set('ruleType', ruleType)
  return request(`/alerts?${params.toString()}`)
}

export function fetchAlert(id) {
  return request(`/alerts/${id}`)
}

export function setAlertRead(id, read) {
  return request(`/alerts/${id}/read`, {
    method: 'PATCH',
    body: JSON.stringify({ read }),
  })
}

export function markAllAlertsRead() {
  return request('/alerts/read-all', { method: 'POST' })
}

// --- 通知设置（08 号票）---------------------------------------------------

export function fetchNotificationSettings() {
  return request('/settings/notification')
}

export function saveNotificationSettings(payload) {
  return request('/settings/notification', {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function sendTestNotification() {
  return request('/settings/notification/test', { method: 'POST' })
}

export function fetchNotificationLog({ date, page = 1, pageSize = 10 } = {}) {
  const params = new URLSearchParams({ page: String(page), pageSize: String(pageSize) })
  if (date) params.set('date', date)
  return request(`/notifications/log?${params.toString()}`)
}

// --- 规则管理（06 号票）---------------------------------------------------

export function fetchRules() {
  return request('/rules')
}

/** 规则类型说明：判定式、参数语义与不适用场景，与后端求值同源。 */
export function fetchRuleTypes() {
  // 说明面板不能把表单卡在「加载中」：超时按失败处理，页面给重试入口
  return request('/rules/types', { signal: AbortSignal.timeout(6000) })
}

// --- 股票筛选（03 号票）---------------------------------------------------

export function fetchScreenings() {
  return request('/screenings')
}

// --- 行业温度（02 号票）---------------------------------------------------

/**
 * 31 个一级行业的当日 / 5 日 / 20 日等权读数，附带数据日期与分类导入元数据。
 * 分类没导时 `items` 为空、`classification` 为 null（不是 404）；当日行情没入库才是 404。
 */
export function fetchIndustries() {
  return request('/industries')
}

/**
 * 某个一级行业本身 + 它下面的二级清单（03 号票）。
 * 代码不是一级行业（拼错、或给的是二级/三级代码）时后端返回 404，页面据此回落全景。
 */
export function fetchIndustryDetail(code) {
  return request(`/industries/${encodeURIComponent(code)}`)
}

// --- 术语表（01 号票）-----------------------------------------------------

/** 术语正文只在后端存一份，规则/筛选说明里的术语都链到这里的锚点。 */
export function fetchGlossary() {
  return request('/glossary')
}

/** 跑一套筛选方案；params 只放当前方案允许的参数。 */
export function runScreening(preset, params = {}) {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== '') search.set(key, String(value))
  }
  const suffix = search.toString() ? `?${search.toString()}` : ''
  return request(`/screenings/${encodeURIComponent(preset)}${suffix}`)
}

export function createRule(payload) {
  return request('/rules', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function updateRule(id, payload) {
  return request(`/rules/${id}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function setRuleEnabled(id, enabled) {
  return request(`/rules/${id}/enabled`, {
    method: 'POST',
    body: JSON.stringify({ enabled }),
  })
}

/** 手动触发某交易日的求值（05 的入口，规则页与调试都走它）。 */
export function evaluateRules(date, code) {
  const body = { date }
  if (code) body.code = code
  return request('/rules/evaluate', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

// --- 日报（09 号票）-------------------------------------------------------

export function fetchReports({ page = 1, pageSize = 20 } = {}) {
  const params = new URLSearchParams({ page: String(page), pageSize: String(pageSize) })
  return request(`/reports?${params.toString()}`)
}

export function fetchReport(tradeDate) {
  return request(`/reports/${encodeURIComponent(tradeDate)}`)
}

/** 生成并投递某日日报；已投递的会保留原文，不会改写。 */
export function generateReport(tradeDate) {
  return request('/reports/generate', {
    method: 'POST',
    body: JSON.stringify({ date: tradeDate }),
  })
}

// --- 收盘流水线（10 号票）-------------------------------------------------

export function fetchPipelineRuns({ page = 1, pageSize = 20, date } = {}) {
  const params = new URLSearchParams({ page: String(page), pageSize: String(pageSize) })
  if (date) params.set('date', date)
  return request(`/pipeline/runs?${params.toString()}`)
}

/** 手动重跑某交易日；catchUp 为真时补跑该日之前的缺口。 */
export function runPipeline(date, catchUp = false) {
  return request('/pipeline/run', {
    method: 'POST',
    body: JSON.stringify({ date, catchUp }),
  })
}

// --- 策略回测（08 号票）---------------------------------------------------

/** 策略与版本列表（versions 按版本号降序）；S1 只读，不提供编辑入口。 */
export function fetchStrategies() {
  return request('/strategies')
}

/** 某个策略版本的完整配置快照（只读展示配置摘要用）。 */
export function fetchStrategyVersion(versionId) {
  return request(`/strategy-versions/${encodeURIComponent(versionId)}`)
}

/** 指数目录：回测基准下拉的候选项（代码 + 中文名）。 */
export function fetchIndices() {
  return request('/indices')
}

/** 提交回测：立即返回 `{runId, status}`，后台执行；参数错误抛 ApiError（400/404）。 */
export function submitBacktest(payload) {
  return request('/backtests', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

/** 回测记录分页列表（最新在前）；done 项附带标量摘要。 */
export function fetchBacktests({ page = 1, pageSize = 10 } = {}) {
  const params = new URLSearchParams({ page: String(page), pageSize: String(pageSize) })
  return request(`/backtests?${params.toString()}`)
}

/** 单次回测详情：done 时含完整 summary、逐日净值 navSeries 与 boundaries。 */
export function fetchBacktest(runId) {
  return request(`/backtests/${encodeURIComponent(runId)}`)
}

/** 某次回测的订单明细：status 为 all / filled / partial / rejected，分页。 */
export function fetchBacktestOrders(runId, { status = 'all', page = 1, pageSize = 20 } = {}) {
  const params = new URLSearchParams({
    status,
    page: String(page),
    pageSize: String(pageSize),
  })
  return request(`/backtests/${encodeURIComponent(runId)}/orders?${params.toString()}`)
}
