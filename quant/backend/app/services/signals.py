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

from dataclasses import dataclass
from statistics import fmean
from typing import Iterable, Protocol

# MA 类规则的窗口起点与其它规则不同（含当日），分类口径跟信号内核放在一起
MA_RULE_TYPES = ("ma_cross",)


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
