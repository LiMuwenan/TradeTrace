# -*- coding: utf-8 -*-
"""波段离线回测服务入口（11 号票）。

实现位于 `backtest_engine` 与 `backtest_report`；本模块作为对外最高层入口，
CLI（`python -m app.backtest_swing`）与测试统一从这里调用 `run_swing_backtest`。
"""
from __future__ import annotations

from app.services.backtest_engine import (
    BENCHMARK_DRAWDOWN_THRESHOLD,
    COMMISSION_RATE,
    DEFAULT_INITIAL_CAPITAL,
    DEFAULT_MAX_POSITIONS,
    DEFAULT_SCAN,
    DEFAULT_SLIPPAGE,
    DEFAULT_TOPIC,
    FORWARD_HORIZONS,
    MAIN_START_DATE,
    MIN_VALID_TRADES,
    PRELIMINARY_MIN_TRADES,
    SELL_FEE_RATE,
    SLIPPAGE_SENSITIVITY,
    STAMP_DUTY_RATE,
    BacktestConfigError,
    BacktestDataError,
    BacktestError,
    classify_sample,
    run_swing_backtest,
)
from app.services.backtest_report import render_report, write_report

__all__ = [
    "BENCHMARK_DRAWDOWN_THRESHOLD",
    "COMMISSION_RATE",
    "DEFAULT_INITIAL_CAPITAL",
    "DEFAULT_MAX_POSITIONS",
    "DEFAULT_SCAN",
    "DEFAULT_SLIPPAGE",
    "DEFAULT_TOPIC",
    "FORWARD_HORIZONS",
    "MAIN_START_DATE",
    "MIN_VALID_TRADES",
    "PRELIMINARY_MIN_TRADES",
    "SELL_FEE_RATE",
    "SLIPPAGE_SENSITIVITY",
    "STAMP_DUTY_RATE",
    "BacktestConfigError",
    "BacktestDataError",
    "BacktestError",
    "classify_sample",
    "render_report",
    "run_swing_backtest",
    "write_report",
]
