import type { OcrLine } from '../types'

/**
 * 万联证券对账单（1260×2800 原图坐标）的真实版面。
 *
 * 这个版式与浙商样本的差别正是解析层踩过的坑：
 * - 「价格/数量」「金额/费用」是合并表头，数量与费用右对齐在合并列的最右侧；
 * - 表头是浅灰小字，压缩到 900 宽后 ML Kit 常常整行漏读。
 *
 * 所以下面的样本按「读到表头」与「表头整行漏读」两种情形各给一份，
 * 两种情形都必须解析出同样 7 笔。
 */

function line(
  text: string,
  x: number,
  y: number,
  width: number,
  height: number,
  confidence = 0.95,
): OcrLine {
  return { text, x, y, width, height, confidence }
}

/** 页面顶部的账户头与筛选横幅：横幅里带「买入/卖出」字样，不能被当成表头或流水行 */
function chrome(): OcrLine[] {
  return [
    line('11:49', 60, 30, 90, 34),
    line('万联证券 **2136', 430, 120, 280, 44),
    line(
      '当前页面处于已筛选中，按类型筛选了“买入”、“卖出”、“新股新债”、“银证转账”、“分红派息”。',
      20,
      215,
      1210,
      40,
    ),
    line('本月', 300, 430, 80, 40),
    line('近三月', 420, 430, 110, 40),
    line('近半年', 560, 430, 110, 40),
    line('今年', 700, 430, 80, 40),
    line('全部', 820, 430, 80, 40),
    line('自定义', 940, 430, 110, 40),
  ]
}

/** 表头三列（浅灰小字）：压缩后会被整行漏读，单独给出去掉它的版本 */
export function wanlianHeader(): OcrLine[] {
  return [
    line('操作', 50, 1190, 110, 38),
    line('价格/数量', 570, 1190, 240, 38),
    line('金额/费用', 930, 1190, 240, 38),
  ]
}

/** 一个月分组行：右侧的上证指数涨跌与流水无关 */
function monthRow(): OcrLine[] {
  return [
    line('^ 2026-12', 100, 1334, 190, 39),
    line('171.07', 458, 1334, 110, 39),
    line('0.14%', 672, 1334, 110, 39),
    line('上证 -0.91%', 890, 1334, 230, 39),
  ]
}

/** 一条两行式流水：操作+价格+金额在上，方向标签+日期+数量+费用在下 */
function rowBlock(
  y: number,
  op: [string, number, number],
  price: string,
  amount: string,
  tag: string,
  when: string,
  shares: string,
  fee: string,
): OcrLine[] {
  return [
    line(op[0], op[1], y, op[2], 46),
    line(price, 673, y, 128, 46),
    line(amount, 940, y, 200, 46),
    line(tag, 76, y + 80, 14, 34),
    line(when, 100, y + 80, 290, 34),
    line(shares, 690, y + 80, 111, 34),
    line(fee, 1143, y + 80, 57, 34),
  ]
}

function rows(): OcrLine[] {
  return [
    ...rowBlock(1460, ['卖出-GC001', 60, 295], '1.200', '336.00', '卖', '12-04 11:13', '280', '--'),
    ...rowBlock(1656, ['买入-比亚迪', 60, 296], '72.940', '7,294.00', '买', '12-04 11:09', '100', '--'),
    ...rowBlock(1853, ['卖出-工商银行', 60, 353], '9.060', '22,650.00', '卖', '12-04 11:03', '2500', '--'),
    ...rowBlock(2050, ['买入-工商银行', 60, 353], '9.020', '22,550.00', '买', '12-04 09:31', '2500', '--'),
    ...rowBlock(2248, ['证券买入-工商银行', 60, 413], '9.100', '-21,841.75', '买', '12-03 09:42', '2400', '1.75'),
    ...rowBlock(2444, ['证券卖出-工商银行', 60, 413], '9.170', '12,830.55', '卖', '12-03 09:46', '1400', '7.45'),
    ...rowBlock(2641, ['证券卖出-工商银行', 60, 413], '9.070', '13,597.11', '卖', '12-03 09:40', '1500', '7.45'),
  ]
}

/** 表头读到了：浙商同一套版式，表头锚点可用 */
export function wanlianFixture(): OcrLine[] {
  return [...chrome(), ...wanlianHeader(), ...monthRow(), ...rows()]
}

/** 表头整行漏读（压缩到 900 宽后真机上就是这样）：只能靠流水行自身的列位置对齐 */
export function wanlianNoHeaderFixture(): OcrLine[] {
  return [...chrome(), ...monthRow(), ...rows()]
}

/**
 * 真机上 `--` 常常整格没读出来：同一批图的费用格是空白。
 * 与 `wanlianFixture()` 的区别只在「费用缺失的形态」，用来验证两种文案分得开。
 */
export function wanlianBlankFeeFixture(): OcrLine[] {
  return wanlianFixture().filter((line) => line.text !== '--')
}
