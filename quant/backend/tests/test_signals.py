# -*- coding: utf-8 -*-
"""共享信号内核：规则预警与股票筛选共用的纯判定函数。"""
from __future__ import annotations

from app.services import signals
from app.storage.meta_db import Rule

from factories import adj_bars


def make_rule(type: str, window: int, threshold: float | None = None) -> Rule:
    return Rule(
        id=1,
        type=type,
        name=type,
        scope="watchlist",
        scope_code=None,
        window=window,
        threshold=threshold,
        enabled=True,
        created_at="2026-01-01T00:00:00+08:00",
    )


def test_first_index_matches_rule_type():
    assert signals.first_index(make_rule("breakout", 60)) == 60
    assert signals.first_index(make_rule("ma_cross", 20)) == 19


def test_signal_kernel_breakout_uses_previous_window():
    rule = make_rule("breakout", 3)
    bars = adj_bars([10, 12, 11, 12.5])

    signal = signals.signal_at(rule, bars, 3)

    assert signal is not None
    assert signal.satisfied is True
    assert signal.value == 12
    assert signal.price == 12.5


# --- 触及判定（均线位置的唯一口径） ---------------------------------------

def touch(open_: float, high: float, low: float, close: float, ma: float,
          prev_close: float | None = 10.0, prev_ma: float | None = 10.0) -> str | None:
    return signals.touch_type(
        adj_open=open_,
        adj_high=high,
        adj_low=low,
        adj_close=close,
        ma=ma,
        prev_adj_close=prev_close,
        prev_ma=prev_ma,
    )


def test_touch_type_inside_amplitude_uses_open_side():
    # 振幅盖住均线：方向由当日开盘价所在侧决定
    assert touch(open_=9.5, high=10.5, low=9.4, close=10.5, ma=10.0) == "cross_up"
    assert touch(open_=10.5, high=10.6, low=9.5, close=9.6, ma=10.0) == "cross_down"
    assert touch(open_=9.6, high=10.2, low=9.5, close=9.9, ma=10.0) == "touch_up"
    assert touch(open_=10.4, high=10.5, low=9.9, close=10.2, ma=10.0) == "touch_down"


def test_touch_type_gap_through_uses_previous_close():
    # 整个振幅在一侧：只能是跳空穿越，方向回退到「昨收 vs 昨日均线」
    assert touch(open_=10.8, high=11.0, low=10.6, close=11.0, ma=10.2) == "cross_up"
    assert touch(open_=9.2, high=9.4, low=9.0, close=9.0, ma=9.8) == "cross_down"


def test_touch_type_gap_stays_on_one_side_is_none():
    # 昨收已在均线上方、今日整天也在上方：只是继续走高，不算到线
    assert touch(open_=9.7, high=9.8, low=9.6, close=9.7, ma=9.2, prev_close=9.5, prev_ma=9.1) == "none"


def test_touch_type_gap_open_above_but_dip_back_is_not_reverse_judged():
    # 跳空高开后当日下探均线又收回：开盘价在上方，不能因昨收在下方误判成上探
    assert touch(open_=10.9, high=11.0, low=10.05, close=10.5, ma=10.1) == "touch_down"


def test_touch_type_reports_missing_data_as_none_value():
    # 均线非有限 / 均线 <= 0 / 开盘价非有限：整条均线按数据不足处理，不返回 "none"
    assert touch(open_=9.5, high=10.5, low=9.4, close=10.5, ma=float("nan")) is None
    assert touch(open_=9.5, high=10.5, low=9.4, close=10.5, ma=0.0) is None
    assert touch(open_=float("nan"), high=10.5, low=9.4, close=10.5, ma=10.0) is None
