# -*- coding: utf-8 -*-
"""硬过滤与因子历史门槛的共享常量（纯常量模块，无任何依赖）。

筛选方案（`screening`）、因子内核（`backtest.factors`）与策略配置默认值
（`backtest.strategy_config`）引用同一处数字，避免三处各写一套（ADR 0022「共用阈值」）。
"""
from __future__ import annotations

# 硬过滤门槛：库内最少 K 线根数、当日成交额下限（元）、当日收盘价下限（元）
MIN_BARS = 60
MIN_AMOUNT = 50_000_000.0
MIN_CLOSE = 2.0
# 因子计算当日要求的最少历史 K 线根数（与硬过滤 minBars 同值，同源引用）
MIN_HISTORY_BARS = MIN_BARS
