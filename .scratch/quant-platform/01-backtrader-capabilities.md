---
id: 01
title: Backtrader 能力与吸收清单
status: done
type: research
blocked_by: []
---

## Question

Backtrader 具备哪些能力、其架构与设计思路有哪些值得吸收，又有哪些不适配本平台目标？

面向「日线多因子选股 / 组合因子选股 → 组合级回测 → 界面配置化动态策略」的目标，要回答：

- **引擎模型**：Cerebro、事件循环 steps、Data Feed、Indicator、Strategy、Broker/Order/Position 的模拟口径、Sizer、Analyzer/Observer、参数体系、多数据/多策略/多时间框架支持。
- **架构与设计思路**：哪些抽象值得吸收到自研引擎（如 feed/indicator/strategy/broker/analyzer 分层、线与最小周期机制、订单撮合模型、参数化与可组合），哪些属于其自身包袱。
- **适配性评估**：对横截面选股、A 股交易约束（T+1、涨跌停、停牌、复权、成本）、大规模日线（5000+ 标的 × 多年）、声明式界面配置编排的适配程度；逐项给出「直接嵌入 / 吸收设计 / 不采用」建议。
- **维护与生态现状**：版本、维护活跃度、许可、社区分支与替代（如 backtrader2、vectorbt 等，简略即可）。
- **对后续票的直接输入**：04 引擎选型、03 表达模型、05 防骗口径。

产出：`.scratch/quant-platform/research/backtrader-capabilities.md`。
不涉及：安装试用与性能实测（若简单可行可作为补充，不作为必需）。

## Resolution

**产品**：[research/backtrader-capabilities.md](research/backtrader-capabilities.md)（271 行，含官方链接与本机实测记录）。

**要点**：
- Backtrader 是纯 Python 事件回测框架（PyPI 1.9.78.123，2023-04 发布；GPLv3+；原作者 2023-04 后停更；官方仅声明到 Python 3.7，本机 3.13 实测基础链路可跑通）。
- 最值得吸收：① feed/indicator/strategy/broker/analyzer 分层；② 订单状态机与 created/executed 双时点留痕；③ 默认关闭的「作弊」口径开关；④ 参数化 + 外部装配；⑤ 可插拔成交量 filler/滑点语义、Sizer 与 Strategy 解耦。
- 最不适配：① 横截面选股是弱项（无排序原语、多 feed 取 min(dts)、新上市标的拖住整个策略）；② A 股约束零覆盖（实测零成交量 bar 照常成交、无 T+1/涨跌停/停牌/最低佣金/印花税/过户费）；③ 全市场规模性能差（实测 500 feed × 500 bar 约 5.8s，线性外推 5000 × 1250 bar 约 2.5 分钟/次、约 0.6GB）。
- 给 04 的倾向：不直接嵌入，选自研最小日线组合级引擎并吸收上述设计（方案 C）；若坚持嵌入，改造清单见报告 §5.1。
- 给 03 的输入：策略表达不照搬 Indicator 树，用「每日目标持仓表」作为策略与引擎的契约。给 05 的输入：T+1、涨跌停、停牌、费用、后复权收益 + 真实价成交全部需引擎自建。
