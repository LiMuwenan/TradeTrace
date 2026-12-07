import type { OcrLine } from './types'

export interface RowBand {
  /** 行带中心 y（取该带首行的中心） */
  y: number
  /** 该带最大字高，用于容差 */
  height: number
  lines: OcrLine[]
}

export interface ColumnAnchors {
  op: number
  price: number
  amount: number
}

export interface ColumnBounds {
  /** 操作列与「价格/数量」列的分界：x 小于它归操作列 */
  opPrice: number
  /** 「价格/数量」与「金额/费用」列的分界 */
  priceAmount: number
}

export type ColumnName = 'op' | 'price' | 'amount'

function centerY(item: OcrLine): number {
  return item.y + item.height / 2
}

/** 中位字高：作为纵向聚类的基准容差 */
export function medianHeight(lines: OcrLine[]): number {
  if (lines.length === 0) return 0
  const heights = lines.map((item) => item.height).sort((a, b) => a - b)
  return heights[Math.floor(heights.length / 2)]
}

/**
 * 把 OCR 行按纵坐标聚成「视觉行带」。
 * 同一行内的多列文本应落在同一带；上下两行文本应分属不同带。
 */
export function groupIntoBands(lines: OcrLine[], toleranceRatio = 0.6): RowBand[] {
  if (lines.length === 0) return []
  const tolerance = Math.max(2, medianHeight(lines) * toleranceRatio)
  const sorted = [...lines].sort((a, b) => centerY(a) - centerY(b) || a.x - b.x)
  const bands: RowBand[] = []
  for (const item of sorted) {
    const cy = centerY(item)
    const last = bands[bands.length - 1]
    if (last && Math.abs(cy - last.y) <= tolerance) {
      last.lines.push(item)
      last.height = Math.max(last.height, item.height)
    } else {
      bands.push({ y: cy, height: item.height, lines: [item] })
    }
  }
  return bands
}

/**
 * 表头文字归一：OCR 常把「金额」认成繁体「金額」，并把行首的竖线、
 * 行尾的疑问句标识（①②）一起读进来。只清理这些噪声，不改列名的本体。
 */
function cleanHeaderText(text: string): string {
  return text.replace(/^[|｜\s]+/, '').replace(/[①②\s]+$/, '')
}

/**
 * 从表头文字定位三列左边界；缺失任一列返回 null（由调用方降级）。
 *
 * 三列必须是**三行**：真机上 ML Kit 常把整条表头读成一行
 * `操作 价格/数量 金额/费用`，那样三个锚点全落在同一个 x 上，分界退化成
 * 「全部归金额列」，每行都判「价格或数量缺失」。所以含别的列名的一行不认作这一列的表头，
 * 宁可判「没有表头」，交给流水行的列位置去对齐。
 */
export function findHeaderAnchors(lines: OcrLine[]): ColumnAnchors | null {
  const OP = ['操作']
  const PRICE = ['价格']
  const AMOUNT = ['金额', '金額', '全額', '金颜']

  const pick = (own: string[], others: string[]) =>
    lines.find((item) => {
      const text = cleanHeaderText(item.text)
      if (others.some((keyword) => text.includes(keyword))) return false
      return own.some((keyword) => text.includes(keyword))
    })

  const op = pick(OP, [...PRICE, ...AMOUNT])
  const price = pick(PRICE, [...OP, ...AMOUNT])
  const amount = pick(AMOUNT, [...OP, ...PRICE])
  if (!op || !price || !amount) return null

  const anchors = { op: op.x, price: price.x, amount: amount.x }
  // 纵坐标同一带、x 却没自左向右排开，同样不是可用的表头
  return anchors.op < anchors.price && anchors.price < anchors.amount ? anchors : null
}

/** 表头缺失时的兜底列边界：按图片宽度比例估算 */
export function fallbackAnchors(imageWidth: number): ColumnAnchors {
  return { op: imageWidth * 0.02, price: imageWidth * 0.36, amount: imageWidth * 0.66 }
}

/** 表头锚点只经中点参与分列，先换算成两条分界线，后面就只谈分界 */
export function boundsFromAnchors(anchors: ColumnAnchors): ColumnBounds {
  return {
    opPrice: (anchors.op + anchors.price) / 2,
    priceAmount: (anchors.price + anchors.amount) / 2,
  }
}

/**
 * 按左边界最近原则归列。
 * 表头是左对齐的，因此用行首 x 与分界线比较，而不是中心点。
 */
export function assignColumn(item: OcrLine, bounds: ColumnBounds): ColumnName {
  if (item.x < bounds.opPrice) return 'op'
  if (item.x < bounds.priceAmount) return 'price'
  return 'amount'
}

/** 列间距下限：短于这个距离的两段文字视为同一列（相对图宽，压缩前后一致） */
const MIN_COLUMN_GAP_RATIO = 0.05

/** 同列内相邻 x 的聚簇：`from`/`to` 是该簇的 x 范围，`count` 是落到簇里的行数 */
interface XCluster {
  from: number
  to: number
  count: number
}

function clusterByX(lines: OcrLine[], minGap: number): XCluster[] {
  const sorted = [...lines].sort((a, b) => a.x - b.x)
  const clusters: XCluster[] = []
  for (const line of sorted) {
    const last = clusters[clusters.length - 1]
    if (last && line.x - last.to < minGap) {
      last.to = line.x
      last.count += 1
    } else {
      clusters.push({ from: line.x, to: line.x, count: 1 })
    }
  }
  return clusters
}

/**
 * 从流水行本身推断三列分界——表头读不到时的退路。
 *
 * 表头是浅灰小字，长边压到 2000 后常被整行漏读，此时按兜底比例切列会把价格列切空，
 * 每行都判「无法识别」。而一条流水行的列位置是稳定的：把行内文字的左侧 x 排序后，
 * **最大的两处空白**就是三列的分界。
 *
 * 两处空白要按「最大」挑，不能取头三簇之间的缝：同一列内部也会裂开——操作名顶格
 * （x≈42），下面那行的日期缩进（x≈98），这 56px 在 900 宽的图上就够另起一簇，
 * 于是日期那簇被当成价格列，真正的价格与金额全被推到金额列，价格列一条也接不住。
 *
 * 只出现一次的位置（月份分组行的涨跌、漏读的表头残片）先当噪声剔掉，
 * 否则它们会占掉一处空白，把分界带偏；剔完不够三列就退回原样，宁可不猜。
 */
export function inferColumnBounds(lines: OcrLine[], imageWidth: number): ColumnBounds | null {
  if (lines.length < 6) return null
  const minGap = Math.max(8, imageWidth * MIN_COLUMN_GAP_RATIO)
  const clusters = clusterByX(lines, minGap)
  const solid = clusters.filter((cluster) => cluster.count >= 2)
  const columns = solid.length >= 3 ? solid : clusters
  if (columns.length < 3) return null

  const gaps = columns.slice(1).map((cluster, index) => ({
    size: cluster.from - columns[index].to,
    index,
  }))
  const [widest, second] = [...gaps].sort((a, b) => b.size - a.size)
  if (!widest || !second) return null

  const [left, right] = widest.index < second.index ? [widest.index, second.index] : [second.index, widest.index]
  return {
    opPrice: (columns[left].to + columns[left + 1].from) / 2,
    priceAmount: (columns[right].to + columns[right + 1].from) / 2,
  }
}

/**
 * 股数的形状：不带小数点的整数，且是整百。股数在这些对账单里恒为整百股，
 * 金额则恒带两位小数（`0.00`、`8,000.00`），所以金额列里出现两条以上这种整数，
 * 只能解释为股数被切进了金额列。
 */
function isShareCountText(text: string): boolean {
  const compact = text.replace(/[,\s]/g, '')
  if (!/^\d{3,}$/.test(compact)) return false
  return Number(compact) % 100 === 0
}

/**
 * 列分界自检：两条判据同时成立才算可信。
 *
 * ① 价格列至少接住 15% 的行——三列锚点重合、金额列读进价格列时，价格列会整列为空。
 * ② 金额列里不得出现两条以上「股数形状」的整数——错误列位下价格列仍有约 1/6 的行被接住，
 *    单靠比例判据放不出去，必须靠形态判据兜底。
 */
export function boundsFitLines(bounds: ColumnBounds, lines: OcrLine[]): boolean {
  // 没有流水行就没有列位可判断（空图不该被标「不可信」）
  if (lines.length === 0) return true
  const inPrice = lines.filter((line) => assignColumn(line, bounds) === 'price').length
  if (inPrice / lines.length < 0.15) return false
  const shareShaped = lines.filter(
    (line) => assignColumn(line, bounds) === 'amount' && isShareCountText(line.text),
  ).length
  return shareShaped < 2
}

/**
 * 表头锚点是否对得上这批数据行：与分界自检同一套判据，锚点只是先换算成两条分界线。
 */
export function anchorsFitLines(anchors: ColumnAnchors, lines: OcrLine[]): boolean {
  return boundsFitLines(boundsFromAnchors(anchors), lines)
}

export interface ResolvedColumns {
  bounds: ColumnBounds
  /** 分界的来路：表头、流水行推断、按比例兜底 */
  source: 'header' | 'body' | 'fallback'
  /**
   * 分界是否通过自检。false 时这张图打「列位不可信」，
   * 其下待确认笔默认不勾（仍可手动勾选）。
   */
  columnsTrusted: boolean
}

/**
 * 定列边界：表头优先（有表头时版式最确定）；表头对不上时先用流水行推断，推断也不成立才退比例兜底。
 * 没有表头时直接按流水行推断。兜底列宽是「不知道」的兜底，一律标记列位不可信。
 */
export function resolveColumns(
  bodyLines: OcrLine[],
  header: ColumnAnchors | null,
  imageWidth: number,
): ResolvedColumns {
  const fallbackBounds = boundsFromAnchors(fallbackAnchors(imageWidth))

  // 空图：没有流水行可解析，也就没有列位可信不可信这回事
  if (bodyLines.length === 0) {
    return header
      ? { bounds: boundsFromAnchors(header), source: 'header', columnsTrusted: true }
      : { bounds: fallbackBounds, source: 'fallback', columnsTrusted: true }
  }

  if (header) {
    const headerBounds = boundsFromAnchors(header)
    if (boundsFitLines(headerBounds, bodyLines)) {
      return { bounds: headerBounds, source: 'header', columnsTrusted: true }
    }
    // 表头读到了但对不上（整行读成一行、金额列挤进价格列）：不能拿这个分界去解析，
    // 但也不该直接跳到比例兜底——流水行自己的列位置往往还是对的
  }

  const inferred = inferColumnBounds(bodyLines, imageWidth)
  if (inferred && boundsFitLines(inferred, bodyLines)) {
    return { bounds: inferred, source: 'body', columnsTrusted: true }
  }
  return { bounds: fallbackBounds, source: 'fallback', columnsTrusted: false }
}
