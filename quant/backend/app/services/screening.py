# -*- coding: utf-8 -*-
"""股票筛选：方案定义、横截面条件编排、排序与结果组装。

边界（ADR 0013）：
- 只读行情，不写 alert_rule / rule_state_event，不产生预警或推送；
- 趋势判定复用 `signals.signal_at`，与规则求值保持同一套窗口/复权/停牌口径；
- 全市场读取走 storage 的 `window_frame`，本模块不拼 SQL。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import pandas as pd

from app.config import Settings
from app.services.signals import signal_at, trading_bars
from app.storage.parquet_store import MarketDataError, ParquetStore

TREND = "trend"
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
    }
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
class _VolumeRule:
    """量比复用共享内核的 volume_surge 分支，避免选股另写一套均量逻辑。"""

    type: str = "volume_surge"
    window: int = 5
    threshold: float = 1.0


def list_presets() -> dict:
    """返回已注册方案的元数据；当前只有趋势突破，后续预设按同一形状追加。"""
    return {"items": [copy.deepcopy(PRESETS[TREND])]}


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

    n = _trend_n(params)
    store = ParquetStore(settings.parquet_dir)
    try:
        trade_date = store.latest_date()
    except MarketDataError as exc:
        raise MarketDataUnavailable("行情数据暂不可读，请稍后重试") from exc
    if trade_date is None:
        raise NoMarketData("该交易日没有行情数据")

    try:
        data = copy.deepcopy(_cached_run(str(settings.parquet_dir), trade_date, preset_id, (n,)))
    except MarketDataError as exc:
        raise MarketDataUnavailable("行情数据暂不可读，请稍后重试") from exc

    for item in data["items"]:
        item["name"] = (names or {}).get(item["code"], "")
    return data


@lru_cache(maxsize=128)
def _cached_run(parquet_dir: str, trade_date: str, preset_id: str, params: tuple[int]) -> dict:
    if preset_id != TREND:
        raise UnknownPreset(f"未知筛选方案：{preset_id}")
    return _run_trend(ParquetStore(parquet_dir), trade_date, params[0])


def _trend_n(params: dict[str, Any] | None) -> int:
    raw = (params or {}).get("n", 60)
    try:
        n = int(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidScreenParam("N 应为 20 或 60") from exc
    options = PRESETS[TREND]["params"][0]["options"]
    if n not in options:
        raise InvalidScreenParam("N 应为 20 或 60")
    return n


def _run_trend(store: ParquetStore, trade_date: str, n: int) -> dict:
    frame = store.window_frame(trade_date, max(MIN_BARS, n + 1))
    if frame.empty:
        raise NoMarketData("该交易日没有行情数据")

    rule = _TrendRule(window=n)
    items: list[tuple[float, float, str, dict]] = []
    universe_count = 0

    for code, group in frame.groupby("code", sort=False):
        bars = trading_bars(group.sort_values("date").to_dict("records"))
        if len(bars) < MIN_BARS:
            continue
        latest = bars[-1]
        if latest.get("date") != trade_date:
            continue
        if not _passes_hard_filter(latest):
            continue
        universe_count += 1

        signal = signal_at(rule, bars, len(bars) - 1)
        if signal is None or not signal.satisfied:
            continue
        highest = signal.value
        close_adj = signal.price
        if highest is None or close_adj is None or highest <= 0:
            continue

        volume_signal = signal_at(_VolumeRule(), bars, len(bars) - 1)
        if volume_signal is None or not volume_signal.satisfied:
            continue
        ratio = volume_signal.value
        if ratio is None:
            continue

        amount = _number(latest.get("amount"))
        if amount is None:
            continue
        breakout_pct = (close_adj / highest - 1) * 100
        item = {
            "code": str(code),
            "name": "",
            "close": _number(latest.get("close")),
            "pctChg": _number(latest.get("pctChg")),
            "amount": amount,
            "turn": _number(latest.get("turn")),
            "evidence": f"{n} 日新高 +{breakout_pct:.1f}%，量比 {ratio:.1f}",
        }
        items.append((breakout_pct, -amount, str(code), item))

    items.sort(key=lambda row: (row[0], row[1], row[2]))
    total = len(items)
    top = [row[3] for row in items[:MAX_ITEMS]]
    return {
        "tradeDate": trade_date,
        "preset": {"id": TREND, "label": PRESETS[TREND]["label"]},
        "params": {"n": n},
        "ranking": {
            "metric": "breakoutPct",
            "direction": "asc",
            "label": "突破幅度",
        },
        "universeCount": universe_count,
        "total": total,
        "returned": len(top),
        "truncated": total > len(top),
        "items": top,
    }


def _passes_hard_filter(latest: dict) -> bool:
    if _int(latest.get("isST")) != 0:
        return False
    amount = _number(latest.get("amount"))
    close = _number(latest.get("close"))
    if amount is None or amount < MIN_AMOUNT:
        return False
    if close is None or close < MIN_CLOSE:
        return False
    return True


def _number(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)


def _int(value: object) -> int | None:
    number = _number(value)
    return None if number is None else int(number)
