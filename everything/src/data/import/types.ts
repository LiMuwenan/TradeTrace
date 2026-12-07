import type { SourceRef, TransactionKind } from '../types'

/** 成交金额的交叉校验容差（元）：OCR 读到的金额与「价格×数量±费用」允许差这么多 */
export const AMOUNT_TOLERANCE = 0.02

/** 一个词/片段在原图上的位置，坐标口径与 OcrLine 相同 */
export interface OcrSpan {
  text: string
  x: number
  y: number
  width: number
  height: number
}

/** OCR 引擎输出的一个文本块（坐标单位为原图像素，左上角为原点） */
export interface OcrLine {
  text: string
  x: number
  y: number
  width: number
  height: number
  confidence: number
  /**
   * 引擎给出的逐词位置，**只给内部诊断屏用**，解析层不读。
   *
   * 真机上 ML Kit 会把整行（甚至整个表格行）并成一条，列位置随之丢失；
   * 有逐词坐标才能判断「是引擎并了行，还是解析层分错了列」。
   */
  parts?: OcrSpan[]
}

/** 引擎适配层：Android / Web 各自实现，解析层只依赖本接口 */
export interface OcrEngine {
  recognize(imageUri: string): Promise<OcrLine[]>
}

/**
 * 一笔流水在版式层读出来的字段。
 *
 * 值是原文（数字去掉千分位），不含任何口径判断：缺了就是缺了，能不能入库由口径层决定。
 * 同花顺把「价格 + 数量」「金额 + 费用」各挤在一个格子里，拆开是版式层的活；别的版式拆法不同，
 * 但拆完都落在这同一组字段上。
 */
export type FieldName = 'operation' | 'name' | 'date' | 'time' | 'price' | 'shares' | 'amount' | 'fee'

export type FieldBag = Partial<Record<FieldName, string>>

/** 一条流水读出来的原始事实：字段包 + 原文 + 读取阶段的事实说明，尚未经过口径解释 */
export interface RawRow {
  fields: FieldBag
  rawBlock: string[]
  confidence: number
  /** 读取阶段看到的事实（金额格多出的位、读到第二个数），成交行原样并入警告 */
  notes: string[]
  /** 费用格没有数字时的形态；读到确定值时无此字段 */
  feeMissing?: FeeMissing
}

export type SkipKind =
  | '银证转账'
  | '申购配号'
  | '逆回购'
  | '月份分组'
  | '空状态'
  | '页脚'
  | '无法识别'
  | '未归属行'

/**
 * 手续费在截图上的缺失形态：`--` 是券商尚未结算，空白是没读到。
 *
 * 两种情况的下一步不同——一个等明天重导，一个要重拍或手填——所以解析层保留这个事实，
 * 由导入计划翻成警告文案（ADR 0020：导入不推算手续费，只认截图值或人填）。
 */
export type FeeMissing = 'pending' | 'unread'

/** 一条候选交易：字段缺失时置空并给出 warnings，不猜测 */
export interface ParsedRow {
  rowIndex: number
  templateId: string
  rawBlock: string[]
  type: TransactionKind
  /** 归一化后的股票名称 */
  name: string
  /** 行情字典映射出的代码；读不到或字典不可用时为空，代码不是必填 */
  code?: string
  /** yyyy-MM-dd */
  date: string
  /** HH:mm，缺失为 '' */
  time: string
  price: number
  shares: number
  commission: number
  /**
   * 截图没给出手续费时的形态（`--` 或空白），此时 `commission` 为 0；
   * 读到确定值就没有这个字段。导入计划据此挂警告（人填过手续费后警告消失，事实仍保留）。
   */
  feeMissing?: FeeMissing
  /** 仅 type=股息：正=入账，负=税补缴 */
  dividend?: number
  /** 成交金额绝对值（股息为带符号金额） */
  amount: number
  confidence: number
  /** 提示：只说明情况，不影响默认勾选；没有就省略 */
  hints?: string[]
  /** 警告：默认不勾，但仍可勾选 */
  warnings: string[]
  note?: string
}

export interface SkippedRow {
  rowIndex: number
  kind: SkipKind
  raw: string
  reason: string
}

export interface ParseResult {
  templateId: string
  /** 从截图头部读到的券商与尾号，如「浙商证券 *4768」；读不到为 '' */
  accountHint: string
  candidates: ParsedRow[]
  skipped: SkippedRow[]
  warnings: string[]
  /**
   * 列分界是否通过自检。false 表示这张图的列位不可信（列宽来自兜底），
   * 其下待确认笔默认不勾，由人核对后再决定。
   */
  columnsTrusted: boolean
}

/** 候选 → 交易输入所需的溯源信息由导入服务补齐 */
export type CandidateSourceRef = SourceRef
