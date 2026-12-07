/** 交易记录领域模型（与后端对接时作为 API DTO 的基础） */

import { isValidDateString } from '../utils/format'

export type TransactionKind = '买入' | '卖出' | '股息'

/** 交易记录来源：手工录入 / OCR 识别 / 导入 */
export type TransactionSource = 'manual' | 'ocr' | 'import'

/** OCR 识别溯源信息 */
export interface SourceRef {
  imageHash: string
  templateId: string
  lineNo?: number
  /** 批次标识：同一次导入的所有流水共用一个值，供将来整批撤销用 */
  batchId?: string
}

/**
 * 同花顺对账单版式的模板标识：`来源_版式_版本`（ADR 0021）。
 *
 * 版式按**来源**划分——同花顺不论哪家券商都是同一种排布，所以只有一个值；
 * 表头读没读到只影响警告，不再分出第二个标识。
 */
export const TEMPLATE_THS_STATEMENT = 'ths_statement_v1'

/** 所有实体的公共审计字段 */
export interface EntityMeta {
  /** UUID v4，同步与实体级合并的稳定主键 */
  id: string
  createdAt: string
  updatedAt: string
  /** 软删除墓碑时间，存在即视为已删除 */
  deletedAt?: string
  /** v1 数字 ID，仅用于迁移后保持同一日期内的顺序 */
  legacyId?: number
}

export interface Account extends EntityMeta {
  name: string
}

export interface Stock extends EntityMeta {
  accountId: string
  name: string
  code: string
}

export interface TransactionTrade extends EntityMeta {
  stockId: string
  /** 交易日期 yyyy-MM-dd */
  date: string
  /** 成交时间 HH:mm:ss，手工录入通常为空 */
  time?: string
  price: number
  /** 正=买入，负=卖出，股息为 0 */
  shares: number
  commission: number
  type: TransactionKind
  /** 股息金额，仅 type=股息 时使用（可为负数，表示红利税等调整） */
  dividend?: number
  source: TransactionSource
  sourceRef?: SourceRef
  /** 幂等键：同一份对账单重复导入时用于去重 */
  dedupeKey: string
  expectedRange?: string
  expectedBuyLow?: number
  expectedBuyHigh?: number
  expectedSellLow?: number
  expectedSellHigh?: number
  note?: string
}

/**
 * 买入侧的费率。
 *
 * 佣金率单位是**万分之**（万 2.5 记作 2.5）：与用户口中的说法一致，
 * 界面、落库、后续计算全程同一单位，中间不做百分比换算，避免「万 2.5 写成 2.5%」这类错位。
 */
export interface AccountBuyFee {
  /** 佣金率，单位「万分之」；万 2.5 = 2.5，上限 30（即 0.3%） */
  commissionRateBp: number
  /** 最低佣金，元/笔；0 表示不设最低 */
  minCommission: number
  /** 是否收过户费（费率固定，不由配置决定） */
  transferFee: boolean
}

/** 卖出组比买入组多一个印花税开关：印花税只在卖出单边征收 */
export interface AccountSellFee extends AccountBuyFee {
  stampDuty: boolean
}

/** 账户级费率配置，与账户一对一；没有这份记录就是「未配置」，不写任何默认值 */
export interface AccountFeeConfig extends EntityMeta {
  accountId: string
  /** 佣金是否已含规费（经手费 + 证管费）；关闭即「净佣」，计算时要另补规费 */
  commissionIncludesRegFee: boolean
  buy: AccountBuyFee
  sell: AccountSellFee
}

/** 保存费率时的输入：id 与审计字段由 state 层补齐 */
export type AccountFeeInput = Omit<
  AccountFeeConfig,
  'id' | 'createdAt' | 'updatedAt' | 'deletedAt' | 'legacyId'
>

/** 银证转账方向：转入证券账户 / 转出到银行 */
export type TransferDirection = 'in' | 'out'

/**
 * 银证转账：银行 ↔ 某个证券账户的资金进出。
 *
 * 刻意不关联股票、不带价格与股数：它只是「投了多少钱进去」的记录，
 * 永远不进入 `transactionCost` / `mergedProfit` / 建仓周期 / 做T 分摊的任何一条路径。
 */
export interface Transfer extends EntityMeta {
  accountId: string
  direction: TransferDirection
  /** 恒为正数，两位小数；方向由 `direction` 表达 */
  amount: number
  /** 转账日期 yyyy-MM-dd */
  date: string
  note?: string
}

/** 新增转账时由 state 层补齐 id / createdAt / updatedAt */
export type TransferInput = Omit<Transfer, 'id' | 'createdAt' | 'updatedAt'>

/** 做T关联：一笔卖出 ←→ 一笔买入的份额 */
export interface TTrade extends EntityMeta {
  buyTransactionId: string
  sellTransactionId: string
  shares: number
}

/** 数据快照元信息：整库替换时用于版本比较，`revision` 每次变更 +1 */
export interface TradeState {
  schemaVersion: 2
  /** 本机设备 ID，合并后沿用本机 */
  deviceId: string
  /** 每次变更 +1，便于后续增量同步 */
  revision: number
  updatedAt: string
  accounts: Account[]
  stocks: Stock[]
  transactions: TransactionTrade[]
  tTrades: TTrade[]
  /**
   * 银证转账。按**可选集合**处理：本字段之前的版本写下的库与云端备份里没有这个键，
   * 读取侧一律 `?? []` 兜底，不因缺字段把整份数据判成非法。
   */
  transfers?: Transfer[]
  /** 账户费率配置，与账户一对一；同样按可选集合处理，读取侧 `?? []` */
  feeConfigs?: AccountFeeConfig[]
}

export function createEmptyState(deviceId = '', updatedAt = ''): TradeState {
  return {
    schemaVersion: 2,
    deviceId,
    revision: 0,
    updatedAt,
    accounts: [],
    stocks: [],
    transactions: [],
    tTrades: [],
    transfers: [],
    feeConfigs: [],
  }
}

/** 本笔交易费用（买入为负，卖出为正，股息为收入；负股息即费用） */
export function transactionCost(trade: TransactionTrade): number {
  if (trade.type === '股息') return trade.dividend ?? 0
  return -trade.price * trade.shares - trade.commission
}

/** 除权除息与风险标识：只在前缀位置剥离，避免误伤名称本身 */
const STOCK_NAME_PREFIXES = ['XD', 'XR', 'DR', '*ST', 'ST', 'N', 'C', 'U']

/**
 * 股票名称归一：剥离 XD / XR / DR / ST 等前缀。
 *
 * 放在领域模型里是因为两处都需要同一套归一：截图解析后的名称匹配，
 * 以及幂等键在无代码时的名称兜底。两份实现一旦漂移，
 * 就会出现「匹配到了这只股票，却按另一个键判重」的错位。
 */
export function normalizeStockName(raw: string): string {
  let name = raw.replace(/[\s　]/g, '').trim()
  let changed = true
  while (changed && name.length > 2) {
    changed = false
    for (const prefix of STOCK_NAME_PREFIXES) {
      if (name.startsWith(prefix)) {
        const rest = name.slice(prefix.length).replace(/^[-－—:：]/, '')
        if (rest.length >= 2) {
          name = rest
          changed = true
        }
      }
    }
  }
  return name
}

/**
 * 幂等键：把同一笔交易的字段规范化为字符串。
 * 价格保留两位，避免不同来源的浮点尾差导致重复判定失败。
 *
 * 第一个参数是**股票键**（见 `stockDedupeKey`），不是裸代码：
 * 无代码时用归一后的股票名兜底，否则两只都没有代码的股票会互相判重。
 *
 * **手续费不在键里**（ADR 0019）：它是唯一会「事后才到」的字段——收盘后导入时
 * 券商还没结算（费用列 `--`），次日才补上。若手续费参与身份，同一天先导后补
 * 会被当成两笔。代价是同日同价同量的两笔真实成交必然撞键，靠确认页手动勾回绕过。
 */
export function computeDedupeKey(
  stockKey: string,
  input: Pick<TransactionTrade, 'date' | 'type' | 'shares' | 'price' | 'dividend'>,
): string {
  if (input.type === '股息') {
    return [stockKey, input.date, input.type, input.shares, (input.dividend ?? 0).toFixed(2)].join('|')
  }
  return [stockKey, input.date, input.type, input.shares, input.price.toFixed(2)].join('|')
}

/**
 * 某账户内「活流水」的幂等键集合：判重的作用域口径。
 *
 * 导入计划（标疑似已导入）与批量入库（跳过撞键）共用这一份，
 * 两边各自拼一遍的话，同一条流水会在一边算重复、另一边算新。
 * 已写墓碑的流水不参与：删掉再导入应当能重新入账。
 */
export function accountLiveDedupeKeys(state: TradeState, accountId: string): Set<string> {
  const stockIds = new Set(
    state.stocks
      .filter((stock) => stock.accountId === accountId && !stock.deletedAt)
      .map((stock) => stock.id),
  )
  return new Set(
    state.transactions
      .filter((trade) => !trade.deletedAt && stockIds.has(trade.stockId))
      .map((trade) => trade.dedupeKey),
  )
}

/**
 * 交易字段的结构性校验：返回不合法原因（人话），合法时返回空数组。
 *
 * 导入计划（哪些行不能勾）与批量入库（哪些行跳过）共用这一份判据——
 * 两边各写一套的话，会出现「确认页让勾、入库却拒收」的错位。
 */
export function tradeFieldIssues(
  input: Pick<TransactionTrade, 'date' | 'type' | 'price' | 'shares' | 'commission' | 'dividend'>,
): string[] {
  const issues: string[] = []
  if (!isValidDateString(input.date)) issues.push('交易日期不合法')
  if (!Number.isFinite(input.commission) || input.commission < 0) issues.push('手续费不合法')
  if (!Number.isFinite(input.shares)) {
    issues.push('股数不合法')
    return issues
  }
  if (input.type === '股息') {
    // 股息行的价格列是分红参数，不参与成交；只看金额与股数
    if (input.shares !== 0) issues.push('股息行的股数必须为 0')
    if (!Number.isFinite(input.dividend ?? NaN)) issues.push('股息金额缺失')
    return issues
  }
  if (!Number.isFinite(input.price) || input.price <= 0) issues.push('价格不合法')
  if (input.shares === 0) issues.push('股数不能为 0')
  if (input.type === '买入' && input.shares < 0) issues.push('买入的股数必须为正')
  if (input.type === '卖出' && input.shares > 0) issues.push('卖出的股数必须为负')
  return issues
}

/**
 * 股票键：幂等键里代表「是哪只股票」的那一段。
 *
 * 代码优先，代码为空时用归一后的名称兜底——代码是截图上可能读不到的字段，
 * 而空字符串会让所有无代码股票的相同交易撞在一起。
 */
export function stockDedupeKey(stock: Pick<Stock, 'name' | 'code'>): string {
  const code = stock.code.trim()
  return code !== '' ? code : normalizeStockName(stock.name)
}

/** 新增交易时由 state 层补齐 id / createdAt / updatedAt / source / dedupeKey */
export type TransactionInput = Omit<
  TransactionTrade,
  'id' | 'createdAt' | 'updatedAt' | 'dedupeKey' | 'source'
> & {
  source?: TransactionSource
  dedupeKey?: string
}

export type StockInput = Omit<Stock, 'id' | 'createdAt' | 'updatedAt'>

export type TTradeInput = Omit<TTrade, 'id' | 'createdAt' | 'updatedAt'>

/**
 * 批量入库的一笔：确认页上被勾选、编辑完的待确认笔。
 *
 * 不带 id / dedupeKey / createdAt：这些都归入库入口生成，
 * 页面不参与幂等键的拼装，否则页面一改口径就会与单笔新增分叉。
 */
export interface BatchTradeDraft {
  /** 确认页已指定股票时直接挂过去；缺省按名称在账户内新建或复用 */
  stockId?: string
  /** 归一后的股票名称，用于复用与新建 */
  stockName: string
  /** 截图上读到的代码，可为空 */
  stockCode?: string
  /** 交易日期 yyyy-MM-dd */
  date: string
  /** 成交时间 HH:mm:ss */
  time?: string
  type: TransactionKind
  price: number
  shares: number
  commission: number
  dividend?: number
  note?: string
  /** 溯源：批次标识由入库入口统一补齐，必填以免丢批次线索 */
  sourceRef: Omit<SourceRef, 'batchId'>
  /** 来源标识，缺省 ocr */
  source?: TransactionSource
  /**
   * 允许与库内已有流水撞键仍入库：确认页把「疑似已导入」的行手动勾回来时用。
   * 同批内撞键仍按截图重叠合并，这个开关不管。
   */
  allowDuplicate?: boolean
}

export interface BatchIngestInput {
  accountId: string
  trades: BatchTradeDraft[]
  /** 批次标识，缺省由入库入口生成 */
  batchId?: string
}

/**
 * 跳过原因：
 * - `merged`：与本批前面某笔撞键，视为截图重叠，已合并为一条
 * - `duplicate`：与库内已有流水撞键，疑似已经导入过
 * - `invalid`：字段本身不合法
 */
export type BatchSkipReason = 'merged' | 'duplicate' | 'invalid'

export interface BatchSkip {
  /** 在本次输入 trades 中的下标 */
  index: number
  reason: BatchSkipReason
  /** 直接给人看的原因，结果页不必再翻译一遍 */
  detail: string
}

export interface BatchIngestResult {
  /** 本次调用产出的完整状态；一笔都没入库时原样返回入参状态 */
  state: TradeState
  batchId: string
  /** 本批新写入的流水，顺序与输入一致 */
  inserted: TransactionTrade[]
  /** 本批新建的股票，同一只只出现一次 */
  createdStocks: Stock[]
  skipped: BatchSkip[]
}
