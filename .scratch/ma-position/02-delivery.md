---
id: 02
title: 均线快照的交付与验收
status: done
type: implementation
blocked_by: [01]
---

# 均线快照的交付与验收

> **路径迁移注记（2026-12-01）**：本票为决策期记录，正文保留原样。文中口径文档现位于 `quant/docs/specs/`，验收材料位于 `quant/docs/reports/`。

> **本票已由 `.scratch/ma-position/issues/` 下的实现票取代**（`02-ma-positions-page.md`、`03-daily-report-ma-touch.md`），口径以 `docs/specs/2026-12-01-quant-ma-position-snapshot.md` 为准。本文件保留为决策期记录，不再更新。
> 注：本文「当日无数据返回 503」与仓库现状不符，spec 已改为「该日无行情 → 404」，详见 spec 的 Further Notes。

## 交付面

### 1. 服务与接口（只读）

- 新增 `app/services/ma_position.py`：读 `ParquetStore.window_frame(trade_date, 61)`（60 根算 MA60，多取 1 根算昨日均线用于跳空穿越判定），按 `code` 分组算三条均线；**不逐只读 Parquet**（逐只读取已被筛选票证明不可接受）。
- 复用 `signals.trading_bars` 的停牌与后复权过滤口径，不重写。`adjOpen` 用窗口已有的 `open × back_factor` 现算，不改 `window_frame` 的 SQL。
- 新增 `GET /api/v1/ma-positions?date=YYYY-MM-DD&code=sh.600000`，响应 `{code, message, data}`，`data` 含 `tradeDate`、`items`、`touched`（当日到线的代码集合）。
- `code` 可选：给了就只算这一只，且**不受自选范围限制**——个股详情页要能打开任意股票，包括还没加自选的。不给则取 `kind=stock` 的自选，与 `rule_eval.scope_codes` 同范围，指数不进。
- `items` 每项：`code`、`name`、`close`、`alignment`、`mas: [{window, ma, deviationPct, closeSide, touchType, deltaPp, streakDays}]`。字段语义见 01 号票第 5～9 条。
- 日期缺省取配置时区的最近已入库交易日；当日无数据返回 503 + 可读原因（与现有一致）。

### 2. 日报区块

- 在 `report` 服务的产物里加 `maPositions` 区块，`notify.report_text` 增加对应段落。
- 只列 `touchType != none` 的条目，**不设阈值、不读任何配置**。
- 每行带方向词，不写笼统的「触及」：

  | `touchType` | 文案 |
  |---|---|
  | `cross_up` | 上穿 |
  | `cross_down` | 下穿 |
  | `touch_up` | 上探未过 |
  | `touch_down` | 下探回升 |

  形态：`- sh.600000 浦发银行 · MA20 下探回升，收盘 +0.8%（连续 3 天在上方）`。
- 同一标的多条均线同时到线时输出一行、均线名并列（`MA5、MA20 下探回升`），避免一只股票占三行。
- 上限 20 行，超出追加 `- 另有 N 条，见 Web`；无到线时只写一行 `- 今日无到线`。

### 3. 推送

- **不新增推送路径**：并入现有日报那一条（`notifier.send_report`，`event_id` 为空），按 ADR 0009 不占每日 50 条预警额度。
- 不允许为均线快照单独调 `notifier.send`，否则会与日报各推一次。

### 4. `/ma` 全量表格页

- 路由 `/ma`，侧栏加一项「均线位置」，沿用 `AppShell` 与控制台视觉约定。
- 表格列：代码/名称、收盘、MA5、MA20、MA60（每列显示偏离%、`closeSide` 箭头、`touchType` 标记、变化 pp）、排列状态、连续天数。
- `touchType` 用四种短标记区分方向（上穿 / 下穿 / 上探 / 下探），**不能只用一个「触碰」图标**，否则四种情形视觉上等价。
- 表头可切换排序列；默认 MA20 偏离绝对值降序；点行进入个股详情页。
- 涨跌色用 `--up`/`--down`，不用后端 ok/bad 语义。
- 空态：无自选 / 无当日数据 / 数据不足（次新股 60 日线显示「—」并给 tooltip 说明）。

### 5. 个股详情页「均线位置」卡片

- 在 `StockDetailPage.vue` 现有图表 `Card` 之后新增一张 `Card`，不动图表本身。
- 三行（MA5/MA20/MA60），列：均线值、收盘偏离%、今日触及（带方向的文案）、连续同侧天数。
- 数据走同一个接口加 `code` 参数，不新建单只接口。
- 无数据/窗口不足时该行显示「—」并注明「上市不足 N 个交易日」。

## 验收与测试

合成 fixture 覆盖以下陷阱，不只测 happy path：

| 场景 | 断言 |
|---|---|
| 分红除权日（原始价跳空 + `back_factor` 调整） | 后复权口径下偏离连续，不出现假跌破 |
| 停牌日 | 不进窗口；`streakDays` 跨停牌不中断 |
| 次新股（不足 60 个交易日） | `ma60 = null`，不出现 0% 或部分窗口值 |
| 当日停牌 | 该标的当日不出现在结果里，且不报错 |
| 跳空高开越过均线（高低价均在均线上方） | 判 `cross_up`，不能因振幅未盖住均线而漏掉 |
| 跳空高开后当日下探均线又收回 | 判 `touch_down`，不能因昨收在下方而误判 `touch_up` |
| 开在下方、上探均线、收在下方 | 判 `touch_up` |
| 开在上方、下探均线、收在上方 | 判 `touch_down` |
| 同一标的同日碰 MA5 与 MA20 | `/ma` 两列都有标记；日报只占一行、均线名并列 |
| `code` 指向未加自选的股票 | 正常返回，不被自选范围过滤 |
| 同日重复请求 | 结果完全一致（纯只读，无副作用） |
| 到线条目 21 条 | 日报只出 20 行 +「另有 1 条」 |
| 无到线 | 日报只出一行「今日无到线」 |

性能：100 只自选 × 3 条均线，单次响应 P95 < 200ms（一次 `window_frame` + 数组运算）。

人工清单：`/ma` 空态、次新股「—」、四种触及标记可分辨、个股详情页卡片与 `/ma` 同一只票的数字一致、到线推送与日报正文一致。

## 边界（不得越界）

- 不写 `alert_rule`、不写 `rule_state_event`、不改 `unread_alert_count`。
- 不新增推送通道、不引调度、不改 `pipeline.run` 的阶段结构（日报区块随日报阶段产出）。
- 不改 `window_frame` 的 SQL 与 `_Window` 字段（`adjOpen` 现算）；若将来多处需要 `adjOpen`，再统一加列，届时同步改筛选。
- 文案不得暗示能还原盘中路径（日线只有 OHLC，见 01 号票第 6 条的数据粒度限制）。
- 不为「仅当偏离超过 X% 才提醒」这类**事件**需求预留字段——那是扩展 `ma_cross` 的 `threshold`，另立一票（ADR 0014 后果段）。

## Resolution

2026-12-04 收账：本文件是**决策期记录**，实现已由 `.scratch/ma-position/issues/` 下的三张实现票完成并关闭，本文不再作为待办。

- 交付票：`issues/01-single-stock-ma-readings.md`（快照接口 + 触及判定内核 + 个股卡片）、`issues/02-ma-positions-page.md`（`/ma` 自选全景页）、`issues/03-daily-report-ma-touch.md`（日报区块与随日报推送），三张均为 `Status: done`。
- 口径：`quant/docs/specs/2026-12-01-quant-ma-position-snapshot.md`。本文正文里「当日无数据返回 503」已被 spec 改为「该日无行情 → 404」，以 spec 为准。
- 验收：`quant/docs/reports/2026-12-01-ma-positions-acceptance.md`、`2026-12-01-ma-positions-perf.md`、`2026-12-01-ma-positions-page/`（页面截图与走查记录）。
- 与票面的偏离：窗口不是「60 + 1」而是 `max(均线窗口) + 30 = 90` 根——只读 61 根时 MA60 的连续同侧天数最多数到 2 天，「站上第 30 天」会显示成「站上第 2 天」。理由与代价见 `issues/01` 的「备注（评审后）」与性能报告。
- 未闭环项：手机与邮箱的真实日报投递仍待人工验收（`issues/03` checklist 末项未勾）；实现侧已把「均线数据不可用」与「今日无到线」分开，并用测试守住，不让这一段拖垮整份日报投递。
