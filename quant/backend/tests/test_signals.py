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
