# -*- coding: utf-8 -*-
"""股票筛选：方案定义、横截面条件编排、排序与结果组装。

边界（ADR 0013）：
- 只读行情，不写 alert_rule / rule_state_event，不产生预警或推送；
- 条件判定复用 `signals.signal_at`，与规则求值保持同一套窗口/复权/停牌口径；
- 全市场读取走 storage 的 `window_frame`，本模块不拼 SQL。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import numpy as np
import pandas as pd

from app.config import Settings
from app.services.signals import signal_at, trading_bars
from app.storage.parquet_store import MarketDataError, ParquetStore

TREND = "trend"
OVERSOLD = "oversold"
PRESETS: dict[str, dict] = {
    TREND: {
        "id": TREND,
        "label": "趋势突破",
        "description": "收盘创 N 日新高，仍有资金承接",
        "defaults": {"n": 60},
        "params": [
            {
                "name": "n",
                "label": "时间窗",
                "type": "enum",
                "options": [20, 60],
                "default": 60,
            }
        ],
    },
    OVERSOLD: {
        "id": OVERSOLD,
        "label": "超跌反弹",
        "description": "跌得深，且今天出现止跌",
        "defaults": {"n": 20, "threshold": 15},
        "params": [
            {
                "name": "n",
                "label": "时间窗",
                "type": "enum",
                "options": [20, 60],
                "default": 20,
            },
            {
                "name": "threshold",
                "label": "回撤阈值",
                "type": "number",
                "min": 10,
                "max": 30,
                "step": 5,
                "default": 15,
            },
        ],
    },
}

MIN_BARS = 60
MIN_AMOUNT = 50_000_000.0
MIN_CLOSE = 2.0
MAX_ITEMS = 100


class ScreeningError(Exception):
    """筛选业务异常基类。"""


class UnknownPreset(ScreeningError):
    pass


class InvalidScreenParam(ScreeningError):
    pass


class NoMarketData(ScreeningError):
    pass


class MarketDataUnavailable(ScreeningError):
    pass


@dataclass(frozen=True)
class _TrendRule:
    """给共享内核的最小规则形状：趋势突破只用到 window。"""

    window: int
    type: str = "breakout"
    threshold: float | None = None


@dataclass(frozen=True)
class _OversoldRule:
    """超跌反弹复用共享内核的 oversold 分支。"""

    window: int
    threshold: float
    type: str = "oversold"


@dataclass(frozen=True)
class _VolumeRule:
    """量比复用共享内核的 volume_surge 分支，避免选股另写一套均量逻辑。"""

    type: str = "volume_surge"
    window: int = 5
    threshold: float = 1.0


@dataclass(frozen=True)
class _Window:
    """一段已完成停牌/复权清洗、按 code/date 排序的横截面窗口。"""

    frame: pd.DataFrame
    codes: np.ndarray
    starts: np.ndarray
    ends: np.ndarray
    adj: np.ndarray
    volume: np.ndarray
    amount: np.ndarray
    close: np.ndarray
    open: np.ndarray
    pct_chg: np.ndarray
    is_st: np.ndarray
    dates: np.ndarray


def list_presets() -> dict:
    """返回已注册方案的元数据；后续预设按同一形状追加。"""
    return {"items": [copy.deepcopy(meta) for meta in PRESETS.values()]}


def clear_cache() -> None:
    """测试与运维用的缓存清理入口。"""
    _cached_run.cache_clear()


def run_preset(
    settings: Settings,
    preset_id: str,
    params: dict[str, Any] | None = None,
    *,
    names: dict[str, str] | None = None,
) -> dict:
    """跑一套方案，返回 API 响应里的 `data`。"""
    if preset_id not in PRESETS:
        raise UnknownPreset(f"未知筛选方案：{preset_id}")

    params_tuple = _normalize_params(preset_id, params)
    store = ParquetStore(settings.parquet_dir)
    try:
        trade_date = store.latest_date()
    except MarketDataError as exc:
        raise MarketDataUnavailable("行情数据暂不可读，请稍后重试") from exc
    if trade_date is None:
        raise NoMarketData("该交易日没有行情数据")

    try:
        data = copy.deepcopy(
            _cached_run(str(settings.parquet_dir), trade_date, preset_id, params_tuple)
        )
    except MarketDataError as exc:
        raise MarketDataUnavailable("行情数据暂不可读，请稍后重试") from exc

    for item in data["items"]:
        item["name"] = (names or {}).get(item["code"], "")
    return data


def _normalize_params(
    preset_id: str, params: dict[str, Any] | None
) -> tuple[int | float, ...]:
    if preset_id == TREND:
        return (_choice_int(params, _param_spec(TREND, "n")),)
    if preset_id == OVERSOLD:
        return (
            _choice_int(params, _param_spec(OVERSOLD, "n")),
            _threshold(params, _param_spec(OVERSOLD, "threshold")),
        )
    raise UnknownPreset(f"未知筛选方案：{preset_id}")


def _param_spec(preset_id: str, name: str) -> dict:
    return next(param for param in PRESETS[preset_id]["params"] if param["name"] == name)


def _choice_int(params: dict[str, Any] | None, spec: dict) -> int:
    raw = (params or {}).get(spec["name"], spec["default"])
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidScreenParam(_choice_message(spec)) from exc
    if value not in spec["options"]:
        raise InvalidScreenParam(_choice_message(spec))
    return value


def _choice_message(spec: dict) -> str:
    return f"{spec['label']}应为 {' 或 '.join(str(value) for value in spec['options'])}"


def _threshold(params: dict[str, Any] | None, spec: dict) -> float:
    raw = (params or {}).get(spec["name"], spec.get("default", 15))
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidScreenParam(_threshold_message(spec)) from exc
    if value < spec.get("min", 10) or value > spec.get("max", 30):
        raise InvalidScreenParam(_threshold_message(spec))
    return value


def _threshold_message(spec: dict) -> str:
    return f"{spec['label']}应为 {spec.get('min', 10):g}–{spec.get('max', 30):g}"


@lru_cache(maxsize=128)
def _cached_run(
    parquet_dir: str, trade_date: str, preset_id: str, params: tuple[int | float, ...]
) -> dict:
    store = ParquetStore(parquet_dir)
    if preset_id == TREND:
        return _run_trend(store, trade_date, int(params[0]))
    if preset_id == OVERSOLD:
        return _run_oversold(store, trade_date, int(params[0]), float(params[1]))
    raise UnknownPreset(f"未知筛选方案：{preset_id}")


def _load_window(store: ParquetStore, trade_date: str, lookback: int) -> _Window:
    frame = store.window_frame(trade_date, lookback)
    if frame.empty:
        raise NoMarketData("该交易日没有行情数据")

    # 与 trading_bars 同口径地剔停牌与缺后复权价的行，再按 code/date 排序。
    frame = frame[frame["tradestatus"] == 1]
    frame = frame[frame["adjClose"].notna()].sort_values(["code", "date"], kind="mergesort")
    if frame.empty:
        raise NoMarketData("该交易日没有行情数据")

    codes = frame["code"].to_numpy()
    changes = np.flatnonzero(codes[1:] != codes[:-1]) + 1
    return _Window(
        frame=frame,
        codes=codes,
        starts=np.r_[0, changes],
        ends=np.r_[changes, len(codes)],
        adj=frame["adjClose"].to_numpy(dtype=float),
        volume=frame["volume"].to_numpy(dtype=float),
        amount=frame["amount"].to_numpy(dtype=float),
        close=frame["close"].to_numpy(dtype=float),
        open=frame["open"].to_numpy(dtype=float),
        pct_chg=frame["pctChg"].to_numpy(dtype=float),
        is_st=frame["isST"].to_numpy(),
        dates=frame["date"].to_numpy(),
    )


def _in_universe(window: _Window, last: int, trade_date: str) -> bool:
    if window.dates[last] != trade_date:
        return False
    if window.is_st[last] != 0:
        return False
    if not np.isfinite(window.amount[last]) or window.amount[last] < MIN_AMOUNT:
        return False
    if not np.isfinite(window.close[last]) or window.close[last] < MIN_CLOSE:
        return False
    return True


def _item(code: str, latest: dict, evidence: str) -> dict:
    return {
        "code": code,
        "name": "",
        "close": _number(latest.get("close")),
        "pctChg": _number(latest.get("pctChg")),
        "amount": _number(latest.get("amount")),
        "turn": _number(latest.get("turn")),
        "evidence": evidence,
    }


def _run_trend(store: ParquetStore, trade_date: str, n: int) -> dict:
    window = _load_window(store, trade_date, max(MIN_BARS, n + 1))
    rule = _TrendRule(window=n)
    items: list[tuple[float, float, str, dict]] = []
    universe_count = 0

    for start, end in zip(window.starts, window.ends):
        if end - start < MIN_BARS:
            continue
        last = end - 1
        if not _in_universe(window, last, trade_date):
            continue
        universe_count += 1

        # 60 根只够进 universe，不够算 60 日突破；N=20 时仍可命中。
        if end - start < n + 1:
            continue
        highest = window.adj[end - 1 - n : end - 1].max()
        average = window.volume[end - 6 : end - 1].mean()
        if not np.isfinite(highest) or highest <= 0:
            continue
        if not np.isfinite(average) or average <= 0:
            continue
        ratio = window.volume[last] / average
        if not (window.adj[last] > highest and ratio >= 1.0):
            continue

        # 预过滤只负责缩小范围；最终入选仍由共享内核确认，避免两套口径分叉。
        bars = trading_bars(window.frame.iloc[start:end].to_dict("records"))
        signal = signal_at(rule, bars, len(bars) - 1)
        volume_signal = signal_at(_VolumeRule(), bars, len(bars) - 1)
        if signal is None or not signal.satisfied:
            continue
        if volume_signal is None or not volume_signal.satisfied:
            continue
        high = signal.value
        close_adj = signal.price
        ratio_value = volume_signal.value
        if high is None or close_adj is None or ratio_value is None or high <= 0:
            continue

        latest = bars[-1]
        latest_amount = _number(latest.get("amount"))
        if latest_amount is None:
            continue
        code = str(window.codes[start])
        breakout_pct = (close_adj / high - 1) * 100
        item = _item(code, latest, f"{n} 日新高 +{breakout_pct:.1f}%，量比 {ratio_value:.1f}")
        items.append((breakout_pct, -latest_amount, code, item))

    items.sort(key=lambda row: (row[0], row[1], row[2]))
    total = len(items)
    top = [row[3] for row in items[:MAX_ITEMS]]
    return _result(
        trade_date=trade_date,
        preset=TREND,
        params={"n": n},
        ranking={"metric": "breakoutPct", "direction": "asc", "label": "突破幅度"},
        universe_count=universe_count,
        items=top,
        total=total,
    )


def _run_oversold(
    store: ParquetStore, trade_date: str, n: int, threshold: float
) -> dict:
    window = _load_window(store, trade_date, max(MIN_BARS, n + 1))
    rule = _OversoldRule(window=n, threshold=threshold)
    hits: list[tuple[float, float, str, int, int]] = []
    universe_count = 0

    for start, end in zip(window.starts, window.ends):
        if end - start < MIN_BARS:
            continue
        last = end - 1
        if not _in_universe(window, last, trade_date):
            continue
        universe_count += 1

        if end - start < n + 1:
            continue
        highest = window.adj[end - 1 - n : end - 1].max()
        if not np.isfinite(highest) or highest <= 0:
            continue
        if not np.isfinite(window.pct_chg[last]) or window.pct_chg[last] <= 0:
            continue
        if not np.isfinite(window.open[last]) or not np.isfinite(window.close[last]):
            continue
        if window.close[last] <= window.open[last]:
            continue

        drop = (highest - window.adj[last]) / highest * 100
        if drop < threshold:
            continue
        hits.append((drop, -float(window.amount[last]), str(window.codes[start]), start, end))

    hits.sort(key=lambda row: (-row[0], row[1], row[2]))
    total = len(hits)
    top: list[dict] = []
    for _, _, code, start, end in hits[:MAX_ITEMS]:
        # 只对将要展示的候选做共享内核确认，避免上千只命中时逐只 to_dict。
        bars = trading_bars(window.frame.iloc[start:end].to_dict("records"))
        signal = signal_at(rule, bars, len(bars) - 1)
        if signal is None or not signal.satisfied or signal.value is None:
            continue
        latest = bars[-1]
        pct_chg = _number(latest.get("pctChg"))
        if pct_chg is None:
            continue
        top.append(
            _item(
                code,
                latest,
                f"{n} 日回撤 {signal.value:.1f}%，今日 {pct_chg:+.1f}%",
            )
        )

    return _result(
        trade_date=trade_date,
        preset=OVERSOLD,
        params={"n": n, "threshold": threshold},
        ranking={"metric": "drawdownPct", "direction": "desc", "label": "回撤幅度"},
        universe_count=universe_count,
        items=top,
        total=total,
    )


def _result(
    *,
    trade_date: str,
    preset: str,
    params: dict,
    ranking: dict,
    universe_count: int,
    items: list[dict],
    total: int,
) -> dict:
    top = items[:MAX_ITEMS]
    return {
        "tradeDate": trade_date,
        "preset": {"id": preset, "label": PRESETS[preset]["label"]},
        "params": params,
        "ranking": ranking,
        "universeCount": universe_count,
        "total": total,
        "returned": len(top),
        "truncated": total > len(top),
        "items": top,
    }


def _number(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)
