/**
 * 详情页副图的注册表：一个指标一条，声明「画什么、怎么画、怎么标」。
 *
 * 加一个副图指标只需在这里追加一条，`StockDetailPage.vue` 不需要改布局：
 * 权重决定高度占比，`build()` 决定 series，`axisLabel()` 决定纵轴刻度写法。
 *
 * 三条与后端约定的口径（见 ADR 0012）：
 * - 指标值由后端算好，前端不算——EMA 是无界递归，从展示区间起算会失真；
 * - 缺值为 `null`，画成断点而不是 0；
 * - 涨跌颜色只认 `text-up` / `text-down`，与主图 K 线同源。
 */

/** 主图（K 线与均线）之外的副图，顺序即从上到下的版面顺序。 */
export const PANEL_DEFS = [
  {
    key: 'volume',
    label: '成交量',
    weight: 0.2,
    axisLabel: volumeAxisLabel,
    build: buildVolumePanel,
  },
  {
    key: 'macd',
    label: 'MACD',
    weight: 0.25,
    axisLabel: twoDecimals,
    build: buildMacdPanel,
  },
]

/** 主图权重：三块加起来是 1。改这里就能调整主副图比例。 */
export const MAIN_WEIGHT = 0.55

function buildVolumePanel({ payload, items, axisIndex, colors }) {
  const window = payload.params.ma
  return {
    title: `成交量 · VMA${window}`,
    series: [
      {
        name: '成交量',
        type: 'bar',
        xAxisIndex: axisIndex,
        yAxisIndex: axisIndex,
        barMaxWidth: 10,
        // 柱色跟当日涨跌：收 ≥ 开为涨色，与 K 线同源，不会出现「K 线红、量柱绿」
        data: items.map((item) => ({
          value: item.volume,
          itemStyle: { color: item.close >= item.open ? colors.up : colors.down },
        })),
        emphasis: { disabled: true },
      },
      {
        name: `VMA${window}`,
        type: 'line',
        xAxisIndex: axisIndex,
        yAxisIndex: axisIndex,
        data: payload.ma,
        showSymbol: false,
        connectNulls: false,
        lineStyle: { width: 1 },
        itemStyle: { color: colors.muted },
        emphasis: { disabled: true },
      },
    ],
  }
}

function buildMacdPanel({ payload, axisIndex, colors }) {
  const { fast, slow, signal } = payload.params
  return {
    title: `MACD(${fast},${slow},${signal})`,
    series: [
      {
        name: 'DIF',
        type: 'line',
        xAxisIndex: axisIndex,
        yAxisIndex: axisIndex,
        data: payload.dif,
        showSymbol: false,
        connectNulls: false,
        lineStyle: { width: 1.2 },
        itemStyle: { color: colors.primary },
        emphasis: { disabled: true },
      },
      {
        name: 'DEA',
        type: 'line',
        xAxisIndex: axisIndex,
        yAxisIndex: axisIndex,
        data: payload.dea,
        showSymbol: false,
        connectNulls: false,
        lineStyle: { width: 1.2 },
        itemStyle: { color: colors.warning },
        emphasis: { disabled: true },
      },
      {
        name: 'MACD 柱',
        type: 'bar',
        xAxisIndex: axisIndex,
        yAxisIndex: axisIndex,
        barMaxWidth: 8,
        // 柱按正负分两色，不做国内软件的四色——整套视觉只有「涨红跌绿」两种语义
        // 暖机期的 null 不染色：`null >= 0` 在 JS 里为真，不判空会把它当成正值
        data: payload.hist.map((value) => ({
          value,
          itemStyle:
            value === null ? undefined : { color: value >= 0 ? colors.up : colors.down },
        })),
        // 零轴：柱的正负是动能方向，没有零轴时柱子悬空、看不出拐点在哪
        markLine: {
          silent: true,
          symbol: 'none',
          label: { show: false },
          lineStyle: { color: colors.border, width: 0.8 },
          data: [{ yAxis: 0 }],
        },
        emphasis: { disabled: true },
      },
    ],
    legend: ['DIF', 'DEA', 'MACD 柱'],
  }
}

/**
 * 三块 grid 的版面：绘图区高度按权重分，副图在绘图区之上各留一行标题。
 *
 * `header` 必须先从不含它的总高里扣掉，再按权重分——否则标题是从副图自己的份额里
 * 挖走的，实际比例会从 55/20/25 漂成 60/17/23。块的 `height` 是**绘图区**高度，
 * 调用方的 grid.top 要加 header、grid.height 直接用 height。
 */
export function buildLayout(totalHeight, { top, bottom, gap, header }) {
  const weights = [MAIN_WEIGHT, ...PANEL_DEFS.map((def) => def.weight)]
  const headers = header * (weights.length - 1)
  const usable = totalHeight - top - bottom - gap * (weights.length - 1) - headers

  let cursor = top
  return weights.map((weight, index) => {
    const block = { top: cursor, height: usable * weight, header: index === 0 ? 0 : header }
    cursor += block.header + block.height + gap
    return block
  })
}

/** 股 → 手。轴刻度与 tooltip 共用，避免两处各写一套换算后精度不一致。 */
function hands(shares) {
  return shares / 100
}

/** 成交量轴刻度：入参是股，显示为手，过万转「万手」。 */
export function volumeAxisLabel(value) {
  const lots = hands(value)
  if (lots >= 1e4) return `${(lots / 1e4).toFixed(0)}万手`
  return `${lots.toFixed(0)}手`
}

export function formatHands(shares) {
  if (shares === null || shares === undefined) return '—'
  const lots = hands(shares)
  if (lots >= 1e8) return `${(lots / 1e8).toFixed(2)} 亿手`
  if (lots >= 1e4) return `${(lots / 1e4).toFixed(2)} 万手`
  return `${Math.round(lots).toLocaleString('zh-CN')} 手`
}

export function twoDecimals(value) {
  return Number(value).toFixed(2)
}

export function formatMoney(yuan) {
  if (yuan === null || yuan === undefined) return '—'
  if (Math.abs(yuan) >= 1e8) return `${(yuan / 1e8).toFixed(2)} 亿`
  if (Math.abs(yuan) >= 1e4) return `${(yuan / 1e4).toFixed(2)} 万`
  return `${Math.round(yuan).toLocaleString('zh-CN')} 元`
}

function price(value) {
  return value === null || value === undefined ? '—' : Number(value).toFixed(2)
}

function signed(value, digits = 0) {
  if (value === null || value === undefined) return '—'
  return `${value > 0 ? '+' : ''}${Number(value).toFixed(digits)}`
}

// 一个格子 = 标签 + 值，整体作为一个 grid item：否则 4 个字段的 8 个 span 会跨行错位
function cell(label, value, tone = '') {
  return `<span><span class="text-muted-foreground">${label}</span> <span class="${tone || 'text-foreground'}">${value}</span></span>`
}

/**
 * 跨三块 grid 的同一个 tooltip：只按数据下标取一条 bar，全部字段从这里渲染。
 * 各 grid 自带 tooltip 时内容会随悬停位置变化，同一个点在不同面板显示不同字段会很乱。
 */
export function tooltipHtml(detail, index, maWindows) {
  const item = detail.items[index]
  if (!item) return ''

  const change = item.pctChg
  const tone = change > 0 ? 'text-up' : change < 0 ? 'text-down' : 'text-flat'
  const changeText = change === null || change === undefined ? '—' : `${signed(change, 2)}%`

  const rows = [
    cell('开', price(item.open)),
    cell('高', price(item.high)),
    cell('低', price(item.low)),
    cell('收', price(item.close)),
  ]

  const volumeRows = [
    cell('成交量', formatHands(item.volume)),
    cell('成交额', formatMoney(item.amount)),
  ]
  // 指数没有流通股本，后端给的是 null——整行不渲染，而不是显示「换手 0%」
  if (item.turn !== null && item.turn !== undefined) {
    volumeRows.push(cell('换手', `${Number(item.turn).toFixed(2)}%`))
  }

  const maRows = maWindows.map((window) => cell(`MA${window}`, price(detail.ma[String(window)]?.[index])))

  const macd = detail.indicators.macd
  const hist = macd.hist[index]
  const macdRows = [
    cell('DIF', price(macd.dif[index])),
    cell('DEA', price(macd.dea[index])),
    cell('柱', price(hist), hist === null || hist === undefined ? '' : hist >= 0 ? 'text-up' : 'text-down'),
  ]

  const group = (cells) =>
    `<div style="display:grid;grid-template-columns:repeat(${cells.length},minmax(0,1fr));gap:2px 10px;margin-top:4px">${cells.join('')}</div>`

  return [
    `<div style="font-size:11px;line-height:1.5;min-width:220px">`,
    `<div style="display:flex;justify-content:space-between;gap:12px;font-weight:500">`,
    `<span>${item.date}</span><span class="${tone}">${changeText}</span>`,
    `</div>`,
    group(rows),
    group(volumeRows),
    group(maRows),
    group(macdRows),
    `</div>`,
  ].join('')
}
