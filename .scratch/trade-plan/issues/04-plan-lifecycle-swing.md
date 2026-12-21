# 04: 交易计划生命周期（波段模板 + 存储 + API）

**What to build:** 建立独立的交易计划模块后端基础：三套波段交易计划模板与默认参数、`trade_plan` / `plan_event` 两张表、四态生命周期与状态迁移规则，以及可用的 HTTP API（模板元数据、预览、创建、列表、详情、手动确认入场/离场、取消）。计划独立于规则引擎（不写 `alert_rule` / `rule_state_event`），同一标的同时只允许一张未结束计划，待入场自建档起 10 个交易日未入场自动转已失效。本票不含每日收盘求值与提醒推送。

规格依据：`quant/docs/specs/2026-12-21-quant-trade-plan.md`（Implementation Decisions → 数据存储、交易计划模板与默认参数、计划生命周期与状态机、API 契约；User Stories 9–18、28–30）与 `.scratch/trade-plan/02-swing-plan-template.md`、`05-plan-lifecycle.md`。

**Blocked by:** 01（共享指标：ATR(14) 与 MA60 斜率）

**Status:** done

- [x] 三套波段模板定义与默认参数：趋势突破（收盘创 60 日新高且量比 ≥ 1.0；趋势过滤收盘在 MA60 上方且 MA60 走平或上行；初始止损跌回前高下方）、均线到线回踩（上升趋势中触及 MA20 且下探回升/上穿；止损收盘跌破 MA20）、超跌反弹（20 日回撤 ≥ 15% 且当日收阳止跌；2×ATR(14) 兜底）；共用不追高（偏离 MA20 超阈值默认 10% 不入场）、时间止损默认 10 个交易日不达 +1R；移动止盈三种变体（跌破 MA20/MA10、吊灯 2.5×ATR(14)、最高收盘回撤 8%–10%）作为模板参数/变体保留
- [x] 模板参数默认值存后端代码常量（不放 `config.toml`）；模板元数据带参数规格、默认值与校准状态字段（初始 `uncalibrated`，供后续 13 号票更新与页面展示）
- [x] 模板接口与创建校验：`GET /api/v1/plans/templates` 返回可选模板；`POST /api/v1/plans/preview` 校验代码、模板、参数并返回参考信息；`POST /api/v1/plans` 创建计划（参数默认取模板默认值、可改；未知模板 / 非法代码 / 非法参数 / 已有未结束计划分别给出可展示错误，已有计划返回 409）
- [x] `trade_plan` 存储：代码、模板、参数、状态、状态原因、建档交易日、入场日、入场来源、入场边沿态（armed/triggered）、是否持有标记（可空，由 07 接入快照）、创建/更新时间、结束时间等；`plan_event` 存储含计划 id、交易日、事件类型、载荷、推送字段与创建时间，唯一约束保证同计划同日同类型事件幂等
- [x] 四态状态机与迁移约束：待入场 → 持有中（手动确认入场，`manual`）/ 已失效（`expired` 或 `cancelled`）；持有中 → 已离场（手动确认离场，`manual`）；已离场与已失效为终态不可回退；非法迁移返回 4xx
- [x] 同一标的同时只能有一张未结束计划（待入场或持有中）；已有未结束计划时创建被拒
- [x] 待入场有效期：自建档日起 10 个交易日（按库内交易日序列计）未触发入场自动转已失效（`expired`）；列表/详情读取与后续每日求值共用同一判断
- [x] API：`GET /api/v1/plans`（分页、按状态筛选）、`GET /api/v1/plans/{id}`（含参数、状态、入场信息、事件历史、页面提示占位）、`POST /api/v1/plans/{id}/entry/confirm`（选入场日）、`POST /api/v1/plans/{id}/exit/confirm`、`POST /api/v1/plans/{id}/cancel`
- [x] 计划创建与状态变更不写 `alert_rule` / `rule_state_event`；计划标的不自动加入自选
- [x] HTTP 级测试覆盖：模板元数据、创建（默认参数/自定义参数/重复活跃计划 409/非法输入）、列表筛选、详情、手动入场（选日期）、手动离场、取消、10 交易日过期、终态不可逆
- [x] 全量后端测试保持通过

## 备注（2026-12-21）

- 实现：模板常量 `quant/backend/app/services/plan_templates.py`；存储 `quant/backend/app/storage/plan_store.py`（表结构在 `meta_db.SCHEMA`）；服务与状态机 `quant/backend/app/services/plans.py`；路由 `quant/backend/app/api/plans.py`。
- 模板标识：`trend_breakout` / `ma_pullback` / `oversold_rebound`，`type` 为 `swing`（`typeLabel` 波段）。参数名称与默认值见 `plan_templates.py`：趋势突破 `breakoutWindow=60, volumeWindow=5, minVolumeRatio=1.0, trendMaWindow=60`；均线回踩 `pullbackMaWindow=20, trendMaWindow=60`；超跌反弹 `oversoldWindow=20, oversoldThreshold=15.0, atrStopMult=2.0`；共用 `maxDeviationPct=10.0, deviationMaWindow=20, timeStopDays=10, trailingType="ma_break", trailingMaWindow=20, chandelierAtrMult=2.5, trailingDrawdownPct=8.0`；趋势类模板另含 `maSlopeLookback=5, maSlopeFlatPct=0.0`。
- 状态与原因：`pending`（待入场）/ `holding`（持有中）/ `exited`（已离场）/ `invalidated`（已失效）；`statusReason` 取 `manual` / `snapshot` / `newCycle` / `expired` / `cancelled`（后续票追加 `completed` / `breakout`）。事件类型：`entry_alert` / `exit_alert` / `entry_confirm` / `exit_confirm` / `auto_exit` / `expired` / `cancelled` / `grid_level_fix`，唯一键 `(plan_id, trade_date, event_type)`。
- 建档交易日取服务器配置时区（默认 Asia/Shanghai）当天日期；待入场有效期为「建档日起（含）前 10 个交易日」，第 11 个交易日起读取或求值时自动转 `invalidated`（`expired`），事件 `trade_date` 记为第 10 个交易日。行情库为空或不足 10 个交易日时不误判过期。`trade_plan` 预留 `was_held`（NULL，07 填）、`plan_capital` / `grid`（08/09 用）。
- 接口：`POST /plans` 201；`GET /plans` 返回 `{items,total,page,pageSize}`，默认 `pageSize=20`、上限 100，`status` 非法/分页越界 400；`GET /plans/templates` 返回 `{items}`（含 `params` 规格、`defaults`、`calibration`）；`POST /plans/preview` 返回归一代码、模板信息、补全后的参数与校准状态；`GET /plans/{id}` 额外含 `events` 与 `hints`（占位空数组）。详情/动作响应字段为 camelCase；非法迁移/重复活跃计划 409，未知模板/非法代码/非法参数/入口日期非法 400，计划不存在 404。
- 全量后端测试：637 passed。
