# 日报整合：计划提醒与持有中计划页面取证（10 号票）

2026-12-21。生产构建（`npm run build` + FastAPI 托管 `web/dist`），1440×900 视口，
CDP 驱动真实 Chrome 截图并读取 DOM（`shoot.mjs`）；隔离临时 `meta.db` 与临时数据目录
（`seed.py`，输出到 `%TEMP%/quant-trade-plan-report`），未改动真实用户数据。

数据：`sh.600519` / `sh.600036` 待入场趋势突破计划在 `2026-02-03` 各产一条入场提醒
（每日上限 1：一条已推送、一条超限未推送）；`sh.600519` 与 `sz.000001` 为持有中计划，
分阶段用同一份快照造出「未同步 / 新鲜 / 陈旧（9 天）」三份日报。

复现：`python seed.py` → 以 `QUANT_CONFIG=%TEMP%/quant-trade-plan-report/config.toml`
启动后端（端口 8141）→ 启动 Chrome 调试端口 9341 → `node shoot.mjs`。

## 验收结论（`measurements.json`）

| 验收项 | 实测 |
|---|---|
| 详情页「计划提醒」段 | `2026-02-03` 日报顶部展示「计划提醒（2）」：两条入场提醒均列出动作、代码名称、模板、触发依据、关键价位（后复权）与持仓数据截至日期；一条「已推送」、一条「未推送」，超限未推送的仍在段内 |
| 详情页「持有中计划」段 | 位于均线到线之后：`sh.600519` 成本 10.0000 元、最新收盘 10.50、距止损 +3.81%、距止盈 +3.81%；`sz.000001` 成本 10.0000 元、最新收盘 10.60、距止损 +8.00%；均显示「离场条件未触发」 |
| 从未同步持仓 | `2026-01-12` 日报持有中计划段显示「尚未同步持仓」，成本「—」，未编造 0 或盈亏 |
| 陈旧快照（9 天） | `2026-02-05` 日报持有中计划段显示「持仓数据截至 2026-02-03」，成本与最新收盘仍照常展示 |
| 空段处理 | `2026-01-12` / `2026-02-05` 无计划提醒时页面显示「今日无计划提醒。」；无持有中计划时页面显示「当前没有持有中的计划。」 |
| 列表页计数 | `2026-02-03` 卡片「计划提醒 2」，与详情一致；其余日期 0 |
| 控制台错误 | `Runtime.exceptionThrown` 为空 |

## 截图

| 文件 | 内容 |
|---|---|
| `01-report-fresh-plan-alerts-and-holdings.png` | 新鲜快照日报：计划提醒（已推送 + 未推送）与持有中计划（含成本 / 最新收盘 / 距止损止盈） |
| `02-report-holding-unsynced.png` | 从未同步持仓：持有中计划标「尚未同步持仓」、成本「—」 |
| `03-report-holding-stale.png` | 陈旧快照：持有中计划标「持仓数据截至 2026-02-03」 |
| `04-report-list.png` | 日报列表：计划提醒计数与详情一致 |

## 实现口径备注

- 后端新增 `app/services/report_plans.py`：`planAlerts` 读 `plan_event` 当日全部
  `entry_alert` / `exit_alert`（不看 `pushed_at`），字段含 `planId`、`code`、`name`、
  `template`、`templateLabel`、`action`、`summary`、`conditions`、关键价位（`entryRef` /
  `initialStop` / `trailingLine` / `targetPrice` / `priceBasis` / `levels`）、
  `holdingsAsOf`、`holdingsStale`、`pushed`、`pushedAt`、`pushChannel`；
  `holdingPlans` 取 `status='holding'` 的计划，成本与新鲜度复用
  `holdings.current_holdings`，最新收盘与止损 / 止盈线沿用 `plan_eval` 同一套后复权口径，
  `stopDistancePct` 按有效止损线（初始止损与移动止盈线取高者）计算。
- `notify.report_messages`：行动条出现条件加入 `planAlerts`，顶部新增「计划提醒（N 条）」段，
  其后保留「触发（N 条）」「接近阈值（N 条）」；观察条首行「计划 x / 触发 x / 接近 x」，
  段落顺序 均线到线 → 持有中计划 → 自选涨跌，无持有中计划时整段省略。
- 计划与规则同日同标的不合并、不去重；推送正文仍不带免责，逐条计划提醒 `plan_alert_text`
  的免责提示不变。
