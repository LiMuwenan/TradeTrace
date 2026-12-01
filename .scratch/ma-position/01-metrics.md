---
id: 01
title: 均线位置的指标口径
status: done
type: decision
blocked_by: []
---

# 均线位置的指标口径

## 问题

「相对均线的位置」有多个可选口径，不钉死就会在实现时各写一套，前端看到的数字对不上后端推送的数字。

## 口径

**1. 均线集合**：MA5 / MA20 / MA60 三条，短中长各一条。

**2. 窗口含当日**：MA_N = 最近 N 个有效交易日的后复权收盘价均值，含当日。与现有 `signals.py` 的 `ma_cross` 一致（`bars[index-window+1:index+1]`），不另立口径。

**3. 复权**：一律后复权。均线用 `adjClose` 计算，比较用 `adjClose` / `adjHigh` / `adjLow`。原始价跨一次分红除权会凭空出现「跌破均线」（ADR 0005 / 0012）。

**4. 停牌与缺失**：`tradestatus != 1` 或 `adjClose` 为空的行不进窗口（复用 `signals.trading_bars`）。有效样本不足 N 条时 `ma = null`，显示「—」，**不得用 0 或部分窗口兜底**。

**5. 偏离**

```
deviationPct = (adjClose - ma) / ma * 100     // 正 = 在均线上方
```

保留 2 位小数。

**6. 收盘侧与盘中触及：拆成两个独立字段**

原「当日位置三态」（全天上方 / 全天下方 / 盘中穿越）把两件事混在一个字段里，答不了「盘中到过哪条线、是上还是下」。改为两个字段：

`closeSide` —— 收盘在均线哪一侧，收盘只有一个价，只有两种取值：

| 条件 | 值 |
|---|---|
| `adjClose > ma` | `above` |
| `adjClose < ma` | `below` |
| `adjClose == ma` | `above`（等于视为站上，避免第三态） |

`touchType` —— 盘中与均线的关系及方向。分两种情形，先判振幅是否盖住均线，两组互斥：

**情形 A：`adjHigh >= ma >= adjLow`（均线落在当日振幅内）**，方向由后复权开盘价 `adjOpen = open × back_factor` 定（用窗口已有的 `back_factor` 现算，不改存储）：

| 条件 | 值 | 含义 |
|---|---|---|
| `adjOpen <= ma && adjClose > ma` | `cross_up` | 从下方上穿，收在上方 |
| `adjOpen >= ma && adjClose < ma` | `cross_down` | 从上方下穿，收在下方 |
| `adjOpen < ma && adjClose < ma` | `touch_up` | 上探未过，收在下方 |
| `adjOpen > ma && adjClose > ma` | `touch_down` | 下探回升，收在上方 |

**情形 B：`[adjLow, adjHigh]` 整个在一侧（振幅未盖住均线）**，只可能是跳空穿越，用昨收与昨日均线定：

| 条件 | 值 | 含义 |
|---|---|---|
| `prevAdjClose <= prevMa && adjClose > ma` | `cross_up` | 跳空上穿 |
| `prevAdjClose >= prevMa && adjClose < ma` | `cross_down` | 跳空下穿 |
| 其余 | `none` | 当日未与均线发生关系 |

`prevMa` 为同口径的昨日均线（`window + 1` 根数据才够）。**两种情形都必需**：只看情形 A 会漏掉跳空穿越；只看昨收会误判盘中方向（跳空高开后当日是「从上方下探」，用昨收会被算成「从下方上探」）。

**数据粒度限制**：日线只有 OHLC，无法还原盘中先后顺序。同日先跌破、再拉回、又上穿，只能归为 `cross_up`，不能记为「先下后上」。页面与推送文案不得暗示能还原路径。

**7. 较昨日偏离变化**

```
deltaPp = 今日 deviationPct - 昨日 deviationPct    // 单位 pp（百分点）
```

昨日窗口不足则为 `null`。用途：区分「刚走强」与「高位回落」——+7.8% 但 `deltaPp = -0.2` 与 +3.5% 但 `deltaPp = +2.3` 是两回事。

**8. 连续同侧天数**

从当日往回数，收盘价连续位于均线同一侧的交易日数，跳过停牌日，方向翻转则重置为 1。用途：站上第 1 天的 +3% 可能是假突破，站上第 30 天的 +3% 是既成事实。

**9. 多头排列**

只用三条均线值判定，不看斜率：

| 条件 | 值 |
|---|---|
| `ma5 > ma20 > ma60` | `bull`（多头排列） |
| `ma5 < ma20 < ma60` | `bear`（空头排列） |
| 其余 | `mixed`（纠缠） |

任一条均线为 `null` 时整体为 `null`。

**10. 到线（事件口径，供日报与推送使用）**

「到线」= `touchType != none`（四态任一），与偏离幅度无关，**不设阈值**。方向随 `touchType` 一起带出，日报文案据此写成「上探未过」「下探回升」「上穿」「下穿」，而不是笼统的「触及」。

因此日报/推送里的到线列表天然带方向，不需要另外再判一次。

**11. 默认排序**：按 `|deviationPct(MA20)|` 降序（MA20 为最常用参考），前端可切换按任一条均线排序。

## Resolution

口径已定稿并收进 `quant/docs/specs/2026-12-01-quant-ma-position-snapshot.md`（Implementation Decisions 的「指标口径」与「触及判定」两节），实现落在 `.scratch/ma-position/issues/01-single-stock-ma-readings.md`；落地文件与 `signals.py` 的复用边界在实现完成后回填。
