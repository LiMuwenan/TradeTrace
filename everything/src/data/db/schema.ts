import type { Db } from './types'
import { migrateTemplateIds } from './migrate-template-id'
import { rekeyTransactionDedupeKeys } from './rekey'

/** 表结构版本，写入 `PRAGMA user_version`。加表/改列/改写已有数据时 +1 并在 `ensureSchema` 里补迁移分支 */
export const SCHEMA_VERSION = 5

/**
 * 建表语句。全部带 `IF NOT EXISTS`，可重复执行。
 *
 * 三条刻意的设计约定（理由见 ADR 0015）：
 * - 不启用 WAL：保持默认 rollback journal，保证单个 `.sqlite` 文件即完整真相，
 *   上传备份时不需要 checkpoint 附属文件。
 * - `dedupe_key` 只建普通索引，**不加 UNIQUE**：同日同价同量的两笔真实买入
 *   必然撞键（手续费自 ADR 0019 起不在键里），唯一约束会让合法交易写不进去。
 * - 外键只用于防脏数据，不写 `ON DELETE` 级联：删除由 `state.ts` 的墓碑负责。
 */
export const DDL = `
CREATE TABLE IF NOT EXISTS meta (
  id         INTEGER PRIMARY KEY CHECK (id = 1),
  device_id  TEXT    NOT NULL,
  revision   INTEGER NOT NULL,
  updated_at TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  deleted_at TEXT,
  legacy_id  INTEGER
);

CREATE TABLE IF NOT EXISTS stocks (
  id         TEXT PRIMARY KEY,
  account_id TEXT    NOT NULL REFERENCES accounts(id),
  name       TEXT    NOT NULL,
  code       TEXT    NOT NULL,
  created_at TEXT    NOT NULL,
  updated_at TEXT    NOT NULL,
  deleted_at TEXT,
  legacy_id  INTEGER
);
CREATE INDEX IF NOT EXISTS idx_stocks_account ON stocks(account_id);

CREATE TABLE IF NOT EXISTS transactions (
  id                 TEXT PRIMARY KEY,
  stock_id           TEXT    NOT NULL REFERENCES stocks(id),
  date               TEXT    NOT NULL,
  time               TEXT,
  price              REAL    NOT NULL,
  shares             REAL    NOT NULL,
  commission         REAL    NOT NULL,
  type               TEXT    NOT NULL CHECK (type IN ('买入','卖出','股息')),
  dividend           REAL,
  source             TEXT    NOT NULL CHECK (source IN ('manual','ocr','import')),
  source_ref         TEXT,
  dedupe_key         TEXT    NOT NULL,
  expected_range     TEXT,
  expected_buy_low   REAL,
  expected_buy_high  REAL,
  expected_sell_low  REAL,
  expected_sell_high REAL,
  note               TEXT,
  created_at         TEXT    NOT NULL,
  updated_at         TEXT    NOT NULL,
  deleted_at         TEXT,
  legacy_id          INTEGER
);
CREATE INDEX IF NOT EXISTS idx_tx_stock_date ON transactions(stock_id, date);
CREATE INDEX IF NOT EXISTS idx_tx_dedupe     ON transactions(dedupe_key);

CREATE TABLE IF NOT EXISTS t_trades (
  id                  TEXT PRIMARY KEY,
  buy_transaction_id  TEXT NOT NULL REFERENCES transactions(id),
  sell_transaction_id TEXT NOT NULL REFERENCES transactions(id),
  shares              REAL NOT NULL,
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL,
  deleted_at          TEXT,
  legacy_id           INTEGER
);
CREATE INDEX IF NOT EXISTS idx_tt_buy  ON t_trades(buy_transaction_id);
CREATE INDEX IF NOT EXISTS idx_tt_sell ON t_trades(sell_transaction_id);

CREATE TABLE IF NOT EXISTS transfers (
  id         TEXT PRIMARY KEY,
  account_id TEXT    NOT NULL REFERENCES accounts(id),
  direction  TEXT    NOT NULL CHECK (direction IN ('in','out')),
  amount     REAL    NOT NULL CHECK (amount > 0),
  date       TEXT    NOT NULL,
  note       TEXT,
  created_at TEXT    NOT NULL,
  updated_at TEXT    NOT NULL,
  deleted_at TEXT,
  legacy_id  INTEGER
);
CREATE INDEX IF NOT EXISTS idx_transfers_account_date ON transfers(account_id, date);

CREATE TABLE IF NOT EXISTS account_fees (
  id                          TEXT    PRIMARY KEY,
  account_id                  TEXT    NOT NULL REFERENCES accounts(id),
  commission_includes_reg_fee INTEGER NOT NULL CHECK (commission_includes_reg_fee IN (0, 1)),
  buy_commission_bp           REAL    NOT NULL,
  buy_min_commission          REAL    NOT NULL,
  buy_transfer_fee            INTEGER NOT NULL CHECK (buy_transfer_fee IN (0, 1)),
  sell_commission_bp          REAL    NOT NULL,
  sell_min_commission         REAL    NOT NULL,
  sell_transfer_fee           INTEGER NOT NULL CHECK (sell_transfer_fee IN (0, 1)),
  sell_stamp_duty             INTEGER NOT NULL CHECK (sell_stamp_duty IN (0, 1)),
  created_at                  TEXT    NOT NULL,
  updated_at                  TEXT    NOT NULL,
  deleted_at                  TEXT,
  legacy_id                   INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_account_fees_account ON account_fees(account_id);
`

async function readSchemaVersion(db: Db): Promise<number> {
  const rows = await db.getAllAsync<{ user_version: number }>('PRAGMA user_version')
  return rows[0]?.user_version ?? 0
}

/**
 * 打开连接后调用：建表并把 `user_version` 推进到 `SCHEMA_VERSION`。
 * 已有的高版本库不降级，直接沿用——降级会丢数据。
 *
 * 版本落后时整段 DDL 重跑即可：所有语句都是 `IF NOT EXISTS`，**纯加表**的老库
 * 会在这里补齐新表、原有数据一行不动。给已有表加列/改列，或**改写已有数据**
 * （如版本 4 重算幂等键），才需要额外写迁移分支。
 *
 * 顺序固定为「先建表、再数据迁移」：重算要读 `transactions` 与 `stocks`，
 * 表还没建时读到空集，重算退化为无害的 no-op。
 */
export async function ensureSchema(db: Db): Promise<void> {
  const current = await readSchemaVersion(db)
  if (current >= SCHEMA_VERSION) return
  await db.execAsync(DDL)
  // 版本 4：幂等键去掉手续费（ADR 0019），旧行存的六段键全部重算成五段。
  // 对空库（current = 0）与已是新键的库都是空跑，所以不必再按更细的版本分发。
  if (current < 4) await rekeyTransactionDedupeKeys(db)
  // 版本 5：模板标识按 ADR 0021 归一成 `来源_版式_版本`，
  // 旧的 ths_zheshang_v1 / ths_generic_v1 一并改写；空库同样是空跑。
  if (current < 5) await migrateTemplateIds(db)
  await db.execAsync(`PRAGMA user_version = ${SCHEMA_VERSION}`)
}
