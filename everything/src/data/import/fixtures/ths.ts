import type { OcrLine } from '../types'

function line(text: string, x: number, y: number, width = 80, height = 20, confidence = 0.95): OcrLine {
  return { text, x, y, width, height, confidence }
}

/** 表头 + 账户头 + 月份分组；后续行接在 y=160 起 */
export function baseHeader(): OcrLine[] {
  return [
    line('浙商证券 *4768', 10, 60, 160),
    line('操作', 10, 100, 40),
    line('价格/数量', 150, 100, 80),
    line('金额/费用', 280, 100, 80),
    line('2026-10', 10, 130, 80),
  ]
}

/** 生成一条两行三列的行块；缺省值传 null 表示该字段被截断 */
export function rowBlock(
  y: number,
  col1: [string, string],
  col2: [string | null, string | null],
  col3: [string | null, string | null],
): OcrLine[] {
  const out: OcrLine[] = [line(col1[0], 10, y, 200)]
  if (col2[0]) out.push(line(col2[0], 150, y))
  if (col3[0]) out.push(line(col3[0], 280, y))
  out.push(line(col1[1], 10, y + 20, 200))
  if (col2[1]) out.push(line(col2[1], 150, y + 20))
  if (col3[1]) out.push(line(col3[1], 280, y + 20))
  return out
}

export function buyFixture(): OcrLine[] {
  return [...baseHeader(), ...rowBlock(160, ['证券买入-工商银行', '买 10-23 09:49'], ['8.500', '1000'], ['-8,505.09', '5.09'])]
}

export function sellFixture(): OcrLine[] {
  return [...baseHeader(), ...rowBlock(160, ['卖出-贵州茅台', '卖 10-22 14:05'], ['1,500.000', '100'], ['149,995.00', '5.00'])]
}

export function dividendFixture(): OcrLine[] {
  return [...baseHeader(), ...rowBlock(160, ['股息入账-工商银行', '红 10-20 16:00'], ['8.580', '0'], ['166.21', null])]
}

export function taxFixture(): OcrLine[] {
  return [...baseHeader(), ...rowBlock(160, ['股息红利税补缴-工商银行', '红 10-20 16:00'], ['0', '0'], ['-16.89', null])]
}

export function transferFixture(): OcrLine[] {
  return [...baseHeader(),
    ...rowBlock(160, ['银行转存', '银 10-19 09:00'], ['0', '0'], ['50,000.00', null]),
    ...rowBlock(220, ['银行转取', '银 10-19 10:00'], ['0', '0'], ['-20,000.00', null]),
  ]
}

export function ipoFixture(): OcrLine[] {
  return [...baseHeader(), ...rowBlock(160, ['申购配号-某新股', '新 10-18 09:30'], ['12.000', '1000'], ['12,000.00', null])]
}

export function truncatedFixture(): OcrLine[] {
  // 金额列缺失（截图底部被截断）
  return [...baseHeader(), ...rowBlock(160, ['证券买入-平安银行', '买 10-17 10:00'], ['10.000', '500'], [null, null])]
}

/**
 * 表头缺「操作」列，且股数被切进金额列：审计里那张整图 0 笔的截图。
 *
 * 表头只剩「价格/数量」「金额/费用」，`findHeaderAnchors` 拿不到三列锚点；
 * 按流水行推断时，价格（150）与股数（200）之间那处空白被当成列间空白，
 * 分界落到 175，股数整列（200）被推进金额列，价格列只剩价格一行。
 * 每行都凑不齐「价格 + 数量」，于是整张图 0 笔。
 * 按图宽比例的兜底列宽（36% / 66% → 144 / 264）反而能把价格与股数都接住。
 */
export function missingOperationHeaderFixture(): OcrLine[] {
  const row = (
    y: number,
    op: string,
    when: string,
    price: string,
    shares: string,
    amount: string,
    fee: string,
  ): OcrLine[] => [
    line(op, 10, y, 200),
    line(price, 150, y),
    line(amount, 280, y),
    line(when, 10, y + 20, 200),
    line(shares, 200, y + 20),
    line(fee, 280, y + 20),
  ]
  return [
    line('浙商证券 *4768', 10, 60, 160),
    line('价格/数量', 150, 100, 80),
    line('金额/费用', 280, 100, 80),
    line('2026-10', 10, 130, 80),
    ...row(160, '证券买入-工商银行', '买 10-23 09:49', '8.500', '1000', '-8,505.09', '5.09'),
    ...row(220, '证券卖出-贵州茅台', '卖 10-22 14:05', '1,500.000', '100', '149,995.00', '5.00'),
  ]
}

/**
 * 列全挤在一处、表头也漏读：相邻 x 都短于列间距下限，连一簇都分不出来，
 * 推断不出来就只能按图宽比例兜底，并标「列位不可信」。这种图本来就不该装作读懂了。
 */
export function crowdedColumnsFixture(): OcrLine[] {
  const row = (y: number, op: string, when: string, price: string, shares: string, amount: string, fee: string): OcrLine[] => [
    line(op, 10, y, 200),
    line(price, 20, y),
    line(amount, 32, y),
    line(when, 10, y + 20, 200),
    line(shares, 20, y + 20),
    line(fee, 32, y + 20),
  ]
  return [
    line('浙商证券 *4768', 10, 60, 160),
    line('2026-10', 10, 130, 80),
    ...row(160, '证券买入-工商银行', '买 10-23 09:49', '8.500', '1000', '-8,505.09', '5.09'),
    ...row(220, '证券卖出-贵州茅台', '卖 10-22 14:05', '1,500.000', '100', '149,995.00', '5.00'),
  ]
}

/**
 * 真机（Android + ML Kit，长边压到 2000 → 900×2000）读万联对账单的原始行坐标。
 *
 * 表头被读成「|价榕/数量 金额/費用0)」——两列并成一行、价格还读成「价榕」，锚点全落空；
 * 流水行里操作名顶格在 x≈42，下面那行的日期缩进到 x≈98，这 56px 在 900 宽的图上足以
 * 另起一簇，被当成列分界后价格列（x≈480–515）整列推进金额列，整张图一笔也解不出。
 * 这份坐标用来锁住「按最大的两处空白定分界」的推断。
 */
export function wanlianDeviceFixture(): OcrLine[] {
  return [
    line('对账单', 368, 124, 156, 44),
    line('|操作', 42, 858, 66, 32),
    line('|价榕/数量 金额/費用0)', 422, 858, 460, 33),
    // 12-04 09:31 买入 工商银行 9.020 × 2500，金额格多印了一位小数
    line('买入-工商银行', 43, 1466, 253, 37),
    line('12-04 09:31', 99, 1521, 200, 35),
    line('9.020', 480, 1462, 92, 32),
    line('2500', 491, 1521, 82, 30),
    line('22,550.002', 670, 1464, 188, 34),
    // 12-03 09:42 证券买入-工商银行 9.100 × 2400，费用单列 1.75
    line('证券买入-工商银行', 42, 1609, 285, 31),
    line('12-03 09:42', 99, 1662, 198, 35),
    line('9.100', 481, 1605, 91, 30),
    line('2400', 491, 1662, 82, 30),
    line('-21,841.75', 670, 1605, 189, 34),
    line('1.75', 790, 1663, 69, 29),
    // 12-03 09:35 证券卖出-工商银行 9.170 × 1400，日期行上带着「更」字图标
    line('证券卖出-工商银行', 42, 1750, 285, 31),
    line('更12-03 09:35', 36, 1802, 270, 35),
    line('9.170', 481, 1746, 92, 30),
    line('1400', 493, 1801, 79, 31),
    line('12,830.55', 695, 1746, 164, 33),
    line('7.45', 788, 1803, 70, 30),
  ]
}

/**
 * 审计里 10 笔「千分位被读成小数点」的真实样本：金额字符串按 OCR 原文保留，
 * 期望值按截图上的真实金额写出。其中 `22.550.002` 是金额与费用被粘在一起
 * （真实金额 22,550.00、费用 2），归一时按同一形状判断还原。
 */
export interface MisreadAmountSample {
  date: string
  time: string
  type: '买入' | '卖出'
  price: string
  shares: string
  amount: string
  fee: string | null
  expectedAmount: number
  expectedCommission: number
}

export const misreadAmountSamples: MisreadAmountSample[] = [
  { date: '2026-09-10', time: '13:32', type: '买入', price: '83.950', shares: '200', amount: '-16.795.17', fee: '5.17', expectedAmount: 16795.17, expectedCommission: 5.17 },
  { date: '2026-10-20', time: '10:19', type: '买入', price: '24.690', shares: '300', amount: '-7.412.07', fee: '5.07', expectedAmount: 7412.07, expectedCommission: 5.07 },
  { date: '2026-10-26', time: '09:51', type: '买入', price: '22.370', shares: '200', amount: '-4.479.04', fee: '5.04', expectedAmount: 4479.04, expectedCommission: 5.04 },
  { date: '2026-11-19', time: '09:42', type: '买入', price: '79.450', shares: '100', amount: '-7.945.64', fee: '0.64', expectedAmount: 7945.64, expectedCommission: 0.64 },
  // 金额格多出第三位小数（万联那批图）：金额仍是 22,550.00，多出的 2 不是费用——费用格是 `—`
  { date: '2026-12-04', time: '09:31', type: '买入', price: '9.020', shares: '2500', amount: '22.550.002', fee: null, expectedAmount: 22550, expectedCommission: 0 },
  { date: '2026-12-03', time: '09:42', type: '买入', price: '9.100', shares: '2400', amount: '-21.841.75', fee: '1.75', expectedAmount: 21841.75, expectedCommission: 1.75 },
  { date: '2026-11-27', time: '13:22', type: '卖出', price: '75.050', shares: '100', amount: '7.500.65', fee: '4.35', expectedAmount: 7500.65, expectedCommission: 4.35 },
  { date: '2026-10-30', time: '09:40', type: '买入', price: '81.440', shares: '200', amount: '-16.293.16', fee: '5.16', expectedAmount: 16293.16, expectedCommission: 5.16 },
  { date: '2026-12-04', time: '11:09', type: '买入', price: '72.940', shares: '100', amount: '-7.294.58', fee: '0.58', expectedAmount: 7294.58, expectedCommission: 0.58 },
  // 审计里同一笔在另一张截图上的重复，10 笔样本里占两行
  { date: '2026-12-03', time: '09:42', type: '买入', price: '9.100', shares: '2400', amount: '-21.841.75', fee: '1.75', expectedAmount: 21841.75, expectedCommission: 1.75 },
]

export function misreadAmountsFixture(): OcrLine[] {
  return [
    ...baseHeader(),
    ...misreadAmountSamples.flatMap((sample, index) =>
      rowBlock(
        160 + index * 70,
        [`证券${sample.type}-工商银行`, `${sample.type === '买入' ? '买' : '卖'} ${sample.date.slice(5)} ${sample.time}`],
        [sample.price, sample.shares],
        [sample.amount, sample.fee],
      ),
    ),
  ]
}

/** 审计里只有 `MM-DD`、没有时间的红利税补缴行 */
export function taxWithoutTimeFixture(): OcrLine[] {
  return [
    ...baseHeader(),
    ...rowBlock(160, ['股息红利税补缴-工商银行', '06-30'], ['0', '0'], ['-4.24', '0.0']),
  ]
}

/** 真机把「缴」拆成「纟」「敫」两个部件 */
export function splitGlyphTaxFixture(): OcrLine[] {
  return [
    ...baseHeader(),
    ...rowBlock(160, ['股息红利税补纟敫-工商银行', '红 06-30 10:20'], ['0', '0'], ['-11.82', '0.0']),
  ]
}

/**
 * 审计里连着三行的税补缴：一行带时间、一行只有日期、第三行的「缴」整个没读出来。
 *
 * 旧实现的行块最多三带：第二行的行块会把第三行的名字带吞进去，第三行只剩日期带，
 * 操作列匹配不到操作名，于是无声消失，连跳过记录都没有。
 */
export function cappedTaxRowsFixture(): OcrLine[] {
  return [
    ...baseHeader(),
    ...rowBlock(160, ['证券买入-工商银行', '买 06-30 10:31'], ['7.100', '1000'], ['-7,105.07', '5.07']),
    ...rowBlock(230, ['股息红利税补缴-工商银行', '红 06-30 16:00'], ['0', '0'], ['-1.00', '0.0']),
    ...rowBlock(300, ['股息红利税补缴-工商银行', '06-30'], ['0', '0'], ['-11.82', '0.0']),
    ...rowBlock(370, ['股息红利税补-工商银行', '06-30'], ['0', '0'], ['-5.07', '0.0']),
  ]
}

/** 末字「缴」整个没读出来的两行税补缴：仍要认成税补缴（ADR/spec 的漏字容忍），不许掉进未归属行 */
export function truncatedTaxPairFixture(): OcrLine[] {
  return [
    ...baseHeader(),
    ...rowBlock(160, ['证券买入-工商银行', '买 06-30 10:31'], ['7.100', '1000'], ['-7,105.07', '5.07']),
    ...rowBlock(230, ['股息红利税补-工商银行', '10-30'], ['0', '0'], ['-30.22', '0.0']),
    ...rowBlock(300, ['股息红利税补-工商银行', '10-30'], ['0', '0'], ['-1.51', '0.0']),
  ]
}

/** 相邻两行都认不出（操作名不在关键词表里）：必须各留一条未归属行，不能并成一条 */
export function lostRowsPairFixture(): OcrLine[] {
  return [
    ...baseHeader(),
    ...rowBlock(160, ['证券买入-工商银行', '买 06-30 10:31'], ['7.100', '1000'], ['-7,105.07', '5.07']),
    ...rowBlock(230, ['融资利息-工商银行', '10-30'], ['0', '0'], ['-30.22', '0.0']),
    ...rowBlock(300, ['融资利息-工商银行', '10-30'], ['0', '0'], ['-1.51', '0.0']),
  ]
}

/** 说明性横幅带日期、但没有金额：不是流水行，不该被记成未归属行 */
export function dateRangeBannerFixture(): OcrLine[] {
  return [
    ...baseHeader(),
    ...rowBlock(160, ['证券买入-工商银行', '买 10-23 09:49'], ['8.500', '1000'], ['-8,505.09', '5.09']),
    line('仅有2026-11-01至2026-12-06的数据。', 10, 260, 320),
  ]
}

/** 日期格读成月份格式或非法日月：解析层不能猜出一个荒谬的日期 */
export function badDateFixture(when: string): OcrLine[] {
  return [
    ...baseHeader(),
    ...rowBlock(160, ['证券买入-工商银行', when], ['8.500', '1000'], ['-8,505.09', '5.09']),
  ]
}

/**
 * 国债逆回购：名称形如 `GC001`、`R-001`，或名称位置直接被读成 204xxx / 1318xx 代码。
 * 第一行是审计里的真实样本（价格 1.200、数量 280、金额 336.00）。
 */
export function reverseRepoFixture(): OcrLine[] {
  return [
    ...baseHeader(),
    ...rowBlock(160, ['卖出-GC001', '卖 12-04 11:13'], ['1.200', '280'], ['336.00', '--']),
    ...rowBlock(230, ['买入-R-001', '买 12-04 11:20'], ['1.000', '100'], ['100.00', '--']),
    ...rowBlock(300, ['卖出-204001', '卖 12-04 11:30'], ['1.000', '50'], ['50.00', '--']),
    ...rowBlock(370, ['卖出-131880', '卖 12-04 11:40'], ['1.000', '20'], ['20.00', '--']),
    // 普通卖出不能被一起误丢
    ...rowBlock(440, ['卖出-工商银行', '卖 12-04 13:00'], ['9.060', '2500'], ['22,650.00', '5.00']),
  ]
}

/** 金额确实对不上：截图 8,600 而「价格 × 股数 + 手续费」只有 8,505.09 */
export function amountMismatchFixture(): OcrLine[] {
  return [
    ...baseHeader(),
    ...rowBlock(160, ['证券买入-工商银行', '买 10-23 09:49'], ['8.500', '1000'], ['-8,600.00', '5.09']),
  ]
}

/** 跨年：月份分组切换后，行内年份必须跟随所属分组 */
export function crossYearFixture(): OcrLine[] {
  return [
    ...baseHeader(),
    ...rowBlock(160, ['证券买入-工商银行', '买 12-31 14:00'], ['8.500', '100'], ['-855.00', '5.00']),
    line('2027-01', 10, 220, 80),
    ...rowBlock(250, ['卖出-工商银行', '卖 01-04 10:00'], ['8.600', '100'], ['855.00', '5.00']),
  ]
}
