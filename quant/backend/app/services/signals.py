# -*- coding: utf-8 -*-
"""共享信号内核：规则预警与股票筛选共用的纯判定函数。

这里的函数只吃规则定义与 bar 序列，不碰存储、不写数据库、不推送通知。
规则求值复用它来产生边沿事件；股票筛选复用它来判断“当日是否满足”。
两条链路的窗口、复权与停牌口径因此保持同源。

口径（ADR 0005 / 0013）：
- 跨日比较一律使用后复权价（`adjClose`）；
- 停牌行不参与窗口；
- 指标窗口不足或数据缺失时返回 None，不用 0 兜底。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import fmean
from typing import Iterable, Protocol

# MA 类规则的窗口起点与其它规则不同（含当日），分类口径跟信号内核放在一起
MA_RULE_TYPES = ("ma_cross",)

# 触及类型：盘中与均线的关系及方向。四态带方向，加一个「未发生关系」的 none
TOUCH_CROSS_UP = "cross_up"
TOUCH_CROSS_DOWN = "cross_down"
TOUCH_UP = "touch_up"
TOUCH_DOWN = "touch_down"
TOUCH_NONE = "none"
TOUCH_TYPES = (TOUCH_CROSS_UP, TOUCH_CROSS_DOWN, TOUCH_UP, TOUCH_DOWN, TOUCH_NONE)

# 四态的中文词与判定放在同一处：筛选、均线位置、命中明细都从这里取，
# 不再由使用方各写一份（06 号票把它们从 screening 移到这里）。
TOUCH_LABELS = {
    TOUCH_CROSS_UP: "上穿",
    TOUCH_CROSS_DOWN: "下穿",
    TOUCH_UP: "上探未过",
    TOUCH_DOWN: "下探回升",
}


class RuleLike(Protocol):
    """信号内核只需要规则定义里的这三个字段；不依赖 storage 的 Rule 实体。"""

    type: str
    window: int
    threshold: float | None


@dataclass(frozen=True)
class Signal:
    """某一交易日的判定结果。`value` 是指标值，`price` 是判定所用的后复权价。"""

    satisfied: bool
    value: float | None
    threshold: float | None
    price: float | None


def trading_bars(bars: Iterable[dict]) -> list[dict]:
    """只保留可参与计算的交易日：非停牌且后复权价齐全。"""
    return [
        bar
        for bar in bars
        if int(bar.get("tradestatus", 1)) == 1 and bar.get("adjClose") is not None
    ]


def first_index(rule: RuleLike) -> int:
    """该规则能算出结果的最早下标。回放起点就取这里，不必回溯到数据起点。"""
    return rule.window - 1 if rule.type in MA_RULE_TYPES else rule.window


def touch_type(
    *,
    adj_open: float | None,
    adj_high: float | None,
    adj_low: float | None,
    adj_close: float | None,
    ma: float | None,
    prev_adj_close: float | None,
    prev_ma: float | None,
) -> str | None:
    """当日盘中与某条均线的关系及方向（均线位置的唯一口径，ADR 0014）。

    入参是当日后复权开高低收、当日与昨日均线值，外加昨收（跳空判方向要用）。
    返回四态之一或 `none`；均线或开盘价不可用（非有限、均线 ≤ 0）时返回 `None`，
    调用方据此把该条均线整体按「数据不足」处理——「算不出来」不能说成「今天没到线」。

    两种互斥情形，缺一必漏：

    - 振幅盖住均线（`adjLow ≤ ma ≤ adjHigh`）：方向由**当日开盘价所在侧**决定。
      只有 OHLC 时开盘价是唯一的出发侧锚点，用昨收会把跳空的日子判反。
    - 整个振幅在一侧：只可能是跳空穿越，方向回退到「昨收 vs 昨日均线」。

    已知上限：日线只有 OHLC，无法还原盘中先后顺序。同日先跌破、再拉回、又上穿
    只能记为 `cross_up`，本函数不声称能还原路径。
    """
    if any(value is None or not math.isfinite(value) for value in (adj_open, adj_high, adj_low, adj_close, ma)):
        return None
    if ma <= 0:
        return None

    if adj_low <= ma <= adj_high:
        if adj_open <= ma and adj_close > ma:
            return TOUCH_CROSS_UP
        if adj_open >= ma and adj_close < ma:
            return TOUCH_CROSS_DOWN
        if adj_close < ma:
            return TOUCH_UP
        if adj_close > ma:
            return TOUCH_DOWN
        # 收盘恰好落在均线上：开在上方是「下探回升」，开在下方是「上探未过」
        return TOUCH_DOWN if adj_open > ma else TOUCH_UP

    # 昨收或昨日均线不可用时判不出跳空方向，只能记「未发生关系」，不臆造方向
    if prev_adj_close is None or prev_ma is None:
        return TOUCH_NONE
    if not math.isfinite(prev_adj_close) or not math.isfinite(prev_ma) or prev_ma <= 0:
        return TOUCH_NONE
    if prev_adj_close <= prev_ma and adj_close > ma:
        return TOUCH_CROSS_UP
    if prev_adj_close >= prev_ma and adj_close < ma:
        return TOUCH_CROSS_DOWN
    return TOUCH_NONE


def signal_at(rule: RuleLike, bars: list[dict], index: int) -> Signal | None:
    """计算 `index` 处的判定结果；窗口不足或数据不完整时返回 None。"""
    if index < 0 or index >= len(bars):
        return None
    close = bars[index].get("adjClose")
    if close is None:
        return None
    start = first_index(rule)
    if index < start:
        return None

    window = rule.window
    if rule.type in MA_RULE_TYPES:
        window_bars = bars[index - window + 1 : index + 1]
        mean = fmean(bar["adjClose"] for bar in window_bars)
        return Signal(satisfied=close > mean, value=round(mean, 4), threshold=None, price=close)

    previous = bars[index - window : index]
    if rule.type == "breakout":
        highest = max(bar["adjClose"] for bar in previous)
        return Signal(satisfied=close > highest, value=highest, threshold=None, price=close)

    if rule.type == "oversold":
        highest = max(bar["adjClose"] for bar in previous)
        if highest <= 0:
            return None
        drop = (highest - close) / highest * 100
        return Signal(
            satisfied=drop >= (rule.threshold or 0.0),
            value=round(drop, 4),
            threshold=rule.threshold,
            price=close,
        )

    if rule.type in ("volume_surge", "volume_shrink"):
        volumes = [bar.get("volume") for bar in previous]
        if any(volume is None for volume in volumes):
            return None
        average = fmean(volumes)  # type: ignore[arg-type]
        today = bars[index].get("volume")
        if average <= 0 or today is None:
            return None
        ratio = today / average
        threshold = rule.threshold or 0.0
        satisfied = ratio >= threshold if rule.type == "volume_surge" else ratio <= threshold
        return Signal(satisfied=satisfied, value=round(ratio, 4), threshold=rule.threshold, price=close)

    return None
