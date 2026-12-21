# -*- coding: utf-8 -*-
"""离线回测服务入口（11 号票波段 + 12 号票网格）。

实现位于 `backtest_engine`、`backtest_grid` 与 `backtest_report`；本模块作为对外
最高层入口，CLI（`python -m app.backtest_swing` / `python -m app.backtest_grid`）与测试
统一从这里调用 `run_swing_backtest` / `run_grid_backtest`。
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
from app.services.backtest_grid import (
    DEFAULT_BREAKDOWN_DROP_PCT,
    DEFAULT_BREAKOUT_DROP_PCT,
    DEFAULT_GRID_SCAN,
    DEFAULT_GRID_TOPIC,
    DEFAULT_PLAN_CAPITAL,
    GRID_VARIANTS,
    GRID_VARIANT_LABELS,
    GRID_VARIANT_CLEAR_ON_BREAK,
    GRID_VARIANT_STOP_ADD,
    GRID_VARIANT_STOP_ADD_CLEAR,
    run_grid_backtest,
)
from app.services.backtest_report import (
    render_grid_report,
    render_report,
    write_report,
)

__all__ = [
    "BENCHMARK_DRAWDOWN_THRESHOLD",
    "COMMISSION_RATE",
    "DEFAULT_INITIAL_CAPITAL",
    "DEFAULT_MAX_POSITIONS",
    "DEFAULT_SCAN",
    "DEFAULT_SLIPPAGE",
    "DEFAULT_TOPIC",
    "DEFAULT_BREAKDOWN_DROP_PCT",
    "DEFAULT_BREAKOUT_DROP_PCT",
    "DEFAULT_GRID_SCAN",
    "DEFAULT_GRID_TOPIC",
    "DEFAULT_PLAN_CAPITAL",
    "FORWARD_HORIZONS",
    "GRID_VARIANTS",
    "GRID_VARIANT_LABELS",
    "GRID_VARIANT_CLEAR_ON_BREAK",
    "GRID_VARIANT_STOP_ADD",
    "GRID_VARIANT_STOP_ADD_CLEAR",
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
    "render_grid_report",
    "render_report",
    "run_grid_backtest",
    "run_swing_backtest",
    "write_report",
]
