---
id: 03
title: 筛选预设「均线到线」
status: done
type: implementation
blocked_by: [01]
---

# 筛选预设「均线到线」

> **路径迁移注记（2026-12-01）**：本票为决策期记录，正文保留原样。文中口径文档现位于 `quant/docs/specs/`，验收材料位于 `quant/docs/reports/`。

> **本票已由 `.scratch/ma-position/issues/04-screening-ma-touch.md` 取代**，口径以 `docs/specs/2026-12-01-quant-ma-position-snapshot.md` 为准。本文件保留为决策期记录，不再更新。

## 问题

`/ma` 页只服务已在自选里的票（位置读数）。「从全市场捞刚碰到某条均线的票」是**发现**，属于筛选的职责（ADR 0013）。按 ADR 0014 决策 5，在 `app/services/screening.py` 加第五个预设，不新增服务、不新增表。

## 预设定义

```python
MA_TOUCH = "ma_touch"

{
    "id": MA_TOUCH,
    "label": "均线到线",
    "description": "今日价格触及指定均线",      # 中性表述，不写「支撑」「买点」
    "defaults": {"window": 20, "side": "any"},
    "params": [
        {"name": "window", "label": "均线", "type": "enum",
         "options": [5, 20, 60], "default": 20},
        {"name": "side", "label": "方向", "type": "enum",
         "options": ["any", "up", "down"], "default": "any"},
    ],
}
```

`side` 语义对齐四态 `touchType`（见 01 号票第 6 条）：`any` = 四态任一；`up` = `cross_up` 或 `touch_up`（向上方向的触及）；`down` = `cross_down` 或 `touch_down`（向下方向的触及）。**不再用「收盘落在哪一侧」定义方向**——那是 `closeSide` 的职责，两个概念混用会让「下探回升」被错判成向上。

## 判定

取 `_load_window(store, trade_date, max(MIN_BARS, window + 1))`——比均线窗口多一天，用来算昨日均线。

**判定函数不在这里新写**：与 `/ma` 快照共用同一个 `touch_type` 实现，放在 `app/services/signals.py`（信号内核），入参为 `adjOpen/adjHigh/adjLow/adjClose/prevAdjClose` 与 `ma/prevMa`。筛选只做预过滤与排序。这样「盘中触及方向」只有一份口径，不会出现筛选说上探、快照说下探。

```
seg        = window.adj[start:end]
ma         = seg[-window:].mean()
ma_prev    = seg[-window-1:-1].mean()
adj_open   = window.open[last] * window.back_factor[last]
close, prev_close = seg[-1], seg[-2]
high, low  = window.adj_high[last], window.adj_low[last]

touch = touch_type(adj_open, high, low, close, prev_close, ma, ma_prev)
```

`touch` 为 `none` 时不命中；再按 `side` 过滤四态。`ma` / `ma_prev` 非有限或 `<= 0` 时跳过（不拿 0 兜底）。

**两种情形都必须覆盖**（与快照同一套）：跳空高开越过均线时 `[low, high]` 全在均线上方、振幅不盖住均线，只能靠昨收与昨日均线判 `cross_up`；而振幅盖住均线时，方向只能靠开盘价判。只实现其中一种必漏。

## 排序与结果

- 排序键：`(0 if close > ma else 1, -amount, code)` —— 收盘站上的优先，其次成交额降序，最后按代码稳定排序。
- `evidence` 用四态方向词（与日报同一套映射）：`f"MA{window} 下探回升，收盘 {dev:+.1f}%"`，`dev = (close - ma) / ma * 100`。
- 条目在 `_item()` 基础上追加 `ma`、`deviationPct`、`touchType`（四态之一），供前端本地排序与标记。
- `ranking`：`{"metric": "deviationPct", "direction": "asc", "label": "贴近均线"}`，并保留「收盘站上优先」的说明。
- `MAX_ITEMS`、`truncated`、`universeCount` 沿用 `_result()`，不另造。

## 三个实现坑

1. **`_normalize_params` 的返回类型是 `tuple[int | float, ...]`**，`side` 是字符串，需把注解放宽为 `tuple[int | float | str, ...]`，否则 `_cached_run` 的 lru_cache 签名与解析处类型不符（运行期不报错，但类型检查与后续维护会误导）。
2. **`MIN_BARS = 60` 的 universe 门槛不变**，MA60 需要 61 根；只有 60 根的标的会被 `end - start < window + 1` 跳过，属「数据不足」，与现有效果一致，不额外放宽。
3. **前端 `ScreeningPage` 的参数区是硬编码的**（`nParam` / `thresholdParam` / `kParam` / `pctParam` 各自一段），不是纯元数据驱动。需新增 `windowParam` + `sideParam` 两块控件与对应默认值，空态文案也要为「均线到线」补一条（否则显示默认提示）。

## 验收

| 场景 | 断言 |
|---|---|
| 跳空高开越过均线 | 振幅未盖住均线仍命中，`touchType = cross_up` |
| 跳空高开后当日下探均线又收回 | `touchType = touch_down`，不能因昨收在下方误判 `touch_up` |
| 盘中下探均线后收回上方 | `touchType = touch_down`；`side=down` 命中、`side=up` 不命中 |
| 盘中上探均线后回落下方 | `touchType = touch_up`；`side=up` 命中、`side=down` 不命中 |
| 停牌日 | 该标的不进结果，且不报错 |
| 只有 60 根日线、查 MA60 | 跳过（数据不足），不产生 0 值或异常 |
| 大跌日命中数百只 | 返回 `total` 全量、`items` 截断 100、`truncated=true` |
| 估算范围 | 现有 `_in_universe` 五项硬过滤照常生效，ST/低成交额/2 元以下不出现 |
| 与 `/ma` 同口径 | 同一只票同一日均线值、`touchType` 与快照接口完全一致 |

性能：全市场 MA20 到线为 5000 只 × 21 天滑动均值，纯 numpy，单次 P95 < 1s（与现有四方案同量级；`_load_window` 一次取数，不逐只读）。

人工清单：`/screen` 页新增 Tab 可见、参数切换后结果变化、命中条目可加入自选后被 `/ma` 页覆盖。

## 边界

- 不写库、不推送、不入日报（ADR 0013 v1 约定不变）。
- 不在 `/ma` 页加「扫描全市场」开关（ADR 0014 决策 5）。
- 不对结果给「买入」「支撑有效」这类判断，`evidence` 只陈述事实。

## Resolution

2026-12-04 收账：本文件是**决策期记录**，实现已由 `issues/04-screening-ma-touch.md` 完成并关闭（`Status: done`）。

- 落地位置：`app/services/screening.py` 的第五个预设 `ma_touch`；判定不另写一份，与快照共用 `signals.touch_type`。
- 本文点出的三处实现坑都已按票面处理：`_normalize_params` 的返回类型放宽以容纳字符串 `side`、`MIN_BARS = 60` 门槛不变、前端参数区补 `window` 与 `side` 两块控件与空态文案。
- 口径文档：`quant/docs/specs/2026-12-01-quant-ma-position-snapshot.md`。
- 口径漂移已有断言守住：同一份 fixture 下同一只票同日的均线值与 `touchType` 与快照接口完全相等。
