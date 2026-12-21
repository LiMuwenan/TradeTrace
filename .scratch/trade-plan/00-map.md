---
id: 00
title: 买卖闭环（交易计划 → 回测校准 → 提醒）决策地图
status: done
type: map
blocked_by: []
---

# 买卖闭环决策地图

## Destination

一份可评审、可直接交给 `zh-to-spec` 的买卖闭环 spec，外加一份跨项目持仓同步协议：为波段与网格两类交易计划定义入场确认、初始止损、移动止盈/离场、时间止损与网格参数，用现有日线数据回测校准后接入 quant 提醒；持仓与成本经 `docs/protocols/` 协议从 `everything` 同步。实现代码不在本 map 范围。

## Notes

- 领域：`quant/`（只读行情，不接交易）；涉及持仓同步时跨 `everything/`，协议先行，落 `docs/protocols/`。
- 词汇以根 `GLOSSARY.md` 为准；新术语（交易计划、波段、网格、离场条件等）在对应票定稿后写回 glossary。
- 用户已确认的前提（后续票不得默默推翻，要推翻先回写本 map）：
  1. 路线是两步走：先回测校准，再把通过验证的规则接成提醒。
  2. quant 需要知道真实持仓与成本，来源是 `everything`，走协议同步，不在 quant 另建一套持仓。
  3. 持有周期看方案而定，不固定。
  4. 用户偏好波段与网格；两者入场逻辑不同（顺势确认 vs 区间内分批），是否都纳入由 03 号票定。
  5. 本轮不训练模型；模型增强若以后要做，另开 effort。
- 本仓库 tracker 是 local markdown：map = 本文件；child ticket = 同目录 `NN-*.md`；`blocked_by` 表达 blocking；`status: doing` 即 claim。
- 每个 session 最多解决一个 ticket（research 除外）；解决后把答案写进 ticket 的 `## Resolution`，`status` 改成 `done`，并在本 map 的 Decisions so far 加一行。
- research 产物写到 `.scratch/trade-plan/research/`，由 ticket 链接，不推送 branch。

## Decisions so far

- [网格计划的适用边界与参数指标](03-grid-scope-and-metrics.md)：纳入本 map 做完整交易计划；只做个股；格距按 0.5–1× ATR(14) 动态定；盘后判定次日执行；破网规则作为回测变体选。
- [波段交易计划的规则模板](02-swing-plan-template.md)：三种买法各配一套（趋势突破 / 均线回踩加 MA60 过滤、理由失效位止损；超跌反弹不加过滤、2× ATR 兜底）；移动止盈三种口径交回测选；时间止损默认 10 日不达 +1R；放量不纳入波段。
- [everything 持仓与成本口径现状](08-everything-holdings-research.md)：持仓由流水推导；成本 = 周期净现金流 ÷ 股数（含费、卖出拉低、股息摊薄）；everything 是纯客户端，只能主动 POST 推给 quant；股息口径已确认以代码为准并校正文档。见 [调研底稿](research/everything-holdings.md)。
- [持仓与成本同步协议](04-holdings-sync-protocol.md)：everything 主动 POST 分账户持仓明细快照、quant 按代码加总不重算周期；成本只透传 avgCost + cycleStartDate；无鉴权；7 天标陈旧、从未同步时依赖持仓的离场提醒不启用。协议见 [docs/protocols/2026-12-20-持仓与成本同步协议.md](../../docs/protocols/2026-12-20-持仓与成本同步协议.md)。
- [回测验证口径](01-backtest-baseline.md)：先事件研究（单笔、筛模板与参数区间）再组合级回测（等权、同时持仓上限默认 5 只）；T 日判定 T+1 开盘成交，涨停作废、跌停与停牌顺延；费率万 0.8 全佣无最低无过户费 + 卖出印花税 0.05%，滑点单边 0.05%；等权全市场基准；样本 ≥100 笔且 ≥3 年、前 80/20 样本外；主统计区间 2010 起、退市股在库按当时可交易全体选股。
- [从筛选命中到计划激活](05-plan-lifecycle.md)：计划从命中行/自选/个股页手动加入，独立成表、不自动进自选；四态（待入场/持有中/已离场/已失效），同一标的一时间一张、待入场有效期 10 个交易日；入场提醒取确认条件首次满足的边沿；已入场以持仓快照未持有→持有的周期起始日自动匹配，加仓或未同步时手工确认兜底。
- [计划提醒与现有规则引擎的边界](07-plan-alert-boundary.md)：独立 `trade_plan` / `plan_event` 表与求值服务，复用信号内核、通知出口、每日推送上限与日报，不碰 `alert_rule` / `rule_state_event`；入场边沿记在计划上、不做静默回放；计划提醒与规则预警共用每日额度且计划先占；快照自动离场只收口 `snapshot` 来源的波段计划、`cycleStartDate` 变晚记旧计划离场且不推送；离场提醒每张计划一条边沿；行动条置顶独立计划段、观察条新增持有中计划段；同标的同日规则与计划不去重。
- [网格计划的档位与资金分配规则](09-grid-levels-and-capital.md)：上下沿取近 60 日最高/最低价、收盘判突破；格距 = k×ATR(14)，格数由区间推出并限 4–12 格；计划资金用户填、等额资金整手取整；空仓起步首次触档入场；逐格配对不留底仓、运行中卖光不结束；格位由计划台账按成交口径推进，网格不做快照消失自动收口；满格只留卖单，触上沿 `completed`，破下沿按回测破网变体。
- [回测结论的回写与呈现](06-results-feedback.md)：通过 = 有效交易 ≥100 笔且 ≥3 年 + 样本外期望 R > 0 + 组合级年化跑赢等权全市场基准；通过后回写筛选 `PRESETS` 与计划模板默认值（代码常量），摘掉「未校准」标注，未通过筛选保留标注、计划模板不提供；结论只进 `quant/docs/backtest/` 报告与页面标注，不新增回测页面、不进日报；回测离线 CLI 可重复运行，新报告不覆盖旧报告。

## Not yet specified

- 规则版基线跑出稳定正期望后，是否引入模型做候选排序或市场状态过滤（本 map 之外）。

## Deliverable

- [quant 买卖闭环 spec](../../quant/docs/specs/2026-12-21-quant-trade-plan.md)（2026-12-21，`ready-for-agent`）
- [持仓与成本同步协议](../../docs/protocols/2026-12-20-持仓与成本同步协议.md)（2026-12-20，v1 定稿）

## Out of scope

- 自动下单、券商对接（quant 只读行情，不接交易）。
- 盘中实时行情、盘中触发。
- 投资建议与收益承诺；所有输出仍是规则触发与统计分析。
- 训练机器学习模型（用户本轮明确不做）。
- `everything/` 的交易记录、做T、收益统计本身；本 map 只在协议里消费其持仓结果。
- 通用回测研究平台或任意自定义表达式策略。