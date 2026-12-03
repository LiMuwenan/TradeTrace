# -*- coding: utf-8 -*-
"""结果行「为什么命中」的结构化明细（06 号票）。

形状固定为 `{label, actual, expected, passed}`（01 号 map 定的契约）：

- `label` 中文短标签，指出在比什么；
- `actual` / `expected` 是**可直接展示的字符串**，单位与小数位在服务端定死，
  前端只排版，不在页面里重算指标或另写一套格式；
- `passed` 是布尔结论，恒为 Python `bool`（numpy 的 bool_ 不能直接进 JSON）。

`tone` 是契约外的附加字段：只在有方向的数值（涨跌幅、突破幅度）上给 `up` / `down`，
让前端按 A 股口径上色（涨红跌绿），不必从字符串里猜正负号；其余项为 `None`。

格式化与 `web/src/lib/format.js` 同口径：价格两位小数、百分比一位小数带 `%`、
成交额用「亿/万」、量比两位小数。
"""
from __future__ import annotations

import math

from app.services.signals import (
    TOUCH_CROSS_DOWN,
    TOUCH_CROSS_UP,
    TOUCH_DOWN,
    TOUCH_LABELS,
    TOUCH_NONE,
)

TONE_UP = "up"
TONE_DOWN = "down"

MISSING = "—"


def item(
    label: str,
    actual: str,
    expected: str,
    passed: bool | None,
    tone: str | None = None,
) -> dict:
    """构造一条明细；`passed` 显式转成内置 bool，避免 numpy 标量写进 JSON。

    `passed` 取 `None` 表示**这一项没有判定**：参考值（均线值、方向依据）或该方案不使用的
    过滤条件。给它们写 `True` 会在页面上打一个「满足」的对勾，那是陈述不成立的事实。
    """
    return {
        "label": label,
        "actual": actual,
        "expected": expected,
        "passed": None if passed is None else bool(passed),
        "tone": tone,
    }


def price(value: object) -> str:
    """价格：两位小数；缺数给长横，不拿 0 顶替。"""
    number = _finite(value)
    return MISSING if number is None else f"{number:.2f}"


def percent(value: object, *, signed: bool = False) -> str:
    """百分比：一位小数。`signed=True` 用于涨跌幅、突破幅度这类有方向的数。"""
    number = _finite(value)
    if number is None:
        return MISSING
    return f"{number:+.1f}%" if signed else f"{number:.1f}%"


def ratio(value: object) -> str:
    """倍数（量比）：两位小数。"""
    number = _finite(value)
    return MISSING if number is None else f"{number:.2f}"


def amount(value: object) -> str:
    """成交额 / 市值：与列表列同一套「亿/万」，不在这里另写一份换算。"""
    number = _finite(value)
    if number is None:
        return MISSING
    if abs(number) >= 100_000_000:
        return f"{number / 100_000_000:.2f} 亿"
    if abs(number) >= 10_000:
        return f"{number / 10_000:.0f} 万"
    return f"{number:.0f}"


def tone_of(value: object) -> str | None:
    """涨跌色语义：正数给 up、负数给 down，0 与缺数不上色。"""
    number = _finite(value)
    if number is None or number == 0:
        return None
    return TONE_UP if number > 0 else TONE_DOWN


def _finite(value: object) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def touch_rows(
    *,
    ma: float,
    high: float,
    low: float,
    adj_open: float,
    close: float,
    touch: str,
    prev_close: float | None = None,
    prev_ma: float | None = None,
    window: int | None = None,
) -> list[dict]:
    """均线到线的四行明细：均线值、最高/最低、触及方向、方向依据。

    筛选的 `ma_touch` 与 `/ma-positions` 的每一条均线都调这里，两处不可能各算一套；
    参数全部是后复权口径（与 `signals.touch_type` 的入参同源）。
    """
    covered = low <= ma <= high
    prefix = f"MA{window} " if window is not None else ""
    return [
        # 均线值是参考项：没有阈值可比，`passed` 留空，页面不打对勾
        item(f"{prefix}均线值", price(ma), "—", None),
        item(
            "当日最高 / 最低",
            f"{price(high)} / {price(low)}",
            f"覆盖 {price(ma)}",
            covered,
        ),
        item(
            "触及方向",
            TOUCH_LABELS.get(touch, "未到线"),
            "四态之一",
            touch != TOUCH_NONE,
        ),
        item(
            "方向依据",
            _direction_text(
                ma=ma,
                high=high,
                low=low,
                adj_open=adj_open,
                close=close,
                prev_close=prev_close,
                prev_ma=prev_ma,
                covered=covered,
                touch=touch,
            ),
            "—",
            None,
        ),
    ]


def _direction_text(
    *,
    ma: float,
    high: float,
    low: float,
    adj_open: float,
    close: float,
    prev_close: float | None,
    prev_ma: float | None,
    covered: bool,
    touch: str,
) -> str:
    """把「为什么是这个方向」摊成一句。

    措辞按**已判出的四态**组织，不重新推一遍方向：同一行里「触及方向」与「方向依据」
    因此不可能互相矛盾（开盘恰好贴线这类边界由 `touch_type` 决定，这里只描述结果）。
    """
    if covered:
        if touch == TOUCH_CROSS_UP:
            return f"振幅盖住均线：开盘 {price(adj_open)} ≤ 均线，收盘 {price(close)} > 均线"
        if touch == TOUCH_CROSS_DOWN:
            return f"振幅盖住均线：开盘 {price(adj_open)} ≥ 均线，收盘 {price(close)} < 均线"
        if touch == TOUCH_DOWN:
            return (
                f"振幅盖住均线：开盘 {price(adj_open)} 在均线上方，盘中最低 {price(low)} 跌破，"
                f"收盘 {price(close)} 收回"
            )
        return (
            f"振幅盖住均线：开盘 {price(adj_open)} 在均线下方，盘中最高 {price(high)} 上探，"
            f"收盘 {price(close)} 未站上"
        )

    side = "上方" if close > ma else "下方"
    if touch == TOUCH_NONE:
        # 整段在一侧、昨收今收同侧：不是穿越，如实说「未发生穿越」，不硬套跳空句式
        return f"振幅整段在均线{side}，昨收与今收同侧，未发生穿越"
    if prev_close is None or prev_ma is None:
        return "振幅整段在均线一侧，且缺昨日数据，判不出方向"
    prev_side = "≤" if prev_close <= prev_ma else ">"
    close_side = ">" if close > ma else "<"
    return (
        f"跳空：昨收 {price(prev_close)} {prev_side} 昨日均线 {price(prev_ma)}，"
        f"今收 {price(close)} {close_side} 均线"
    )
