#!/usr/bin/env node
/**
 * 旧版库（`t_*` 表结构）→ 新版库（schema v3）一次性转换器。
 *
 * 背景：`35343e2` 之前那一版 App 用的是 `t_accounts / t_stocks / t_transaction_trades /
 * t_trades` 这套表，还带一个密码管理模块（`t_password_account`）。新版换了模型
 * （`accounts / stocks / transactions / t_trades / transfers / account_fees` + `meta`），
 * 主键从自增整数换成 UUID，旧 ID 记在 `legacy_id` 里。两边表名字段都不通用，
 * 不能直接覆盖，必须先转。
 *
 * 这个脚本只做「数据搬运」，规则与 `src/data/migrate.ts` 的 v1→v2 迁移保持一致：
 * - ID 用 `createStableId('v1:<kind>:<legacyId>')`，同一份旧数据在哪台设备上转都得到同一个 UUID；
 * - `dedupe_key` 用 `computeDedupeKey(code, tx)`，与新增交易时的算法相同；
 * - 建表语句直接从 `src/data/db/schema.ts` 里读，不复制一份 DDL。
 *
 * 用法（Node 22，需要开 node:sqlite）：
 *   node --experimental-sqlite scripts/convert-legacy-sqlite.mjs <旧库.sqlite> [选项]
 *
 * 选项：
 *   -o, --out <路径>     输出文件，默认与旧库同目录的 `<名字>.converted.sqlite`
 *       --revision <n>  写入 meta 的 revision，默认 1000（要高于本机，覆盖确认框才会出现）
 *       --device-id <s> 写入 meta 的 device_id，默认 `legacy-import`（App 打开时会自动换成本机 ID）
 *       --force         输出文件已存在时覆盖
 */

import { DatabaseSync } from 'node:sqlite'
import { existsSync, readFileSync, unlinkSync } from 'node:fs'
import { basename, dirname, extname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url))
const SCHEMA_PATH = join(SCRIPT_DIR, '..', 'src', 'data', 'db', 'schema.ts')

/** 旧库必须有的表；缺一张就说明这不是那一版的库 */
const REQUIRED_LEGACY_TABLES = ['t_accounts', 't_stocks', 't_transaction_trades', 't_trades']

/**
 * 建表语句与版本号从 `schema.ts` 现读，避免脚本里另存一份会过期的 DDL。
 * `DDL` 是纯 SQL 的模板字符串，内部没有反引号，所以按反引号截取是安全的。
 */
function readSchemaModule() {
  const source = readFileSync(SCHEMA_PATH, 'utf8')
  // 反引号之内没有反引号，直接截到下一个反引号即可（不依赖换行符，仓库里是 CRLF）
  const ddl = source.match(/export const DDL = `([\s\S]*?)`/)?.[1]
  const version = Number(source.match(/export const SCHEMA_VERSION = (\d+)/)?.[1])
  if (!ddl || !Number.isFinite(version)) {
    throw new Error(`无法从 ${SCHEMA_PATH} 读到 DDL 或 SCHEMA_VERSION`)
  }
  return { ddl, version }
}

function formatUuid(hex) {
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}

function fnv1a(text, seed) {
  let hash = seed >>> 0
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i)
    hash = Math.imul(hash, 0x01000193) >>> 0
  }
  return hash >>> 0
}

/**
 * 与 `src/data/ids.ts` 的 `createStableId` 逐字一致。
 *
 * 不能改算法：同一笔旧数据在 A 端和 B 端各自转换时，必须得到同一个 UUID，
 * 否则同步过来会被当成两条不同的记录。`scripts/convert-legacy-sqlite.test.mjs`
 * 里有一条测试盯着它和 App 内的实现相等。
 */
export function stableId(scope) {
  const chunks = []
  for (let index = 0; index < 4; index += 1) {
    const seed = (0x811c9dc5 ^ Math.imul(index + 1, 0x9e3779b1)) >>> 0
    chunks.push(fnv1a(`${scope}#${index}`, seed).toString(16).padStart(8, '0'))
  }

  let hex = chunks.join('')
  hex = `${hex.slice(0, 12)}5${hex.slice(13)}`
  hex = `${hex.slice(0, 16)}${'89ab'[parseInt(hex[16], 16) % 4]}${hex.slice(17)}`

  return formatUuid(hex)
}

/** 与 `src/data/types.ts` 的 `computeDedupeKey` 逐字一致 */
export function dedupeKey(code, tx) {
  if (tx.type === '股息') {
    return [code, tx.date, tx.type, tx.shares, (tx.dividend ?? 0).toFixed(2)].join('|')
  }
  return [code, tx.date, tx.type, tx.shares, tx.price.toFixed(2), tx.commission.toFixed(2)].join('|')
}

function asNumber(value, fallback = 0) {
  const num = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(num) ? num : fallback
}

/** 旧库的 type 与新版 CHECK 恰好同名，但仍兜一道：脏值按买入处理 */
function asKind(value) {
  return value === '卖出' || value === '股息' ? value : '买入'
}

function asText(value, fallback = '') {
  return typeof value === 'string' ? value : fallback
}

function optionalNumber(value) {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function optionalText(value) {
  return typeof value === 'string' && value ? value : null
}

/**
 * 转换成新库。返回统计与被跳过的行，调用方决定怎么展示。
 *
 * `node:sqlite` 默认不开外键，写入阶段不做 FK 校验；转换完再统一跑
 * `PRAGMA foreign_key_check`，有问题一次性报出来，而不是写到一半炸掉。
 */
export function convertLegacyDatabase({ sourcePath, targetPath, revision = 1000, deviceId = 'legacy-import', now }) {
  const { ddl, version } = readSchemaModule()
  const stamp = new Date(now ?? Date.now()).toISOString()

  const source = new DatabaseSync(sourcePath, { readOnly: true })
  try {
    const tables = source
      .prepare("SELECT name FROM sqlite_master WHERE type = 'table'")
      .all()
      .map((row) => row.name)
    if (tables.includes('meta')) {
      throw new Error('这份库已经有 meta 表，说明它已经是新版库，不需要转换')
    }
    const missing = REQUIRED_LEGACY_TABLES.filter((name) => !tables.includes(name))
    if (missing.length > 0) {
      throw new Error(`不是那一版的库：缺少 ${missing.join('、')}（现有 ${tables.join('、')}）`)
    }

    const target = new DatabaseSync(targetPath)
    try {
      target.exec(ddl)
      target.exec(`PRAGMA user_version = ${version}`)
      // 与 App 一致：不启用 WAL，单文件即完整真相（上传时不需要 checkpoint 附属文件）
      target.exec('PRAGMA journal_mode = DELETE')

      const skipped = { transactions: [], tTrades: [] }
      const accountIds = new Map()
      const stockIds = new Map()
      const stockCodes = new Map()
      const transactionIds = new Map()

      const insertAccount = target.prepare(
        `INSERT INTO accounts (id, name, created_at, updated_at, deleted_at, legacy_id)
         VALUES (?, ?, ?, ?, NULL, ?)`,
      )
      const insertStock = target.prepare(
        `INSERT INTO stocks (id, account_id, name, code, created_at, updated_at, deleted_at, legacy_id)
         VALUES (?, ?, ?, ?, ?, ?, NULL, ?)`,
      )
      const insertTransaction = target.prepare(
        `INSERT INTO transactions (
           id, stock_id, date, time, price, shares, commission, type, dividend,
           source, source_ref, dedupe_key,
           expected_range, expected_buy_low, expected_buy_high, expected_sell_low, expected_sell_high,
           note, created_at, updated_at, deleted_at, legacy_id
         ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, 'import', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)`,
      )
      const insertTTrade = target.prepare(
        `INSERT INTO t_trades (id, buy_transaction_id, sell_transaction_id, shares, created_at, updated_at, deleted_at, legacy_id)
         VALUES (?, ?, ?, ?, ?, ?, NULL, ?)`,
      )
      const insertMeta = target.prepare(
        'INSERT INTO meta (id, device_id, revision, updated_at) VALUES (1, ?, ?, ?)',
      )

      target.exec('BEGIN')
      try {
        for (const row of source.prepare('SELECT * FROM t_accounts ORDER BY id').all()) {
          const legacyId = asNumber(row.id, NaN)
          if (!Number.isFinite(legacyId)) continue
          const createdAt = asText(row.created_at, stamp)
          const id = stableId(`v1:account:${legacyId}`)
          accountIds.set(legacyId, id)
          insertAccount.run(id, asText(row.name), createdAt, createdAt, legacyId)
        }

        for (const row of source.prepare('SELECT * FROM t_stocks ORDER BY id').all()) {
          const legacyId = asNumber(row.id, NaN)
          if (!Number.isFinite(legacyId)) continue
          const accountId = accountIds.get(asNumber(row.account_id, NaN))
          // 账户缺失就整只股票跳过：挂空账的股票在新库里过不了外键
          if (!accountId) continue
          const createdAt = asText(row.created_at, stamp)
          const id = stableId(`v1:stock:${legacyId}`)
          stockIds.set(legacyId, id)
          stockCodes.set(id, asText(row.code))
          insertStock.run(id, accountId, asText(row.name), asText(row.code), createdAt, createdAt, legacyId)
        }

        for (const row of source.prepare('SELECT * FROM t_transaction_trades ORDER BY id').all()) {
          const legacyId = asNumber(row.id, NaN)
          if (!Number.isFinite(legacyId)) continue
          const stockId = stockIds.get(asNumber(row.stock_id, NaN))
          if (!stockId) {
            // 旧库里被删掉的股票留下的流水（真实案例：早期测试数据）。
            // 新库外键挂不上，App 写库时也会按孤儿剪掉，所以跳过并如实报告。
            skipped.transactions.push({
              legacyId,
              stockId: asNumber(row.stock_id, NaN),
              date: asText(row.date),
              type: asKind(row.type),
              shares: asNumber(row.shares),
              price: asNumber(row.price),
            })
            continue
          }
          const date = asText(row.date)
          const type = asKind(row.type)
          const price = asNumber(row.price)
          const shares = asNumber(row.shares)
          const commission = asNumber(row.commission)
          const dividend = optionalNumber(row.dividend)
          const id = stableId(`v1:transaction:${legacyId}`)
          transactionIds.set(legacyId, id)
          insertTransaction.run(
            id,
            stockId,
            date,
            price,
            shares,
            commission,
            type,
            dividend,
            `legacy:${legacyId}`,
            dedupeKey(stockCodes.get(stockId) ?? '', { date, type, shares, price, commission, dividend }),
            optionalText(row.expected_range),
            optionalNumber(row.expected_buy_low),
            optionalNumber(row.expected_buy_high),
            optionalNumber(row.expected_sell_low),
            optionalNumber(row.expected_sell_high),
            optionalText(row.note),
            asText(row.created_at, stamp),
            asText(row.created_at, stamp),
            legacyId,
          )
        }

        for (const row of source.prepare('SELECT * FROM t_trades ORDER BY id').all()) {
          const legacyId = asNumber(row.id, NaN)
          if (!Number.isFinite(legacyId)) continue
          const buyId = transactionIds.get(asNumber(row.buy_transaction_id, NaN))
          const sellId = transactionIds.get(asNumber(row.sell_transaction_id, NaN))
          if (!buyId || !sellId) {
            skipped.tTrades.push({ legacyId, buy: asNumber(row.buy_transaction_id, NaN), sell: asNumber(row.sell_transaction_id, NaN) })
            continue
          }
          const createdAt = asText(row.created_at, stamp)
          insertTTrade.run(
            stableId(`v1:ttrade:${legacyId}`),
            buyId,
            sellId,
            asNumber(row.shares),
            createdAt,
            createdAt,
            legacyId,
          )
        }

        // revision 必须高于本机，否则 App 会判定「版本一致，无需下载」，覆盖确认框根本不出现
        insertMeta.run(deviceId, revision, stamp)
        target.exec('COMMIT')
      } catch (error) {
        target.exec('ROLLBACK')
        throw error
      }

      const count = (table) => target.prepare(`SELECT COUNT(*) AS n FROM ${table}`).get().n
      const foreignKeyViolations = target.prepare('PRAGMA foreign_key_check').all()
      const integrity = target.prepare('PRAGMA integrity_check').get().integrity_check

      return {
        schemaVersion: version,
        revision,
        skipped,
        counts: {
          accounts: count('accounts'),
          stocks: count('stocks'),
          transactions: count('transactions'),
          tTrades: count('t_trades'),
        },
        foreignKeyViolations,
        integrity,
        passwordRows: tables.includes('t_password_account')
          ? source.prepare('SELECT COUNT(*) AS n FROM t_password_account').get().n
          : 0,
      }
    } finally {
      target.close()
    }
  } finally {
    source.close()
  }
}

function parseArgs(argv) {
  const options = { revision: 1000, deviceId: 'legacy-import', force: false }
  const rest = []
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index]
    if (arg === '-o' || arg === '--out') {
      options.out = argv[++index]
    } else if (arg === '--revision') {
      options.revision = Number(argv[++index])
    } else if (arg === '--device-id') {
      options.deviceId = argv[++index]
    } else if (arg === '--force') {
      options.force = true
    } else if (arg === '-h' || arg === '--help') {
      options.help = true
    } else {
      rest.push(arg)
    }
  }
  options.source = rest[0]
  return options
}

const USAGE = `用法：node --experimental-sqlite scripts/convert-legacy-sqlite.mjs <旧库.sqlite> [选项]

  -o, --out <路径>      输出文件，默认 <旧库名>.converted.sqlite
      --revision <n>    写入 meta 的 revision，默认 1000
      --device-id <s>   写入 meta 的 device_id，默认 legacy-import
      --force           输出文件已存在时覆盖`

function main() {
  const options = parseArgs(process.argv.slice(2))
  if (options.help || !options.source) {
    console.log(USAGE)
    process.exit(options.help ? 0 : 1)
  }

  const sourcePath = resolve(options.source)
  if (!existsSync(sourcePath)) {
    console.error(`找不到旧库：${sourcePath}`)
    process.exit(1)
  }
  const targetPath = resolve(
    options.out ?? join(dirname(sourcePath), `${basename(sourcePath, extname(sourcePath))}.converted.sqlite`),
  )
  if (targetPath === sourcePath) {
    console.error('输出路径不能等于输入路径')
    process.exit(1)
  }
  if (existsSync(targetPath) && !options.force) {
    console.error(`输出文件已存在：${targetPath}\n确认要覆盖请加 --force`)
    process.exit(1)
  }
  // 覆盖时先删掉旧产物：DDL 全是 IF NOT EXISTS，往旧库上再插一遍会撞主键
  if (existsSync(targetPath)) unlinkSync(targetPath)

  let result
  try {
    result = convertLegacyDatabase({
      sourcePath,
      targetPath,
      revision: options.revision,
      deviceId: options.deviceId,
    })
  } catch (error) {
    console.error(`转换失败：${error instanceof Error ? error.message : String(error)}`)
    process.exit(1)
  }

  console.log(`旧库：${sourcePath}`)
  console.log(`新库：${targetPath}`)
  console.log(
    `已写入：账户 ${result.counts.accounts}、股票 ${result.counts.stocks}、` +
      `流水 ${result.counts.transactions}、做T ${result.counts.tTrades}（schema v${result.schemaVersion}）`,
  )
  console.log(`integrity_check：${result.integrity}；外键冲突：${result.foreignKeyViolations.length} 条`)

  if (result.skipped.transactions.length > 0) {
    console.log('\n被跳过的流水（引用的股票在旧库里已被删除，新库挂不上外键）：')
    for (const item of result.skipped.transactions) {
      console.log(
        `  旧 id ${item.legacyId}：${item.date} ${item.type} ${item.shares} 股 @ ${item.price}（股票 ${item.stockId} 已不存在）`,
      )
    }
  }
  if (result.skipped.tTrades.length > 0) {
    console.log('\n被跳过的做T配对（买卖流水不在转换结果里）：')
    for (const item of result.skipped.tTrades) {
      console.log(`  旧 id ${item.legacyId}：买入 ${item.buy} / 卖出 ${item.sell}`)
    }
  }
  if (result.passwordRows > 0) {
    console.log(`\n旧库里的 ${result.passwordRows} 条密码记录没有转换：新版 App 已移除密码管理模块。`)
  }

  console.log(`
下一步：
  1. 在坚果云里把云端的 tradetrace.sqlite 改名（例如加 .old），先留一份；
  2. 把这个新库上传到 TradeTrace/<设备ID>/tradetrace.sqlite；
  3. App 里点「下载云端数据」→ 会提示云端版本更新 → 确认覆盖本机。`)
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main()
}
