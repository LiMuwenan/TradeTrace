# everything 持仓与成本口径现状

- 调研票：《everything 持仓与成本口径现状》（trade-plan 08）
- 日期：2026-12-20
- 范围：`everything/AGENTS.md`、根 `GLOSSARY.md`、`everything/src/data/types.ts`、`stats.ts`、`repository.ts`、`db/schema.ts`、`db/load.ts`、`data/api/client.ts`、`market-config.ts`、`docs/protocols/2026-10-25-行情与股票字典接口.md`
- 用途：给《持仓与成本同步协议》（trade-plan 04）提供事实底稿。只读代码与文档，未改动 `everything/`。

## 一句话结论

持仓是**从交易流水推导出来的**，不是存储的快照；成本是**建仓周期内的净现金流口径**（含手续费，卖出盈利会拉低票面成本），不是加权买入均价。数据只在手机端 SQLite 里，没有对外服务，quant 要拿持仓只能由 `everything` 主动推过来。

## 1. 数据在哪、怎么到 quant 面前

- `everything` 是 Expo/RN 的 **Android 应用**，本地 SQLite 是唯一真相源（`schema.ts` 当前 `SCHEMA_VERSION = 5`），表：`meta`、`accounts`、`stocks`、`transactions`、`t_trades`、`transfers`、`account_fees`。
- 多设备同步是**整库替换**：整份 `.sqlite` 经坚果云 WebDAV 上传/下载（`repository.ts` 注释「整库替换之后不再有实体冲突」），不是逐条记录的接口。
- 手机端**没有 HTTP 服务端**。已有的跨项目连接是反方向的：`everything` 在设置页填 quant 的 `baseUrl`（`market-config.ts`，局域网 IP，禁止 `localhost`），由 `everything` 发 `GET` 到 quant 的 `/api/v1/market/*`（见 `docs/protocols/2026-10-25-行情与股票字典接口.md`）。
- 因此 quant **不能主动拉取**手机上的 SQLite；直接读坚果云上的库文件也违反仓库「一切交互只通过显式接口」的边界。可行的方向是 `everything` 主动 `POST` 持仓快照到 quant，或由用户在 quant 手工导入——具体方案留给《持仓与成本同步协议》定。

## 2. 领域模型（相关表）

| 表 | 关键字段 | 说明 |
|---|---|---|
| `stocks` | `id`、`account_id`、`name`、`code`、`deleted_at` | 账户下的一只证券。**同一只代码挂在两个账户下是两条独立记录**，各自独立算建仓周期。`code` 是 6 位裸代码，OCR 没读到代码时可为空字符串。 |
| `transactions` | `stock_id`、`date`、`time?`、`price`、`shares`、`commission`、`type`、`dividend?`、`deleted_at` | `shares` 正=买入、负=卖出、股息为 0；`type ∈ {买入, 卖出, 股息}`；`commission` 单位为元；`date` 为 `YYYY-MM-DD`。 |
| `t_trades` | `buy_transaction_id`、`sell_transaction_id`、`shares` | 做T配对：一买一卖加份额。**不改变持有股数，不切分建仓周期**。 |
| `account_fees` | `buy/sell_commission_bp`、`min_commission`、`transfer_fee`、`stamp_duty` 等 | 账户级费率配置（佣金单位万分之）。可给回测费用参数做参考，但与持仓同步无关。 |
| `transfers` | `account_id`、`direction`、`amount`、`date` | 银证转账，**不参与**收益、成本、建仓周期与做T 分摊。 |

- 所有表都是**软删除**（`deleted_at` 墓碑），读取侧一律过滤 `deleted_at` 为空的行。
- `stocks` 没有「市场前缀」；quant 侧的代码是 `sh.600519` 这种带交易所前缀的格式（`data/meta/stock_names.json` 键）。
- 账户本身可被删除（墓碑）；账户删了，其下股票与流水也不会进入 `accountProfit` / `mergedProfit` 等汇总。

## 3. 持仓与成本口径（`src/data/stats.ts` 是唯一权威实现）

- **持有股数**：该 `stocks` 行全部未删除流水的 `shares` 之和；>0 视为持仓中（`accountRows` 用 `totalShares > 0` 判断 `holdingCount`）。**不单独存储**，由流水推出。
- **建仓周期**（`stockCycleSummary`）：持有股数由 0 变正开始，回到 0 结算并重置。同一只股票可以有多个先后周期；做T不切分周期。
- **单笔费用**（`transactionCost`）：买入 `−price × shares − commission`（负数）；卖出 `−price × shares − commission`（正数，卖出回款）；股息 = `dividend`（可为负，红利税调整）。
- **当前周期累计费用 `currentCycleCost`**（页面「持仓收益」）= 当前周期内所有 `transactionCost` 之和，净现金流口径；买入为负、卖出回款为正，所以**卖出盈利会拉低成本**。
- **持仓成本 `avgCost`**（页面「持仓成本」）= `|currentCycleCost ÷ totalShares|`。不是加权买入均价；因为取绝对值，若周期净现金流被做正（盈利超过投入）成本反而会变大，属于边角情况。
- **总成本 / 总收益**：`totalCost` 含已清仓周期；`totalAvgCost = |totalCost ÷ totalShares|`。
- **清仓收益** = `totalCost − cycleCost`。
- **做T**：只影响 `tTradeProfit`（按关联份额比例分摊买卖手续费后算这一段差价），**不进入** `stockCycleSummary` 的 `cycleCost` 计算，不影响持仓股数与持仓成本。
- **费用是否含进成本**：含。缺失的手续费按 0 记账（ADR 0020 不反推），所以成本里手续费部分可能偏少。
- **精度**：`price` / `shares` / `commission` 在 SQLite 均为 `REAL`；股数语义上是整数股，`account_fees` 才用整数列。
- **没有现成对外接口**：`everything` 只有调用 quant 的只读行情客户端（`src/data/api/client.ts`、`market.ts`）。没有任何导出持仓的 API、文件或函数；`stockCycleSummary` 是纯 TS 函数，只能在 app 进程内调用。

## 4. 与 quant 同步时要对齐的差异和坑

1. **代码格式**：`everything` 6 位裸代码（可能空串）↔ quant `sh.600519` 前缀格式，需要在协议里约定归一规则（按代码首位判交易所）与空代码/无法映射记录的处理（跳过，不猜名称）。
2. **多账户聚合**：同一代码可在多个账户下各自持仓、各有各的周期与 `avgCost`。quant 需要按代码看总持仓时，须由 `everything` 先算好（按股数加权合成）还是推分账户明细由 quant 合成，是 04 号票的协议决策。
3. **成本口径**：`avgCost` 是净现金流摊薄口径，包含历史卖出回款和手续费；它和「现价 − 买入价」的直觉盈亏不同。quant 的「相对成本盈亏」只能直接用这个字段，不得自算另一套成本。
4. **建仓日期**：`stockCycleSummary` 不返回当前周期的起始日；若离场提醒要用「持有天数」，需要 `everything` 在推送里补一个当前周期首笔交易日（由流水推导），或由 quant 自行忽略该字段。
5. **新鲜度与触发**：本地 SQLite 只在用户打开 app 操作后变化，没有变更事件；推送给 quant 的时机需要 `everything` 侧触发（启动、导入完成、手工按钮）。协议要带 `syncedAt` / 数据版本（`meta.revision`、`updatedAt`）供 quant 判断新旧。
6. **软删除与清仓**：清仓后该股 `totalShares = 0`，仍在 `stocks` 表里；推送应只含 `totalShares > 0` 的持仓，或显式带 0 让 quant 收口计划状态，二者语义要在 04 号票定。
7. **口径矛盾（需确认）**：根 `GLOSSARY.md`「股息」与 `everything/AGENTS.md` 写「全部股息直接计入清仓收益，不参与当前建仓周期的成本摊薄」，但 `stats.ts` 的 `stockCycleSummary` 在 `else` 分支把 `股息` 的 `transactionCost` 计入了 `currentCycleCost`（会降低 `avgCost`、进入「持仓收益」）。`stats.test.ts` 没有覆盖「持仓期间派息」的用例。**代码与文档至少有一边不对**——它会直接影响 quant 同步到的成本是否含股息，需在 04 号票前确认以哪边为准。
8. **数据本身不在本仓库**：`everything` 的 SQLite 在手机与本机（Expo 调试）上；本次调研未读取任何真实持仓数据。

## 5. 对《持仓与成本同步协议》的输入

- 推荐由 `everything` 计算并推送**按代码聚合后的持仓快照**（code、name、shares、avgCost、周期累计费用、可选周期起始日、分账户明细），quant 只消费、不重算建仓周期——避免在 quant 复制 `everything` 的领域逻辑（根 `AGENTS.md` 第 4 条）。
- 传输方向只能是 `everything → quant`（`POST` 到 quant 的 `/api/v1/...`，`baseUrl` 复用现有设置页配置）；请求/响应格式参照 `docs/protocols/2026-10-25-行情与股票字典接口.md`（camelCase、ISO 8601 UTC、`schemaVersion`、统一错误体、无鉴权或后续再定）。
- 协议需写清：推送时机与幂等（同一份快照重复推）、清仓如何表达、时间戳/版本比较、拿不到持仓时 quant 提醒如何退化。