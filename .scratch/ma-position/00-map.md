---
id: 00
title: 均线位置每日快照决策地图
status: done
type: map
blocked_by: []
---

# 均线位置每日快照决策地图

## Destination

把「每天盘后看每只自选相对 5/20/60 日均线的位置与偏离」做成一个只读快照：Web 全量表格页 + 日报到线摘要 + 并入日报的推送。不写事件流、不占预警额度、不新增推送路径。另加一个筛选预设承接「全市场找刚碰到均线的票」。

决策依据见 `docs/adr/0014-ma-position-daily-snapshot.md`。

## Notes

- 领域 `quant/`。只读行情，不接交易，不输出买卖建议（免责声明沿用现有文案）。
- 本仓库 tracker 是 local markdown：map = 本文件，child ticket = 同目录 `NN-*.md`。
- 每个 session 最多解决一个 ticket；解决后答案写进 `## Resolution`，`status` 改 `done`，并在本 map 的 Decisions so far 加一行。
- 词汇以根 `GLOSSARY.md` 为准；新增术语（多头排列、偏离、到线）需在 01 号票定名后回写 glossary。「到线」统一用词，不再用「越线」。

## Decisions so far

- [定位与边界](01-metrics.md)：做「每日快照」不做「常态预警」。理由见 ADR 0014；落点复用筛选的只读横截面架构（ADR 0013），不碰 `alert_rule` / `rule_state_event`。
- [价格口径](01-metrics.md)：以收盘价为主，最高/最低用于标注当日是否触及均线。「收盘在哪一侧」与「盘中是否触及」拆成 `closeSide` 与 `touchType` 两个字段；`touchType` 分四态并带方向（上穿 / 下穿 / 上探未过 / 下探回升）。
- [触及方向判定](01-metrics.md)：振幅盖住均线时用当日开盘价定方向，振幅全在一侧（跳空）时回退到「昨收 vs 昨日均线」。两种情形各管一半，缺一必漏；判定函数放 `signals.py`，快照与筛选共用。
- [单只视角](02-delivery.md)：个股详情页新增「均线位置」卡片（原定 v1 不做，现改做）；接口用 `code` 参数复用同一份数据，`code` 存在时不受自选范围限制。
- [均线组合](01-metrics.md)：MA5 / MA20 / MA60，短中长各一条。不加 MA10/MA30。
- [派生列](01-metrics.md)：三条全要——多头排列状态、较昨日偏离变化（pp）、连续同侧天数。
- [交付形态](02-delivery.md)：`/ma` 表格页 + 个股详情页卡片 + 日报到线摘要 + 推送并入日报（`send_report`，`event_id` 为空不占 50 条额度）。
- [推送口径](02-delivery.md)：**不设阈值**，只推当日到线的条目（盘中触及 ∪ 收盘穿越），无到线时日报只写一行「今日无到线」。偏离百分比只留在页面，不参与提醒判定。
- [全市场发现归筛选](03-screening-ma-touch.md)：新增第五个筛选预设「均线到线」，参数为均线（5/20/60）+ 方向（上穿/下穿/任一）；复用五项硬过滤、成交额排序、Top 100 截断与「加入自选」。`/ma` 页不加全市场开关。

## 交付（2026-12-04 收账）

决策已全部落地，实现票与验收材料：

| 实现票 | 交付内容 | 状态 |
|---|---|---|
| `issues/01-single-stock-ma-readings.md` | 快照接口 `GET /api/v1/ma-positions`、`signals.touch_type` 触及内核、个股详情页「均线位置」卡片 | done |
| `issues/02-ma-positions-page.md` | `/ma` 自选全景页（排序、四种触及标记、空态） | done |
| `issues/03-daily-report-ma-touch.md` | 日报「均线到线」区块 + 随日报推送（不新增路径、不占额度） | done（手机与邮箱真实投递待人工验收） |
| `issues/04-screening-ma-touch.md` | 筛选第五个预设「均线到线」，与快照共用判定 | done |

- 口径：`quant/docs/specs/2026-12-01-quant-ma-position-snapshot.md`、`docs/adr/0014-ma-position-daily-snapshot.md`。
- 验收与性能：`quant/docs/reports/2026-12-01-ma-positions-acceptance.md`、`2026-12-01-ma-positions-perf.md`、`2026-12-01-ma-positions-page/`。
- 决策期同名票（本目录 `02-delivery.md`、`03-screening-ma-touch.md`）已置 `done` 并在各自 `## Resolution` 写明「记录，非待办」，不再更新。

## Not yet specified

- 移动端（后续 Expo）是否需要同一份快照接口：接口形状已按「一只标的多条均线」设计，可复用。
- 筛选预设「均线到线」的默认方向：先取「任一」，用一段时间后按命中量决定是否默认收窄。
- 个股详情页是否要画「均线与价格的历史叠加图」：v1 只做当日位置卡片，历史图属图表改造，另立一票。
