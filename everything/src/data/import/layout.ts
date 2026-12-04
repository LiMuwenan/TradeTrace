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

/** 从表头文字定位三列左边界；缺失任一列返回 null（由调用方降级） */
export function findHeaderAnchors(lines: OcrLine[]): ColumnAnchors | null {
  const pick = (...keywords: string[]) =>
    lines.find((item) => {
      const text = cleanHeaderText(item.text)
      return keywords.some((keyword) => text.includes(keyword))
    })
  const op = pick('操作')
  const price = pick('价格')
  // 真机样本里「金额」被认成「金額/全額/金颜」，列位置不变且这些字形只在表头出现
  const amount = pick('金额', '金額', '全額', '金颜')
  if (!op || !price || !amount) return null
  return { op: op.x, price: price.x, amount: amount.x }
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
 * 相邻之间最大的两处空白就是三列的分界。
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
  return {
    opPrice: (columns[0].to + columns[1].from) / 2,
    priceAmount: (columns[1].to + columns[2].from) / 2,
  }
}

/**
 * 表头锚点是否对得上这批数据行。
 *
 * 「价格/数量」列接不住任何一行，说明表头要么漏读了、要么被读成一整块（三列锚点重合），
 * 这样的锚点比没有更糟：按它切列会把价格与数量全推进金额列。
 */
export function anchorsFitLines(anchors: ColumnAnchors, lines: OcrLine[]): boolean {
  // 行太少时无从校验，尊重表头
  if (lines.length < 6) return true
  const bounds = boundsFromAnchors(anchors)
  const inPrice = lines.filter((line) => assignColumn(line, bounds) === 'price').length
  return inPrice / lines.length >= 0.15
}

export interface ResolvedColumns {
  bounds: ColumnBounds
  /** 分界的来路：表头、流水行推断、按比例兜底 */
  source: 'header' | 'body' | 'fallback'
}

/**
 * 定列边界：表头优先（有表头时版式最确定），对不上就按流水行推断，
 * 推断不出来再退回表头，最后才用比例兜底。
 */
export function resolveColumns(
  bodyLines: OcrLine[],
  header: ColumnAnchors | null,
  imageWidth: number,
): ResolvedColumns {
  if (header && anchorsFitLines(header, bodyLines)) {
    return { bounds: boundsFromAnchors(header), source: 'header' }
  }
  const inferred = inferColumnBounds(bodyLines, imageWidth)
  if (inferred) return { bounds: inferred, source: 'body' }
  if (header) return { bounds: boundsFromAnchors(header), source: 'header' }
  return { bounds: boundsFromAnchors(fallbackAnchors(imageWidth)), source: 'fallback' }
}
