# -*- coding: utf-8 -*-
"""波段交易计划离线回测引擎（11 号票）。

只读 Parquet 行情，不访问数据库、不访问网络、不读写业务 HTTP 服务。口径来源：
`.scratch/trade-plan/01-backtest-baseline.md`、`02-swing-plan-template.md` 与
`quant/docs/specs/2026-12-21-quant-trade-plan.md`「离线回测与校准」。

两条链路：
1. 事件研究：T 日收盘按模板出信号、T+1 开盘入场；统计固定持有期 1/3/5/10/20 日
   前瞻收益与规则退出（初始止损 + 三种移动止盈变体 + 时间止损）的胜率、盈亏比、
   期望 R、持有天数分布、MFE/MAE；参数扫描只在这一层做。
2. 组合级回测：同一时间窗的信号进同一份资金，等权仓位、同时持仓上限默认 5 只，
   满仓后的新信号按固定顺序丢弃（信号日成交额降序、代码升序），输出资金曲线指标。

复权与成交口径（ADR 0005 / 01 号票）：
- 信号判定、指标计算与持仓收益用后复权价；
- 撮合与费用用当日不复权开盘价；
- 除权日不剔除，涨跌停按当日 `preclose` 与板块限幅判断。
"""
from __future__ import annotations

import bisect
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
import pandas as pd

from app.config import Settings
from app.services import indicators, plan_templates
from app.services import plan_eval as plan_eval_service
from app.services.signals import (
    TOUCH_CROSS_UP,
    TOUCH_DOWN,
    signal_at,
    touch_type,
)
from app.storage.parquet_store import MarketDataError, ParquetStore

# --- 回测口径常量（费率属回测模块常量，写进报告表头，不进 config.toml） ----------

COMMISSION_RATE = 0.00008  # 万 0.8，全佣（含规费），无最低佣金、无过户费
STAMP_DUTY_RATE = 0.0005  # 卖出印花税 0.05%
SELL_FEE_RATE = COMMISSION_RATE + STAMP_DUTY_RATE
DEFAULT_SLIPPAGE = 0.0005  # 单边滑点 0.05%
SLIPPAGE_SENSITIVITY = (0.0, 0.0005, 0.001)

MAIN_START_DATE = "2010-01-01"
DEFAULT_TOPIC = "swing-backtest"
DEFAULT_MAX_POSITIONS = 5
DEFAULT_INITIAL_CAPITAL = 1_000_000.0
LOAD_WARMUP_DAYS = 150

FORWARD_HORIZONS = (1, 3, 5, 10, 20)

MIN_VALID_TRADES = 100
PRELIMINARY_MIN_TRADES = 30
MIN_YEARS = 3
BENCHMARK_DRAWDOWN_THRESHOLD = 0.10
TRADING_DAYS_PER_YEAR = 252

SAMPLE_DECISION = "可下结论"
SAMPLE_PRELIMINARY = "初步观察"
SAMPLE_INSUFFICIENT = "样本不足（不展示胜率）"

HOLDING_BUCKETS = (
    ("1", 1, 1),
    ("2-3", 2, 3),
    ("4-5", 4, 5),
    ("6-10", 6, 10),
    ("11-20", 11, 20),
    (">20", 21, None),
)

REASON_LABELS = {
    "initial_stop": "初始止损",
    "trailing_ma_break": "跌破均线",
    "trailing_chandelier": "吊灯止损",
    "trailing_drawdown": "最高收盘回撤",
    "time_stop": "时间止损",
}

# 默认参数扫描：一次只动一个参数，其余取模板默认/调用方覆盖值
DEFAULT_SCAN: dict[str, dict[str, list[Any]]] = {
    plan_templates.TREND_BREAKOUT: {
        "minVolumeRatio": [0.8, 1.0, 1.5],
        "maxDeviationPct": [8.0, 10.0, 12.0],
        "timeStopDays": [5, 10, 15],
    },
    plan_templates.MA_PULLBACK: {
        "pullbackMaWindow": [10, 20],
        "maxDeviationPct": [8.0, 10.0],
        "timeStopDays": [5, 10, 15],
    },
    plan_templates.OVERSOLD_REBOUND: {
        "oversoldThreshold": [10.0, 15.0, 20.0],
        "atrStopMult": [1.5, 2.0, 2.5],
        "timeStopDays": [5, 10, 15],
        "maxDeviationPct": [8.0, 10.0],
    },
}


class BacktestError(Exception):
    """离线回测业务异常基类。"""


class BacktestConfigError(BacktestError):
    """回测配置/参数非法。"""


class BacktestDataError(BacktestError):
    """行情数据不可读或为空。"""


# --- 数据结构 ---------------------------------------------------------------


@dataclass(frozen=True)
class _KernelRule:
    window: int
    type: str
    threshold: float | None = None


@dataclass(frozen=True)
class Signal:
    code: str
    template_id: str
    signal_date: str
    signal_bar_idx: int
    signal_raw_idx: int
    initial_stop: float
    amount: float
    signal_close: float


@dataclass(frozen=True)
class RuleTrade:
    code: str
    signal_date: str
    entry_date: str
    entry_ref: float
    initial_stop: float
    risk: float
    exit_signal_date: str
    exit_date: str
    exit_ref: float
    holding_days: int
    mfe: float | None
    mae: float | None
    reasons: tuple[str, ...]
    entry_bar_idx: int
    exit_bar_idx: int


@dataclass(frozen=True)
class StockSeries:
    code: str
    raw: list[dict]
    bars: list[dict]
    bar_raw_indices: list[int]
    raw_index_by_date: dict[str, int]
    bar_index_by_date: dict[str, int]


@dataclass
class _PortfolioPosition:
    code: str
    shares: float
    entry_date: str
    signal_date: str
    entry_bar_idx: int
    entry_raw_idx: int
    entry_ref: float
    initial_stop: float
    risk: float
    target: float
    spend: float
    buy_fee: float
    highest_close: float
    last_close: float
    exit_pending: bool = False
    exit_signal_date: str | None = None
    exit_reasons: tuple[str, ...] = ()


# --- 通用工具 ---------------------------------------------------------------


def _finite(value: object) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _mean(values: Sequence[float]) -> float | None:
    return float(np.mean(values)) if values else None


def _median(values: Sequence[float]) -> float | None:
    return float(np.median(values)) if values else None


def _percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    return float(np.percentile(values, q))


def classify_sample(count: int) -> str:
    """样本门槛分类：≥100 可下结论；30–99 初步观察；<30 不展示胜率。"""
    if count >= MIN_VALID_TRADES:
        return SAMPLE_DECISION
    if count >= PRELIMINARY_MIN_TRADES:
        return SAMPLE_PRELIMINARY
    return SAMPLE_INSUFFICIENT


def _win_rate(values: Sequence[float]) -> float | None:
    if len(values) < PRELIMINARY_MIN_TRADES:
        return None
    return sum(1 for value in values if value > 0) / len(values)


def _validate_iso_date(value: str, label: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise BacktestConfigError(f"{label}应为 YYYY-MM-DD，当前为 {value!r}") from exc


# --- 行情准备 ---------------------------------------------------------------


def _build_stocks(frame: pd.DataFrame) -> dict[str, StockSeries]:
    if frame.empty:
        return {}
    stocks: dict[str, StockSeries] = {}
    for code, group in frame.groupby("code", sort=True):
        raw: list[dict] = []
        for record in group.to_dict("records"):
            trade_status_value = record.get("tradestatus")
            is_st_value = record.get("isST")
            raw.append(
                {
                    "date": str(record["date"]),
                    "code": str(code),
                    "open": _finite(record.get("open")),
                    "high": _finite(record.get("high")),
                    "low": _finite(record.get("low")),
                    "close": _finite(record.get("close")),
                    "preclose": _finite(record.get("preclose")),
                    "volume": _finite(record.get("volume")),
                    "amount": _finite(record.get("amount")),
                    "turn": _finite(record.get("turn")),
                    "pctChg": _finite(record.get("pctChg")),
                    "isST": 0 if pd.isna(is_st_value) else int(is_st_value),
                    "tradestatus": 1
                    if pd.isna(trade_status_value)
                    else int(trade_status_value),
                    "backFactor": _finite(record.get("backFactor")) or 1.0,
                    "adjOpen": _finite(record.get("adjOpen")),
                    "adjHigh": _finite(record.get("adjHigh")),
                    "adjLow": _finite(record.get("adjLow")),
                    "adjClose": _finite(record.get("adjClose")),
                }
            )
        bars: list[dict] = []
        bar_raw_indices: list[int] = []
        raw_index_by_date: dict[str, int] = {}
        bar_index_by_date: dict[str, int] = {}
        for raw_index, row in enumerate(raw):
            raw_index_by_date[row["date"]] = raw_index
            if int(row["tradestatus"]) == 1 and row.get("adjClose") is not None:
                bar_index_by_date[row["date"]] = len(bars)
                bars.append(row)
                bar_raw_indices.append(raw_index)
        stocks[str(code)] = StockSeries(
            code=str(code),
            raw=raw,
            bars=bars,
            bar_raw_indices=bar_raw_indices,
            raw_index_by_date=raw_index_by_date,
            bar_index_by_date=bar_index_by_date,
        )
    return stocks


def _to_array(values: Iterable[float | None]) -> np.ndarray:
    return np.array(
        [np.nan if value is None else float(value) for value in values],
        dtype=float,
    )


def _rolling_prev_max(closes: np.ndarray, window: int) -> np.ndarray:
    if window < 1:
        return np.full(len(closes), np.nan)
    return pd.Series(closes).rolling(window).max().shift(1).to_numpy(dtype=float)


def _limit_down_hit(code: str, raw: list[dict], index: int) -> bool:
    """跌停判定：与计划求值/筛选共用板块限幅与容差，只看当日开盘价相对 preclose。"""
    row = raw[index]
    if int(row.get("tradestatus", 1)) != 1:
        return False
    preclose = _finite(row.get("preclose"))
    open_px = _finite(row.get("open"))
    if preclose is None or open_px is None or preclose <= 0:
        return False
    if plan_eval_service._no_price_limit(code, raw, index):  # noqa: SLF001
        return False
    is_st = bool(int(row.get("isST") or 0))
    limit = plan_eval_service._limit_pct(code, is_st)  # noqa: SLF001
    pct = (open_px - preclose) / preclose * 100
    return pct <= -(limit - plan_eval_service.LIMIT_TOLERANCE)


def _limit_up_hit(code: str, raw: list[dict], index: int) -> bool:
    return plan_eval_service._bar_hits_limit_up(code, raw, index)  # noqa: SLF001


def _find_sell_raw_index(code: str, raw: list[dict], exit_signal_raw_idx: int) -> int | None:
    """从离场信号日之后找第一个可成交日开盘：停牌与跌停顺延，数据结束算未成交。"""
    for index in range(exit_signal_raw_idx + 1, len(raw)):
        row = raw[index]
        if int(row.get("tradestatus", 1)) != 1:
            continue
        if _limit_down_hit(code, raw, index):
            continue
        if _finite(row.get("adjOpen")) is None or _finite(row.get("open")) is None:
            continue
        return index
    return None


# --- 入场信号判定（复用共享指标 / 信号内核） ---------------------------------


def _detect_signals(
    stock: StockSeries,
    template_id: str,
    params: dict,
    sample_start: str,
    sample_end: str,
) -> tuple[list[Signal], list[float | None], list[float | None]]:
    bars = stock.bars
    if not bars:
        return [], [], []
    atr_values = indicators.atr(bars)
    ma_trailing = indicators.moving_average(
        bars, int(params["trailingMaWindow"]), "adjClose"
    )

    bar_dates = [str(bar["date"]) for bar in bars]
    lo = bisect.bisect_left(bar_dates, sample_start)
    hi = bisect.bisect_right(bar_dates, sample_end)
    if lo >= hi:
        return [], atr_values, ma_trailing

    closes = _to_array(bar["adjClose"] for bar in bars)
    raw_of_bar = [stock.raw[index] for index in stock.bar_raw_indices]

    # 共用不追高过滤：偏离参照均线不超过阈值
    mas_dev = indicators.moving_average(
        bars, int(params["deviationMaWindow"]), "adjClose"
    )
    ma_dev_arr = _to_array(mas_dev)
    with np.errstate(divide="ignore", invalid="ignore"):
        dev_pct = (closes - ma_dev_arr) / ma_dev_arr * 100.0
    dev_ok = (
        np.isfinite(ma_dev_arr)
        & (ma_dev_arr > 0)
        & np.isfinite(closes)
        & (dev_pct <= float(params["maxDeviationPct"]))
    )

    if template_id in (plan_templates.TREND_BREAKOUT, plan_templates.MA_PULLBACK):
        trend_window = int(params["trendMaWindow"])
        mas_trend = indicators.moving_average(bars, trend_window, "adjClose")
        slopes = indicators.ma_slope(
            bars,
            trend_window,
            int(params["maSlopeLookback"]),
            field="adjClose",
            flat_pct=float(params["maSlopeFlatPct"]),
        )
        ma_trend_arr = _to_array(mas_trend)
        slope_ok = np.array(
            [
                slope is not None and slope.direction != indicators.MA_SLOPE_DOWN
                for slope in slopes
            ],
            dtype=bool,
        )
        trend_ok = np.isfinite(ma_trend_arr) & (closes > ma_trend_arr) & slope_ok
    else:
        mas_trend = []
        ma_trend_arr = np.full(len(bars), np.nan)
        slopes = []
        trend_ok = np.ones(len(bars), dtype=bool)

    if template_id == plan_templates.TREND_BREAKOUT:
        window = int(params["breakoutWindow"])
        volume_window = int(params["volumeWindow"])
        min_ratio = float(params["minVolumeRatio"])
        prev_high = _rolling_prev_max(closes, window)
        volumes = np.array(
            [
                np.nan if _finite(bar.get("volume")) is None else float(_finite(bar.get("volume")))
                for bar in bars
            ],
            dtype=float,
        )
        avg_volume = (
            pd.Series(volumes).rolling(volume_window).mean().shift(1).to_numpy(dtype=float)
        )
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio = volumes / avg_volume
        mask = (
            trend_ok
            & dev_ok
            & np.isfinite(prev_high)
            & (closes > prev_high)
            & np.isfinite(ratio)
            & (ratio >= min_ratio - 1e-9)
        )
        mas_pull = []
        ma_pull_arr = np.full(len(bars), np.nan)
    elif template_id == plan_templates.MA_PULLBACK:
        window = int(params["pullbackMaWindow"])
        mas_pull = indicators.moving_average(bars, window, "adjClose")
        ma_pull_arr = _to_array(mas_pull)
        adj_high = _to_array(bar.get("adjHigh") for bar in bars)
        adj_low = _to_array(bar.get("adjLow") for bar in bars)
        touch_mask = (
            np.isfinite(ma_pull_arr)
            & np.isfinite(adj_high)
            & np.isfinite(adj_low)
            & (adj_low <= ma_pull_arr)
            & (ma_pull_arr <= adj_high)
        )
        mask = trend_ok & dev_ok & touch_mask
    else:  # OVERSOLD_REBOUND
        window = int(params["oversoldWindow"])
        threshold = float(params["oversoldThreshold"])
        prev_high = _rolling_prev_max(closes, window)
        with np.errstate(divide="ignore", invalid="ignore"):
            drop = (prev_high - closes) / prev_high * 100.0
        pct_chg = _to_array(row.get("pctChg") for row in raw_of_bar)
        raw_open = _to_array(row.get("open") for row in raw_of_bar)
        raw_close = _to_array(row.get("close") for row in raw_of_bar)
        mask = (
            dev_ok
            & np.isfinite(prev_high)
            & (prev_high > 0)
            & np.isfinite(closes)
            & (drop >= threshold - 1e-9)
            & (pct_chg > 0)
            & np.isfinite(raw_open)
            & np.isfinite(raw_close)
            & (raw_close > raw_open)
        )
        mas_pull = []
        ma_pull_arr = np.full(len(bars), np.nan)

    signals: list[Signal] = []
    for bar_index in np.flatnonzero(mask):
        index = int(bar_index)
        if index < lo or index >= hi:
            continue
        bar = bars[index]
        close = _finite(bar.get("adjClose"))
        if close is None:
            continue

        if template_id == plan_templates.TREND_BREAKOUT:
            breakout = signal_at(_KernelRule(window, "breakout"), bars, index)
            if (
                breakout is None
                or not breakout.satisfied
                or breakout.value is None
                or breakout.value <= 0
            ):
                continue
            volume_signal = signal_at(
                _KernelRule(volume_window, "volume_surge", min_ratio), bars, index
            )
            if volume_signal is None or not volume_signal.satisfied:
                continue
            initial_stop = float(breakout.value)
        elif template_id == plan_templates.MA_PULLBACK:
            if index < 1:
                continue
            previous = bars[index - 1]
            touch = touch_type(
                adj_open=_finite(bar.get("adjOpen")),
                adj_high=_finite(bar.get("adjHigh")),
                adj_low=_finite(bar.get("adjLow")),
                adj_close=close,
                ma=_finite(mas_pull[index]),
                prev_adj_close=_finite(previous.get("adjClose")),
                prev_ma=_finite(mas_pull[index - 1]),
            )
            if touch not in (TOUCH_CROSS_UP, TOUCH_DOWN):
                continue
            initial_stop = float(_finite(mas_pull[index]))
        else:
            oversold = signal_at(
                _KernelRule(window, "oversold", threshold), bars, index
            )
            if (
                oversold is None
                or not oversold.satisfied
                or oversold.value is None
            ):
                continue
            raw_bar = raw_of_bar[index]
            pct_chg = _finite(raw_bar.get("pctChg"))
            raw_open = _finite(raw_bar.get("open"))
            raw_close = _finite(raw_bar.get("close"))
            if pct_chg is None or pct_chg <= 0:
                continue
            if raw_open is None or raw_close is None or raw_close <= raw_open:
                continue
            atr_now = _finite(atr_values[index])
            if atr_now is None or atr_now <= 0:
                continue
            initial_stop = close - float(params["atrStopMult"]) * atr_now

        raw_bar = raw_of_bar[index]
        amount = _finite(raw_bar.get("amount"))
        signals.append(
            Signal(
                code=stock.code,
                template_id=template_id,
                signal_date=str(bar["date"]),
                signal_bar_idx=index,
                signal_raw_idx=stock.bar_raw_indices[index],
                initial_stop=initial_stop,
                amount=0.0 if amount is None else amount,
                signal_close=close,
            )
        )

    return signals, atr_values, ma_trailing


# --- 成交可行性 -------------------------------------------------------------


def _entry_execution(
    stock: StockSeries,
    signal: Signal,
    calendar: list[str],
    calendar_index: dict[str, int],
) -> tuple[str, int | None]:
    signal_cal = calendar_index.get(signal.signal_date)
    if signal_cal is None or signal_cal + 1 >= len(calendar):
        return "missing", None
    next_date = calendar[signal_cal + 1]
    raw_index = stock.raw_index_by_date.get(next_date)
    if raw_index is None:
        return "missing", None
    row = stock.raw[raw_index]
    if int(row.get("tradestatus", 1)) != 1:
        return "suspended", None
    if _limit_up_hit(stock.code, stock.raw, raw_index):
        return "limit_up", None
    adj_open = _finite(row.get("adjOpen"))
    if _finite(row.get("open")) is None or adj_open is None or adj_open <= 0:
        return "missing", None
    return "ok", raw_index


def _forward_outcome(
    stock: StockSeries,
    signal: Signal,
    entry_raw_index: int,
    horizon: int,
    calendar: list[str],
    calendar_index: dict[str, int],
    benchmark_series: dict[str, float],
) -> dict | None:
    """固定持有期 N 日：T+1 开盘入场，持有至第 N 个交易日收盘。

    窗口内任一交易日停牌、缺行或跨退市都不完整，返回 None（不补数、不前向填充）。
    """
    entry_date = stock.raw[entry_raw_index]["date"]
    entry_cal = calendar_index.get(entry_date)
    if entry_cal is None:
        return None
    last_cal = entry_cal + horizon - 1
    if last_cal >= len(calendar):
        return None

    rows: list[dict] = []
    last_date = ""
    for offset in range(horizon):
        day = calendar[entry_cal + offset]
        raw_index = stock.raw_index_by_date.get(day)
        if raw_index is None:
            return None
        row = stock.raw[raw_index]
        if int(row.get("tradestatus", 1)) != 1:
            return None
        rows.append(row)
        last_date = day
    entry_adj = _finite(stock.raw[entry_raw_index].get("adjOpen"))
    exit_adj = _finite(rows[-1].get("adjClose"))
    if entry_adj is None or entry_adj <= 0 or exit_adj is None or exit_adj <= 0:
        return None
    gross = exit_adj / entry_adj - 1.0

    mfe_values: list[float] = []
    mae_values: list[float] = []
    for row in rows:
        high = _finite(row.get("adjHigh"))
        low = _finite(row.get("adjLow"))
        if high is not None:
            mfe_values.append(high / entry_adj - 1.0)
        if low is not None:
            mae_values.append(low / entry_adj - 1.0)
    mfe = max(mfe_values) if mfe_values else None
    mae = min(mae_values) if mae_values else None

    bench_start = _finite(benchmark_series.get(signal.signal_date))
    bench_end = _finite(benchmark_series.get(last_date))
    bench_return = None
    excess = None
    if bench_start is not None and bench_end is not None and bench_start > 0:
        bench_return = bench_end / bench_start - 1.0
        excess = gross - bench_return
    return {
        "return": gross,
        "benchmarkReturn": bench_return,
        "excess": excess,
        "mfe": mfe,
        "mae": mae,
    }


def _exit_trigger(
    bars: list[dict],
    idx: int,
    entry_bar_idx: int,
    highest_close: float,
    initial_stop: float,
    target: float | None,
    params: dict,
    variant: str,
    atr_values: list[float | None],
    ma_trailing: list[float | None],
) -> list[str]:
    close = _finite(bars[idx].get("adjClose"))
    if close is None:
        return []
    reasons: list[str] = []
    if initial_stop is not None and close < initial_stop:
        reasons.append("initial_stop")
    if variant == plan_templates.TRAILING_MA_BREAK:
        ma_now = _finite(ma_trailing[idx]) if idx < len(ma_trailing) else None
        if ma_now is not None and close < ma_now:
            reasons.append("trailing_ma_break")
    elif variant == plan_templates.TRAILING_CHANDELIER:
        atr_now = _finite(atr_values[idx]) if idx < len(atr_values) else None
        if atr_now is not None:
            line = highest_close - float(params["chandelierAtrMult"]) * atr_now
            if close < line:
                reasons.append("trailing_chandelier")
    elif variant == plan_templates.TRAILING_DRAWDOWN:
        if highest_close > 0:
            drawdown = (highest_close - close) / highest_close * 100.0
            if drawdown >= float(params["trailingDrawdownPct"]):
                reasons.append("trailing_drawdown")
    held_days = idx - entry_bar_idx
    if (
        target is not None
        and held_days >= int(params["timeStopDays"])
        and highest_close < target
    ):
        reasons.append("time_stop")
    return reasons


def _simulate_rule_exit(
    stock: StockSeries,
    signal: Signal,
    entry_raw_index: int,
    params: dict,
    variant: str,
    atr_values: list[float | None],
    ma_trailing: list[float | None],
) -> tuple[str, RuleTrade | None]:
    raw = stock.raw
    entry_row = raw[entry_raw_index]
    entry_date = str(entry_row["date"])
    entry_bar_idx = stock.bar_index_by_date.get(entry_date)
    if entry_bar_idx is None:
        return "missing", None
    entry_ref = _finite(entry_row.get("adjOpen"))
    initial_stop = _finite(signal.initial_stop)
    if entry_ref is None or entry_ref <= 0 or initial_stop is None:
        return "missing", None
    risk = entry_ref - initial_stop
    if risk <= 0:
        return "invalid_risk", None
    target = entry_ref + risk

    bars = stock.bars
    highest_close = float("-inf")
    exit_bar_idx: int | None = None
    exit_reasons: list[str] = []
    for idx in range(entry_bar_idx, len(bars)):
        close = _finite(bars[idx].get("adjClose"))
        if close is None:
            continue
        highest_close = max(highest_close, close)
        triggered = _exit_trigger(
            bars,
            idx,
            entry_bar_idx,
            highest_close,
            initial_stop,
            target,
            params,
            variant,
            atr_values,
            ma_trailing,
        )
        if triggered:
            exit_bar_idx = idx
            exit_reasons = triggered
            break
    if exit_bar_idx is None:
        return "unclosed", None

    exit_signal_date = str(bars[exit_bar_idx]["date"])
    exit_signal_raw_idx = stock.bar_raw_indices[exit_bar_idx]
    exit_raw_idx = _find_sell_raw_index(stock.code, raw, exit_signal_raw_idx)
    if exit_raw_idx is None:
        return "unexecutable", None
    exit_date = str(raw[exit_raw_idx]["date"])
    exit_bar_idx_actual = stock.bar_index_by_date.get(exit_date)
    exit_ref = _finite(raw[exit_raw_idx].get("adjOpen"))
    if exit_bar_idx_actual is None or exit_ref is None or exit_ref <= 0:
        return "unexecutable", None

    mfe_value = float("-inf")
    mae_value = float("inf")
    for idx in range(entry_bar_idx, exit_bar_idx + 1):
        high = _finite(bars[idx].get("adjHigh"))
        low = _finite(bars[idx].get("adjLow"))
        if high is not None:
            mfe_value = max(mfe_value, high / entry_ref - 1.0)
        if low is not None:
            mae_value = min(mae_value, low / entry_ref - 1.0)

    trade = RuleTrade(
        code=signal.code,
        signal_date=signal.signal_date,
        entry_date=entry_date,
        entry_ref=entry_ref,
        initial_stop=initial_stop,
        risk=risk,
        exit_signal_date=exit_signal_date,
        exit_date=exit_date,
        exit_ref=exit_ref,
        holding_days=exit_raw_idx - entry_raw_index,
        mfe=None if mfe_value == float("-inf") else mfe_value,
        mae=None if mae_value == float("inf") else mae_value,
        reasons=tuple(exit_reasons),
        entry_bar_idx=entry_bar_idx,
        exit_bar_idx=exit_bar_idx_actual,
    )
    return "ok", trade


# --- 事件研究 ---------------------------------------------------------------


def _evaluate_template(
    stocks: dict[str, StockSeries],
    template_id: str,
    params: dict,
    sample_start: str,
    sample_end: str,
    calendar: list[str],
    calendar_index: dict[str, int],
    benchmark_series: dict[str, float],
) -> dict:
    signals: list[Signal] = []
    entries = 0
    abandoned = {"limitUp": 0, "suspended": 0, "missing": 0}
    invalid_risk = 0
    forward_outcomes: dict[int, list[dict]] = {h: [] for h in FORWARD_HORIZONS}
    trades_by_variant: dict[str, list[RuleTrade]] = {
        variant: [] for variant in plan_templates.TRAILING_TYPES
    }
    variant_status = {
        variant: {"unclosed": 0, "unexecutable": 0}
        for variant in plan_templates.TRAILING_TYPES
    }

    for code in sorted(stocks):
        stock = stocks[code]
        stock_signals, atr_values, ma_trailing = _detect_signals(
            stock, template_id, params, sample_start, sample_end
        )
        for signal in stock_signals:
            signals.append(signal)
            status, entry_raw_index = _entry_execution(
                stock, signal, calendar, calendar_index
            )
            if status != "ok" or entry_raw_index is None:
                key = {
                    "limit_up": "limitUp",
                    "suspended": "suspended",
                }.get(status, "missing")
                abandoned[key] += 1
                continue
            entries += 1

            for horizon in FORWARD_HORIZONS:
                outcome = _forward_outcome(
                    stock,
                    signal,
                    entry_raw_index,
                    horizon,
                    calendar,
                    calendar_index,
                    benchmark_series,
                )
                if outcome is not None:
                    forward_outcomes[horizon].append(outcome)

            entry_row = stock.raw[entry_raw_index]
            entry_ref = _finite(entry_row.get("adjOpen"))
            initial_stop = _finite(signal.initial_stop)
            if (
                entry_ref is None
                or entry_ref <= 0
                or initial_stop is None
                or entry_ref - initial_stop <= 0
            ):
                invalid_risk += 1
                continue

            for variant in plan_templates.TRAILING_TYPES:
                status_e, trade = _simulate_rule_exit(
                    stock,
                    signal,
                    entry_raw_index,
                    params,
                    variant,
                    atr_values,
                    ma_trailing,
                )
                if status_e == "ok" and trade is not None:
                    trades_by_variant[variant].append(trade)
                elif status_e in ("unclosed", "unexecutable"):
                    variant_status[variant][status_e] += 1

    return {
        "signals": signals,
        "signalCount": len(signals),
        "entries": entries,
        "abandoned": abandoned,
        "invalidRisk": invalid_risk,
        "forwardOutcomes": forward_outcomes,
        "tradesByVariant": trades_by_variant,
        "variantStatus": variant_status,
    }


def _summarize_forward(outcomes: list[dict]) -> dict:
    returns = [outcome["return"] for outcome in outcomes]
    count = len(returns)
    benchmarks = [
        outcome["benchmarkReturn"]
        for outcome in outcomes
        if outcome.get("benchmarkReturn") is not None
    ]
    excesses = [
        outcome["excess"] for outcome in outcomes if outcome.get("excess") is not None
    ]
    mfes = [outcome["mfe"] for outcome in outcomes if outcome.get("mfe") is not None]
    maes = [outcome["mae"] for outcome in outcomes if outcome.get("mae") is not None]
    return {
        "count": count,
        "mean": _mean(returns),
        "median": _median(returns),
        "winRate": _win_rate(returns),
        "p25": _percentile(returns, 25),
        "p75": _percentile(returns, 75),
        "benchmarkMean": _mean(benchmarks),
        "excessMean": _mean(excesses),
        "mfeMean": _mean(mfes),
        "maeMean": _mean(maes),
        "sampleLabel": classify_sample(count),
    }


def _net_return_and_r(trade: RuleTrade, slippage: float) -> tuple[float, float]:
    entry_cost = trade.entry_ref * (1.0 + slippage) * (1.0 + COMMISSION_RATE)
    exit_net = trade.exit_ref * (1.0 - slippage) * (1.0 - SELL_FEE_RATE)
    net_return = exit_net / entry_cost - 1.0
    r_multiple = (exit_net - entry_cost) / trade.risk
    return net_return, r_multiple


def _holding_distribution(trades: list[RuleTrade]) -> list[dict]:
    distribution: list[dict] = []
    for label, low, high in HOLDING_BUCKETS:
        if high is None:
            count = sum(1 for trade in trades if trade.holding_days >= low)
        else:
            count = sum(1 for trade in trades if low <= trade.holding_days <= high)
        distribution.append({"label": label, "count": count})
    return distribution


def _rule_trade_metrics(trades: list[RuleTrade], slippage: float) -> dict:
    valid = [trade for trade in trades if trade.risk > 0]
    count = len(valid)
    if count == 0:
        return {
            "count": 0,
            "meanReturn": None,
            "medianReturn": None,
            "winRate": None,
            "p25": None,
            "p75": None,
            "profitLossRatio": None,
            "expectancyR": None,
            "mfeMean": None,
            "maeMean": None,
            "meanHoldingDays": None,
            "holdingDaysDistribution": _holding_distribution([]),
            "sampleLabel": classify_sample(0),
        }
    returns: list[float] = []
    r_multiples: list[float] = []
    for trade in valid:
        net_return, r_multiple = _net_return_and_r(trade, slippage)
        returns.append(net_return)
        r_multiples.append(r_multiple)
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value < 0]
    profit_loss_ratio = None
    if wins and losses:
        average_win = sum(wins) / len(wins)
        average_loss = abs(sum(losses) / len(losses))
        if average_loss > 0:
            profit_loss_ratio = average_win / average_loss
    mfes = [trade.mfe for trade in valid if trade.mfe is not None]
    maes = [trade.mae for trade in valid if trade.mae is not None]
    holding_days = [trade.holding_days for trade in valid]
    return {
        "count": count,
        "meanReturn": _mean(returns),
        "medianReturn": _median(returns),
        "winRate": _win_rate(returns),
        "p25": _percentile(returns, 25),
        "p75": _percentile(returns, 75),
        "profitLossRatio": profit_loss_ratio,
        "expectancyR": _mean(r_multiples),
        "mfeMean": _mean(mfes),
        "maeMean": _mean(maes),
        "meanHoldingDays": _mean(holding_days),
        "holdingDaysDistribution": _holding_distribution(valid),
        "sampleLabel": classify_sample(count),
    }


def _rule_exit_stats(
    trades: list[RuleTrade],
    slippage: float,
    in_sample_end: str | None,
    status: dict,
) -> dict:
    in_sample = (
        [trade for trade in trades if in_sample_end is None or trade.signal_date <= in_sample_end]
    )
    out_of_sample = (
        [trade for trade in trades if in_sample_end is not None and trade.signal_date > in_sample_end]
    )
    stats = _rule_trade_metrics(trades, slippage)
    stats["inSample"] = _rule_trade_metrics(in_sample, slippage)
    stats["outOfSample"] = _rule_trade_metrics(out_of_sample, slippage)
    sensitivity = []
    for slip in SLIPPAGE_SENSITIVITY:
        slip_metrics = _rule_trade_metrics(trades, slip)
        sensitivity.append(
            {
                "slippage": slip,
                "expectancyR": slip_metrics["expectancyR"],
                "winRate": slip_metrics["winRate"],
                "meanReturn": slip_metrics["meanReturn"],
            }
        )
    stats["slippageSensitivity"] = sensitivity
    stats["unclosed"] = status.get("unclosed", 0)
    stats["unexecutable"] = status.get("unexecutable", 0)
    return stats


def _trade_to_dict(trade: RuleTrade, slippage: float) -> dict:
    net_return, r_multiple = _net_return_and_r(trade, slippage)
    return {
        "code": trade.code,
        "signalDate": trade.signal_date,
        "entryDate": trade.entry_date,
        "entryRef": trade.entry_ref,
        "initialStop": trade.initial_stop,
        "risk": trade.risk,
        "exitSignalDate": trade.exit_signal_date,
        "exitDate": trade.exit_date,
        "exitRef": trade.exit_ref,
        "holdingDays": trade.holding_days,
        "mfe": trade.mfe,
        "mae": trade.mae,
        "reasons": list(trade.reasons),
        "netReturn": net_return,
        "rMultiple": r_multiple,
    }


# --- 等权全市场基准 ---------------------------------------------------------


def _build_benchmark(
    stocks: dict[str, StockSeries], calendar: list[str]
) -> dict[str, float]:
    """同一 Parquet 硬过滤股票池等权、按日后复权收益链式累乘。

    硬过滤沿用筛选方案口径：非 ST、当日交易、库内 ≥60 根 K 线、成交额 ≥5000 万、
    收盘 ≥2 元。停牌行不进窗口；当日无样本时收益记 0。
    """
    from app.services import screening  # 复用同一份硬过滤常量

    daily_returns: dict[str, list[float]] = defaultdict(list)
    for code in sorted(stocks):
        stock = stocks[code]
        bars_count = 0
        previous_adj_close: float | None = None
        for row in stock.raw:
            tradable = int(row.get("tradestatus", 1)) == 1
            if tradable:
                bars_count += 1
            adj_close = _finite(row.get("adjClose"))
            daily_return = None
            if (
                tradable
                and adj_close is not None
                and adj_close > 0
                and previous_adj_close is not None
                and previous_adj_close > 0
            ):
                daily_return = adj_close / previous_adj_close - 1.0
            if tradable and adj_close is not None and adj_close > 0:
                previous_adj_close = adj_close
            if not tradable or daily_return is None:
                continue
            if int(row.get("isST") or 0) != 0:
                continue
            if bars_count < screening.MIN_BARS:
                continue
            amount = _finite(row.get("amount"))
            close = _finite(row.get("close"))
            if amount is None or amount < screening.MIN_AMOUNT:
                continue
            if close is None or close < screening.MIN_CLOSE:
                continue
            daily_returns[str(row["date"])].append(daily_return)

    series: dict[str, float] = {}
    level = 1.0
    for day in calendar:
        returns = daily_returns.get(day) or []
        if returns:
            level *= 1.0 + sum(returns) / len(returns)
        series[day] = level
    return series


def _benchmark_summary(
    benchmark_series: dict[str, float], sample_dates: list[str]
) -> dict:
    if not sample_dates:
        return {
            "sampleReturn": None,
            "annualized": None,
            "maxDrawdown": None,
            "hasDrawdown": False,
            "threshold": BENCHMARK_DRAWDOWN_THRESHOLD,
            "days": 0,
        }
    start_value = _finite(benchmark_series.get(sample_dates[0])) or 1.0
    end_value = _finite(benchmark_series.get(sample_dates[-1])) or start_value
    sample_return = end_value / start_value - 1.0 if start_value > 0 else None
    days = len(sample_dates)
    annualized = None
    if sample_return is not None and start_value > 0 and end_value > 0 and days > 0:
        annualized = (end_value / start_value) ** (TRADING_DAYS_PER_YEAR / days) - 1.0
    values = [benchmark_series.get(day, start_value) for day in sample_dates]
    peak = values[0]
    max_drawdown = 0.0
    for value in values:
        peak = max(peak, value)
        if peak > 0:
            max_drawdown = min(max_drawdown, value / peak - 1.0)
    return {
        "sampleReturn": sample_return,
        "annualized": annualized,
        "maxDrawdown": max_drawdown,
        "hasDrawdown": max_drawdown <= -BENCHMARK_DRAWDOWN_THRESHOLD,
        "threshold": BENCHMARK_DRAWDOWN_THRESHOLD,
        "days": days,
    }


# --- 组合级回测 -------------------------------------------------------------


def _portfolio_metrics(
    daily: list[dict],
    trades: list[dict],
    total_buy_notional: float,
    total_sell_notional: float,
    initial_capital: float,
    max_positions: int,
) -> dict:
    days = len(daily)
    if days == 0:
        return {
            "days": 0,
            "initialCapital": initial_capital,
            "finalEquity": initial_capital,
            "totalReturn": None,
            "annualizedReturn": None,
            "maxDrawdown": None,
            "maxDrawdownDays": None,
            "maxDrawdownRecovered": None,
            "calmar": None,
            "monthlyWinRate": None,
            "turnover": None,
            "turnoverTotal": None,
            "cashRatio": None,
            "averageHoldings": None,
            "holdingsDistribution": [],
            "tradeCount": len(trades),
        }
    equities = [row["equity"] for row in daily]
    final_equity = equities[-1]
    total_return = (
        final_equity / initial_capital - 1.0 if initial_capital > 0 else None
    )
    annualized = None
    if total_return is not None:
        if final_equity <= 0:
            annualized = -1.0
        else:
            annualized = (
                (final_equity / initial_capital) ** (TRADING_DAYS_PER_YEAR / days) - 1.0
            )

    peak = equities[0]
    peak_idx = 0
    max_drawdown = 0.0
    max_peak_idx = 0
    max_trough_idx = 0
    for index, equity in enumerate(equities):
        if equity > peak:
            peak = equity
            peak_idx = index
        drawdown = equity / peak - 1.0 if peak > 0 else 0.0
        if drawdown < max_drawdown:
            max_drawdown = drawdown
            max_peak_idx = peak_idx
            max_trough_idx = index
    recovered = True
    max_drawdown_days = 0
    if max_drawdown < 0:
        peak_value = equities[max_peak_idx]
        recovery_idx = None
        for index in range(max_trough_idx + 1, days):
            if equities[index] >= peak_value:
                recovery_idx = index
                break
        if recovery_idx is None:
            recovered = False
            recovery_idx = days - 1
        max_drawdown_days = recovery_idx - max_peak_idx
    calmar = (
        annualized / abs(max_drawdown)
        if annualized is not None and max_drawdown < 0
        else None
    )

    monthly_last: dict[str, float] = {}
    for row in daily:
        monthly_last[str(row["date"])[:7]] = row["equity"]
    monthly_returns: list[float] = []
    previous = initial_capital
    for _month, equity in sorted(monthly_last.items()):
        if previous > 0:
            monthly_returns.append(equity / previous - 1.0)
        previous = equity
    monthly_win_rate = (
        sum(1 for value in monthly_returns if value > 0) / len(monthly_returns)
        if monthly_returns
        else None
    )

    average_equity = _mean(equities) or 0.0
    total_gross = total_buy_notional + total_sell_notional
    turnover_total = total_gross / average_equity if average_equity > 0 else None
    turnover = (
        turnover_total * (TRADING_DAYS_PER_YEAR / days)
        if turnover_total is not None and days > 0
        else None
    )

    holdings = [int(row["holdings"]) for row in daily]
    empty_days = sum(1 for count in holdings if count == 0)
    counts = Counter(holdings)
    upper = max(max_positions, max(counts) if counts else 0)
    distribution = [
        {
            "positions": position,
            "days": counts.get(position, 0),
            "ratio": counts.get(position, 0) / days,
        }
        for position in range(0, upper + 1)
    ]
    return {
        "days": days,
        "initialCapital": initial_capital,
        "finalEquity": final_equity,
        "totalReturn": total_return,
        "annualizedReturn": annualized,
        "maxDrawdown": max_drawdown,
        "maxDrawdownDays": max_drawdown_days,
        "maxDrawdownRecovered": recovered,
        "calmar": calmar,
        "monthlyWinRate": monthly_win_rate,
        "turnover": turnover,
        "turnoverTotal": turnover_total,
        "cashRatio": empty_days / days if days else None,
        "averageHoldings": _mean(holdings),
        "holdingsDistribution": distribution,
        "tradeCount": len(trades),
    }


def _simulate_portfolio(
    stock_map: dict[str, StockSeries],
    params: dict,
    signals: list[Signal],
    calendar: list[str],
    calendar_index: dict[str, int],
    sample_start: str,
    sample_end: str,
    slippage: float,
    max_positions: int,
    initial_capital: float,
) -> dict:
    variant = str(params.get("trailingType") or plan_templates.TRAILING_MA_BREAK)
    sample_dates = [day for day in calendar if sample_start <= day <= sample_end]
    signals_by_date: dict[str, list[Signal]] = defaultdict(list)
    for signal in signals:
        signals_by_date[signal.signal_date].append(signal)
    for bucket in signals_by_date.values():
        bucket.sort(key=lambda item: (-item.amount, item.code))

    context_cache: dict[str, dict] = {}

    def context_for(code: str) -> dict:
        if code not in context_cache:
            stock = stock_map[code]
            context_cache[code] = {
                "atr": indicators.atr(stock.bars),
                "ma_trailing": indicators.moving_average(
                    stock.bars, int(params["trailingMaWindow"]), "adjClose"
                ),
            }
        return context_cache[code]

    positions: dict[str, _PortfolioPosition] = {}
    cash = initial_capital
    trades: list[dict] = []
    daily: list[dict] = []
    discarded = {"full": 0, "alreadyHeld": 0, "noCash": 0}
    abandoned = {"limitUp": 0, "suspended": 0, "missing": 0}
    invalid_risk = 0
    total_buy_notional = 0.0
    total_sell_notional = 0.0

    for day in sample_dates:
        cal_idx = calendar_index[day]
        previous_day = calendar[cal_idx - 1] if cal_idx > 0 else None

        # 1) 开盘卖出：前一交易日收盘触发离场、且今日可成交（停牌/跌停顺延）
        for code in list(positions.keys()):
            position = positions[code]
            if not position.exit_pending:
                continue
            stock = stock_map[code]
            raw_index = stock.raw_index_by_date.get(day)
            if raw_index is None:
                continue
            row = stock.raw[raw_index]
            if int(row.get("tradestatus", 1)) != 1:
                continue
            if _limit_down_hit(code, stock.raw, raw_index):
                continue
            adj_open = _finite(row.get("adjOpen"))
            if adj_open is None or adj_open <= 0:
                continue
            exit_fill = adj_open * (1.0 - slippage)
            gross = position.shares * exit_fill
            sell_fee = gross * SELL_FEE_RATE
            net_proceeds = gross - sell_fee
            cash += net_proceeds
            total_sell_notional += gross
            holding_days = raw_index - position.entry_raw_idx
            trades.append(
                {
                    "code": code,
                    "signalDate": position.signal_date,
                    "entryDate": position.entry_date,
                    "exitDate": day,
                    "entryRef": position.entry_ref,
                    "exitRef": adj_open,
                    "initialStop": position.initial_stop,
                    "risk": position.risk,
                    "holdingDays": holding_days,
                    "spend": position.spend,
                    "proceeds": net_proceeds,
                    "pnl": net_proceeds - position.spend,
                    "return": net_proceeds / position.spend - 1.0
                    if position.spend > 0
                    else None,
                    "exitReasons": list(position.exit_reasons),
                }
            )
            del positions[code]

        # 2) 开盘买入：前一交易日信号，等权仓位，满仓后丢弃（排序固定）
        candidates = signals_by_date.get(previous_day, []) if previous_day else []
        equity_at_open = cash + sum(
            position.shares * position.last_close for position in positions.values()
        )
        target_alloc = equity_at_open / max_positions if max_positions > 0 else 0.0
        for signal in candidates:
            code = signal.code
            if code in positions:
                discarded["alreadyHeld"] += 1
                continue
            if len(positions) >= max_positions:
                discarded["full"] += 1
                continue
            stock = stock_map.get(code)
            if stock is None:
                abandoned["missing"] += 1
                continue
            raw_index = stock.raw_index_by_date.get(day)
            if raw_index is None:
                abandoned["missing"] += 1
                continue
            row = stock.raw[raw_index]
            if int(row.get("tradestatus", 1)) != 1:
                abandoned["suspended"] += 1
                continue
            if _limit_up_hit(code, stock.raw, raw_index):
                abandoned["limitUp"] += 1
                continue
            adj_open = _finite(row.get("adjOpen"))
            if adj_open is None or adj_open <= 0:
                abandoned["missing"] += 1
                continue
            initial_stop = _finite(signal.initial_stop)
            if initial_stop is None or adj_open - initial_stop <= 0:
                invalid_risk += 1
                continue
            entry_bar_idx = stock.bar_index_by_date.get(day)
            if entry_bar_idx is None:
                abandoned["missing"] += 1
                continue
            spend = min(target_alloc, cash)
            if spend <= 0:
                discarded["noCash"] += 1
                continue
            entry_fill = adj_open * (1.0 + slippage)
            notional = spend / (1.0 + COMMISSION_RATE)
            buy_fee = notional * COMMISSION_RATE
            shares = notional / entry_fill
            cash -= spend
            total_buy_notional += notional
            risk = adj_open - initial_stop
            positions[code] = _PortfolioPosition(
                code=code,
                shares=shares,
                entry_date=day,
                signal_date=signal.signal_date,
                entry_bar_idx=entry_bar_idx,
                entry_raw_idx=raw_index,
                entry_ref=adj_open,
                initial_stop=initial_stop,
                risk=risk,
                target=adj_open + risk,
                spend=spend,
                buy_fee=buy_fee,
                highest_close=float("-inf"),
                last_close=adj_open,
            )

        # 3) 收盘求值：更新持仓估值与离场边沿
        for code, position in positions.items():
            stock = stock_map[code]
            raw_index = stock.raw_index_by_date.get(day)
            if raw_index is None:
                continue
            row = stock.raw[raw_index]
            if int(row.get("tradestatus", 1)) != 1:
                continue
            bar_index = stock.bar_index_by_date.get(day)
            if bar_index is None:
                continue
            close = _finite(stock.bars[bar_index].get("adjClose"))
            if close is None:
                continue
            position.last_close = close
            position.highest_close = max(position.highest_close, close)
            if not position.exit_pending:
                context = context_for(code)
                triggered = _exit_trigger(
                    stock.bars,
                    bar_index,
                    position.entry_bar_idx,
                    position.highest_close,
                    position.initial_stop,
                    position.target,
                    params,
                    variant,
                    context["atr"],
                    context["ma_trailing"],
                )
                if triggered:
                    position.exit_pending = True
                    position.exit_signal_date = day
                    position.exit_reasons = tuple(triggered)

        # 4) 日终权益与持仓统计
        equity = cash + sum(
            position.shares * position.last_close for position in positions.values()
        )
        daily.append(
            {
                "date": day,
                "equity": equity,
                "holdings": len(positions),
                "cash": cash,
            }
        )

    metrics = _portfolio_metrics(
        daily,
        trades,
        total_buy_notional,
        total_sell_notional,
        initial_capital,
        max_positions,
    )
    metrics["openPositionsEnd"] = len(positions)
    return {
        "metrics": metrics,
        "trades": trades,
        "discarded": discarded,
        "abandoned": abandoned,
        "invalidRisk": invalid_risk,
        "daily": daily,
    }


# --- 总入口 -----------------------------------------------------------------


def _resolve_template_ids(templates: Sequence[str] | None) -> list[str]:
    swing_ids = [
        template_id
        for template_id, spec in plan_templates.TEMPLATES.items()
        if spec["type"] == plan_templates.TEMPLATE_TYPE_SWING
    ]
    if templates is None:
        return swing_ids
    resolved: list[str] = []
    for template_id in templates:
        spec = plan_templates.get_template(template_id)
        if spec is None or spec["type"] != plan_templates.TEMPLATE_TYPE_SWING:
            raise BacktestConfigError(f"回测仅支持波段模板，未知模板：{template_id}")
        if template_id not in resolved:
            resolved.append(template_id)
    if not resolved:
        raise BacktestConfigError("至少需要选择一个波段模板")
    return resolved


def _resolve_scan(
    scan: dict[str, dict[str, Sequence]] | None,
    template_ids: list[str],
) -> dict[str, dict[str, list[Any]]]:
    if scan is None:
        return {
            template_id: {
                param: list(values)
                for param, values in DEFAULT_SCAN.get(template_id, {}).items()
            }
            for template_id in template_ids
            if DEFAULT_SCAN.get(template_id)
        }
    if not isinstance(scan, dict):
        raise BacktestConfigError("参数扫描配置必须是对象")
    resolved: dict[str, dict[str, list[Any]]] = {}
    for template_id, params in scan.items():
        if template_id not in template_ids:
            continue
        if not isinstance(params, dict):
            raise BacktestConfigError(f"模板 {template_id} 的参数扫描配置必须是对象")
        resolved[template_id] = {}
        for param, values in params.items():
            if not isinstance(values, (list, tuple)) or not values:
                raise BacktestConfigError(
                    f"参数扫描 {template_id}.{param} 的取值必须是非空列表"
                )
            resolved[template_id][param] = list(values)
    return resolved


def _run_scan(
    stocks: dict[str, StockSeries],
    template_id: str,
    template: dict,
    base_params: dict,
    scan_config: dict[str, list[Any]],
    sample_start: str,
    sample_end: str,
    calendar: list[str],
    calendar_index: dict[str, int],
    benchmark_series: dict[str, float],
    slippage: float,
) -> list[dict]:
    rows: list[dict] = []
    default_variant = str(base_params["trailingType"])
    for parameter, values in scan_config.items():
        for value in values:
            candidate = dict(base_params)
            candidate[parameter] = value
            try:
                resolved = plan_templates.resolve_params(template, candidate)
            except ValueError as exc:
                raise BacktestConfigError(str(exc)) from exc
            evaluation = _evaluate_template(
                stocks,
                template_id,
                resolved,
                sample_start,
                sample_end,
                calendar,
                calendar_index,
                benchmark_series,
            )
            scan_variant = str(resolved.get("trailingType") or default_variant)
            trades = evaluation["tradesByVariant"].get(scan_variant, [])
            stats = _rule_trade_metrics(trades, slippage)
            forward_five = _summarize_forward(evaluation["forwardOutcomes"][5])
            rows.append(
                {
                    "template": template_id,
                    "parameter": parameter,
                    "value": resolved[parameter],
                    "trailingType": scan_variant,
                    "signalCount": evaluation["signalCount"],
                    "entries": evaluation["entries"],
                    "validTrades": stats["count"],
                    "winRate": stats["winRate"],
                    "expectancyR": stats["expectancyR"],
                    "meanReturn": stats["meanReturn"],
                    "forward5Mean": forward_five["mean"],
                    "sampleLabel": stats["sampleLabel"],
                }
            )
    return rows


def _build_verdict(
    valid_trades: int,
    trade_years: int,
    out_of_sample_expectancy_r: float | None,
    portfolio_annualized: float | None,
    benchmark_annualized: float | None,
) -> dict:
    checks = {
        "sample": {
            "passed": valid_trades >= MIN_VALID_TRADES and trade_years >= MIN_YEARS,
            "validTrades": valid_trades,
            "years": trade_years,
        },
        "expectancy": {
            "passed": out_of_sample_expectancy_r is not None
            and out_of_sample_expectancy_r > 0,
            "outOfSampleExpectancyR": out_of_sample_expectancy_r,
        },
        "benchmark": {
            "passed": portfolio_annualized is not None
            and benchmark_annualized is not None
            and portfolio_annualized > benchmark_annualized,
            "portfolioAnnualized": portfolio_annualized,
            "benchmarkAnnualized": benchmark_annualized,
        },
    }
    reasons: list[str] = []
    if not checks["sample"]["passed"]:
        reasons.append("sample")
    if not checks["expectancy"]["passed"]:
        reasons.append("expectancy")
    if not checks["benchmark"]["passed"]:
        reasons.append("benchmark")
    reason_labels = {
        "sample": "样本不足",
        "expectancy": "样本外无正期望",
        "benchmark": "跑输基准",
    }
    return {
        "passed": not reasons,
        "checks": checks,
        "reasons": reasons,
        "reasonLabels": [reason_labels[reason] for reason in reasons],
        "label": "通过验证" if not reasons else "未通过：" + "、".join(
            reason_labels[reason] for reason in reasons
        ),
    }


def run_swing_backtest(
    settings: Settings,
    *,
    templates: Sequence[str] | None = None,
    start_date: str = MAIN_START_DATE,
    end_date: str | None = None,
    params: dict[str, dict] | None = None,
    scan: dict[str, dict[str, Sequence]] | None = None,
    slippage: float = DEFAULT_SLIPPAGE,
    max_positions: int = DEFAULT_MAX_POSITIONS,
    initial_capital: float = DEFAULT_INITIAL_CAPITAL,
    report_dir: str | Path | None = None,
    report_date: str | None = None,
    topic: str = DEFAULT_TOPIC,
) -> dict:
    """离线波段回测的唯一最高层服务入口；CLI 与测试都调它。

    不读写业务 HTTP 服务、不落数据库表、不访问网络；每次运行写出一份新的带日期
    Markdown 报告，不覆盖旧报告。
    """
    from app.services.backtest_report import render_report, write_report

    start = _validate_iso_date(start_date, "样本开始日")
    end = _validate_iso_date(end_date, "样本结束日") if end_date else None
    if end is not None and end < start:
        raise BacktestConfigError("样本结束日不得早于开始日")
    if slippage < 0:
        raise BacktestConfigError("滑点不得为负")
    if max_positions < 1:
        raise BacktestConfigError("同时持仓上限必须 ≥ 1")
    if initial_capital <= 0:
        raise BacktestConfigError("初始资金必须 > 0")

    effective_start = max(start, date.fromisoformat(MAIN_START_DATE))
    reference_excluded = start < date.fromisoformat(MAIN_START_DATE)

    store = ParquetStore(settings.parquet_dir)
    try:
        latest = store.latest_date()
    except MarketDataError as exc:
        raise BacktestDataError("行情数据读取失败") from exc
    if latest is None:
        raise BacktestDataError("行情数据为空，无法回测")
    latest_date = date.fromisoformat(latest)
    requested_end = end or latest_date
    sample_end_date = min(requested_end, latest_date)
    if sample_end_date < effective_start:
        raise BacktestConfigError("样本区间内没有行情数据")
    load_start = effective_start - timedelta(days=LOAD_WARMUP_DAYS)

    try:
        frame = store.range_frame(load_start.isoformat(), sample_end_date.isoformat())
    except MarketDataError as exc:
        raise BacktestDataError("行情数据读取失败") from exc
    if frame.empty:
        raise BacktestDataError("样本区间内没有行情数据")

    calendar = sorted({str(day) for day in frame["date"].tolist()})
    calendar_index = {day: index for index, day in enumerate(calendar)}
    sample_start = effective_start.isoformat()
    data_as_of = str(frame["date"].max())
    sample_end = data_as_of
    sample_dates = [day for day in calendar if sample_start <= day <= sample_end]
    if not sample_dates:
        raise BacktestDataError("样本区间内没有行情数据")
    if len(sample_dates) <= 1:
        split_idx = len(sample_dates)
    else:
        split_idx = int(len(sample_dates) * 0.8)
        if split_idx < 1:
            split_idx = 1
    in_sample_end = sample_dates[split_idx - 1] if split_idx > 0 else None
    out_of_sample_start = sample_dates[split_idx] if split_idx < len(sample_dates) else None

    stocks = _build_stocks(frame)
    benchmark_series = _build_benchmark(stocks, calendar)
    benchmark_total = _benchmark_summary(benchmark_series, sample_dates)

    template_ids = _resolve_template_ids(templates)
    scan_config = _resolve_scan(scan, template_ids)
    param_overrides = params or {}
    if not isinstance(param_overrides, dict):
        raise BacktestConfigError("params 必须是按模板分组的对象")

    results_by_template: dict[str, dict] = {}
    for template_id in template_ids:
        template = plan_templates.get_template(template_id)
        assert template is not None
        try:
            resolved_params = plan_templates.resolve_params(
                template, param_overrides.get(template_id) or {}
            )
        except ValueError as exc:
            raise BacktestConfigError(str(exc)) from exc
        default_variant = str(resolved_params["trailingType"])

        evaluation = _evaluate_template(
            stocks,
            template_id,
            resolved_params,
            sample_start,
            sample_end,
            calendar,
            calendar_index,
            benchmark_series,
        )
        forward = {
            str(horizon): _summarize_forward(evaluation["forwardOutcomes"][horizon])
            for horizon in FORWARD_HORIZONS
        }
        rule_exits = {
            variant: _rule_exit_stats(
                evaluation["tradesByVariant"][variant],
                slippage,
                in_sample_end,
                evaluation["variantStatus"][variant],
            )
            for variant in plan_templates.TRAILING_TYPES
        }
        default_trades = evaluation["tradesByVariant"][default_variant]
        default_stats = rule_exits[default_variant]
        threshold = {
            "validTrades": default_stats["count"],
            "label": classify_sample(default_stats["count"]),
            "yearCount": len(
                {trade.signal_date[:4] for trade in default_trades}
            ),
            "years": sorted({trade.signal_date[:4] for trade in default_trades}),
        }

        portfolio = _simulate_portfolio(
            stocks,
            resolved_params,
            evaluation["signals"],
            calendar,
            calendar_index,
            sample_start,
            sample_end,
            slippage,
            max_positions,
            initial_capital,
        )
        portfolio_sensitivity = []
        for slip in SLIPPAGE_SENSITIVITY:
            sensitivity_run = _simulate_portfolio(
                stocks,
                resolved_params,
                evaluation["signals"],
                calendar,
                calendar_index,
                sample_start,
                sample_end,
                slip,
                max_positions,
                initial_capital,
            )
            metrics = sensitivity_run["metrics"]
            portfolio_sensitivity.append(
                {
                    "slippage": slip,
                    "annualizedReturn": metrics["annualizedReturn"],
                    "maxDrawdown": metrics["maxDrawdown"],
                    "calmar": metrics["calmar"],
                    "totalReturn": metrics["totalReturn"],
                    "tradeCount": metrics["tradeCount"],
                }
            )

        scan_rows = _run_scan(
            stocks,
            template_id,
            template,
            resolved_params,
            scan_config.get(template_id, {}),
            sample_start,
            sample_end,
            calendar,
            calendar_index,
            benchmark_series,
            slippage,
        )

        oos_expectancy = rule_exits[default_variant]["outOfSample"]["expectancyR"]
        verdict = _build_verdict(
            default_stats["count"],
            threshold["yearCount"],
            oos_expectancy,
            portfolio["metrics"]["annualizedReturn"],
            benchmark_total["annualized"],
        )

        results_by_template[template_id] = {
            "id": template_id,
            "label": template["label"],
            "params": resolved_params,
            "defaultVariant": default_variant,
            "eventStudy": {
                "signalCount": evaluation["signalCount"],
                "entries": evaluation["entries"],
                "abandoned": evaluation["abandoned"],
                "invalidRisk": evaluation["invalidRisk"],
                "forward": forward,
                "ruleExits": rule_exits,
                "trades": [
                    _trade_to_dict(trade, slippage) for trade in default_trades
                ],
            },
            "portfolio": {
                "metrics": portfolio["metrics"],
                "trades": portfolio["trades"],
                "discarded": portfolio["discarded"],
                "abandoned": portfolio["abandoned"],
                "invalidRisk": portfolio["invalidRisk"],
                "slippageSensitivity": portfolio_sensitivity,
            },
            "scan": scan_rows,
            "threshold": threshold,
            "verdict": verdict,
        }

    today = date.today().isoformat()
    result = {
        "generatedOn": report_date or today,
        "topic": topic,
        "dataAsOf": data_as_of,
        "sample": {
            "requestedStart": sample_start,
            "start": sample_dates[0],
            "end": sample_end,
            "tradingDays": len(sample_dates),
            "inSampleEnd": in_sample_end,
            "outOfSampleStart": out_of_sample_start,
            "referenceExcluded": reference_excluded,
            "mainStart": MAIN_START_DATE,
        },
        "benchmark": {
            **benchmark_total,
            "hardFilters": {
                "minBars": 60,
                "minAmount": 50_000_000.0,
                "minClose": 2.0,
                "excludeST": True,
                "excludeSuspended": True,
            },
        },
        "assumptions": {
            "commissionRate": COMMISSION_RATE,
            "stampDutyRate": STAMP_DUTY_RATE,
            "sellFeeRate": SELL_FEE_RATE,
            "defaultSlippage": slippage,
            "slippageSensitivity": list(SLIPPAGE_SENSITIVITY),
            "maxPositions": max_positions,
            "initialCapital": initial_capital,
            "signalTiming": "T 日收盘信号，T+1 开盘成交",
            "limitTolerance": plan_eval_service.LIMIT_TOLERANCE,
            "forwardHorizons": list(FORWARD_HORIZONS),
        },
        "templates": results_by_template,
    }

    target_dir = Path(report_dir) if report_dir is not None else None
    if target_dir is None:
        from app.config import PROJECT_ROOT

        target_dir = PROJECT_ROOT / "docs" / "backtest"
    content = render_report(result)
    report_path = write_report(target_dir, result["generatedOn"], topic, content)
    result["reportPath"] = str(report_path)
    return result
