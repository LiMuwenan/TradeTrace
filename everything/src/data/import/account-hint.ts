/**
 * 截图头部读到的账户信息 vs 当前账户：只用来提示「可能进错账户了」，不参与匹配、不拦截入库。
 *
 * 同花顺抬头长这样：「浙商证券 *4768」。拆成券商核心名（去掉「股份有限公司」「证券」这类后缀）
 * 与账号尾号，两者任一出现在账户名里就算对得上——用户给账户起名的方式各不相同（「浙商」「浙商证券」「浙商 4768」）。
 */

export type AccountHintStatus = 'unknown' | 'match' | 'mismatch'

/** 券商名里对区分没帮助的通名后缀，从长到短剥 */
const BROKER_SUFFIXES = ['股份有限公司', '有限责任公司', '有限公司', '证券公司', '证券']

export interface ParsedAccountHint {
  /** 剥掉通名后的券商核心名；读不到为 '' */
  broker: string
  /** 账号尾号（3–4 位）；读不到为 '' */
  tail: string
}

function stripSuffixes(name: string): string {
  let value = name.trim()
  for (const suffix of BROKER_SUFFIXES) {
    if (value.endsWith(suffix)) value = value.slice(0, -suffix.length)
  }
  return value.trim()
}

/** 「浙商证券 *4768」「浙商证券4768」「*4768」都能拆；拆不出东西时两个字段都为 '' */
export function parseAccountHint(hint: string): ParsedAccountHint {
  const text = hint.replace(/\s+/g, ' ').trim()
  if (!text) return { broker: '', tail: '' }
  const matched = text.match(/(\d{3,4})\s*$/)
  const tail = matched ? matched[1] : ''
  const head = tail ? text.slice(0, text.length - matched![0].length) : text
  const broker = stripSuffixes(head.replace(/[*＊·•]/g, ' '))
  return { broker, tail }
}

/** 券商/机构的通名：没有尾号时，抬头里得出现其中之一才当成账户信息 */
const INSTITUTION = /证券|期货|基金|银行|信托/

/**
 * 三态：读不到截图账户信息、或账户名为空时是 `unknown`（不提示）；
 * 尾号命中、或账户名没写尾号但券商核心名命中，都是 `match`；其余为 `mismatch`。
 *
 * 尾号优先：同一个券商下常有两个账户，用户靠尾号区分（「浙商 1111」「浙商 4768」），
 * 这时券商同名不能算对得上，否则进错账户还会被告知「一致」。
 * 只有既没有尾号、又不像机构名的文本（如页脚「资金流水」）时按 unknown 处理，避免把噪声当券商去比。
 */
export function accountHintStatus(accountName: string, hint: string): AccountHintStatus {
  if (!accountName.trim() || !hint.trim()) return 'unknown'
  const { broker, tail } = parseAccountHint(hint)
  if (!tail && !INSTITUTION.test(hint)) return 'unknown'
  if (!broker && !tail) return 'unknown'

  if (tail) {
    if (accountName.includes(tail)) return 'match'
    // 账户名自带另一个尾号：以尾号为准，不再看券商
    if (/\d{3,6}/.test(accountName)) return 'mismatch'
  }
  if (broker && accountName.includes(broker)) return 'match'
  return 'mismatch'
}
