# -*- coding: utf-8 -*-
"""均线位置快照：某交易日、某只（或自选里的）股票相对 MA5 / MA20 / MA60 的状态读数。

口径（spec「指标口径」「触及判定」，ADR 0014）：

- 均线与比较一律后复权：均线用 `adjClose`，比较用 `adjClose / adjHigh / adjLow`；
  触及方向另用 `adjOpen = open × back_factor` 现算，不改存储、不改 `window_frame` 的 SQL；
- 窗口含当日，停牌行与缺后复权价的行不进窗口；有效样本不足 N 时 `ma` 与 `deviationPct`
  为 `None`，不用 0 或部分窗口兜底——0% 会被读成「精准贴线」；
- 触及判定不在这里：调用共享信号内核的 `signals.touch_type`，与日报、筛选预设共用一份口径；
- 只读行情、不落库、不写预警：它是**状态快照**，不是事件（ADR 0013 / 0014）。

`code` 给了就只算这一只，且**不受自选范围限制**——个股详情页要能打开任意股票；
不给则按自选里的股票（`kind=stock`）算，指数不进（指数没有停牌标记与复权因子）。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import pandas as pd

from app.config import Settings
from app.services import why
from app.services.signals import TOUCH_NONE, touch_type
from app.storage.parquet_store import MarketDataError, ParquetStore
from app.storage.schema import normalize_code
from app.storage.watchlist_store import KIND_STOCK, load_watchlist

# 短中长各一条；不加 MA10 / MA30
MA_WINDOWS = (5, 20, 60)
# 窗口取 60 + 30 根：算当日读数只要「60 根 MA60 + 1 根昨日均线」，但连续同侧天数要逐日
# 回看「那一天的均线」，而每一天都得凑够 window 个样本。只读 61 根时 MA60 的连续天数最多
# 数到 2 天——「站上第 30 天」会显示成「站上第 2 天」，比不给这个数更糟；多读 30 根让三条线
# 都能数到 30 天以上（MA5 86 天 / MA20 71 天 / MA60 31 天），读窗口只涨约四成。
STREAK_DAYS_CAP = 30
LOOKBACK_BARS = max(MA_WINDOWS) + STREAK_DAYS_CAP

CLOSE_ABOVE = "above"
CLOSE_BELOW = "below"
ALIGN_BULL = "bull"
ALIGN_BEAR = "bear"
ALIGN_MIXED = "mixed"


class MaPositionError(Exception):
    """均线位置业务异常基类。"""


class NoMarketData(MaPositionError):
    pass


class MarketDataUnavailable(MaPositionError):
    pass


@dataclass(frozen=True)
class _Window:
    """一段已完成停牌/复权清洗、按 code/date 排序的横截面窗口。"""

    frame: pd.DataFrame
    codes: np.ndarray
    starts: np.ndarray
    ends: np.ndarray
    adj: np.ndarray
    adj_high: np.ndarray
    adj_low: np.ndarray
    adj_open: np.ndarray
    close: np.ndarray
    dates: np.ndarray


def clear_cache() -> None:
    """测试与运维用的缓存清理入口。"""
    _cached_snapshot.cache_clear()


def snapshot(
    settings: Settings,
    trade_date: str | None = None,
    code: str | None = None,
    *,
    names: dict[str, str] | None = None,
) -> dict:
    """返回 API 响应里的 `data`：`tradeDate` / `items` / `touched`。

    `trade_date` 缺省取库内最近已入库交易日；给了但库内没有 → NoMarketData。
    """
    store = ParquetStore(settings.parquet_dir)
    if trade_date is None:
        trade_date = _latest_date(store)
        if trade_date is None:
            raise NoMarketData("该交易日没有行情数据")
    elif not _has_date(store, trade_date):
        raise NoMarketData("该交易日没有行情数据")

    codes = _scope_codes(settings, code)
    if not codes:
        # 自选为空不算错误：页面要显示「去添加自选」而不是一张错误条
        return {"tradeDate": trade_date, "items": [], "touched": []}

    try:
        data = copy.deepcopy(_cached_snapshot(str(settings.parquet_dir), trade_date, codes))
    except MarketDataError as exc:
        raise MarketDataUnavailable("行情数据暂不可读，请稍后重试") from exc

    for item in data["items"]:
        item["name"] = (names or {}).get(item["code"], "")
    return data


def _latest_date(store: ParquetStore) -> str | None:
    try:
        return store.latest_date()
    except MarketDataError as exc:
        raise MarketDataUnavailable("行情数据暂不可读，请稍后重试") from exc


def _has_date(store: ParquetStore, trade_date: str) -> bool:
    try:
        return store.has_date(trade_date)
    except MarketDataError as exc:
        raise MarketDataUnavailable("行情数据暂不可读，请稍后重试") from exc


def _scope_codes(settings: Settings, code: str | None) -> tuple[str, ...]:
    """给了 `code` 就只算这一只，不看自选；否则取自选里的股票条目。"""
    if code is not None and code != "":
        return (normalize_code(code),)
    return tuple(
        entry.code for entry in load_watchlist(settings.meta_dir) if entry.kind == KIND_STOCK
    )


@lru_cache(maxsize=128)
def _cached_snapshot(parquet_dir: str, trade_date: str, codes: tuple[str, ...]) -> dict:
    """按 (行情目录, 交易日, 代码集合) 缓存成功结果；错误不缓存，新数据自然换 key。"""
    window = _load_window(ParquetStore(parquet_dir), trade_date)
    wanted = set(codes)
    items: list[dict] = []
    touched: list[str] = []

    for start, end in zip(window.starts, window.ends):
        code = str(window.codes[start])
        if code not in wanted:
            continue
        # 当日停牌（或无当日数据）的标的不出现在结果里，也不报错
        if str(window.dates[end - 1]) != trade_date:
            continue
        item = _item(code, window, int(start), int(end))
        items.append(item)
        if any(row["touchType"] not in (None, TOUCH_NONE) for row in item["mas"]):
            touched.append(code)

    items.sort(key=lambda item: item["code"])
    touched.sort()
    return {"tradeDate": trade_date, "items": items, "touched": touched}


def _load_window(store: ParquetStore, trade_date: str) -> _Window:
    frame = store.window_frame(trade_date, LOOKBACK_BARS)
    if frame.empty:
        raise NoMarketData("该交易日没有行情数据")

    # 与 signals.trading_bars 同口径：剔停牌与缺后复权价的行，再按 code/date 排序
    frame = frame[frame["tradestatus"] == 1]
    frame = frame[frame["adjClose"].notna()].sort_values(["code", "date"], kind="mergesort")
    if frame.empty:
        raise NoMarketData("该交易日没有行情数据")

    codes = frame["code"].to_numpy()
    changes = np.flatnonzero(codes[1:] != codes[:-1]) + 1
    back_factor = frame["back_factor"].to_numpy(dtype=float)
    return _Window(
        frame=frame,
        codes=codes,
        starts=np.r_[0, changes],
        ends=np.r_[changes, len(codes)],
        adj=frame["adjClose"].to_numpy(dtype=float),
        adj_high=frame["adjHigh"].to_numpy(dtype=float),
        adj_low=frame["adjLow"].to_numpy(dtype=float),
        # 后复权开盘价现算：存储里只有不复权 open 与 back_factor，不为它加列
        adj_open=frame["open"].to_numpy(dtype=float) * back_factor,
        close=frame["close"].to_numpy(dtype=float),
        dates=frame["date"].to_numpy(),
    )


def _item(code: str, window: _Window, start: int, end: int) -> dict:
    adj = window.adj[start:end]
    rows = [
        _ma_row(
            window=index,
            adj=adj,
            adj_high=window.adj_high[start:end],
            adj_low=window.adj_low[start:end],
            adj_open=window.adj_open[start:end],
        )
        for index in MA_WINDOWS
    ]
    return {
        "code": code,
        "name": "",
        "close": _number(window.close[end - 1]),
        "alignment": _alignment(rows),
        "mas": rows,
    }


def _ma_row(
    *, window: int, adj: np.ndarray, adj_high: np.ndarray, adj_low: np.ndarray, adj_open: np.ndarray
) -> dict:
    """一条均线的读数；样本不足或数值不可用时整行留空，不返回 0 / none。"""
    blank = {
        "window": window,
        "ma": None,
        "deviationPct": None,
        "closeSide": None,
        "touchType": None,
        "deltaPp": None,
        "streakDays": None,
        # 数据不足时没有可比的值，明细留空，页面据此显示「暂无明细」
        "why": [],
    }
    if len(adj) < window:
        return blank

    moving = _moving_average(adj, window)
    ma = moving[-1]
    if ma is None or not np.isfinite(ma) or ma <= 0:
        return blank

    close = float(adj[-1])
    deviation = round((close - ma) / ma * 100, 2)
    above = close >= ma
    previous_ma = moving[-2] if len(moving) > 1 else None
    previous_close = float(adj[-2]) if len(adj) > 1 else None
    touch = touch_type(
        adj_open=float(adj_open[-1]),
        adj_high=float(adj_high[-1]),
        adj_low=float(adj_low[-1]),
        adj_close=close,
        ma=float(ma),
        prev_adj_close=previous_close,
        prev_ma=None if previous_ma is None else float(previous_ma),
    )
    if touch is None:
        # 均线或开盘价不是可用的数：整条均线按数据不足处理，跳过而不是给 none
        return blank

    return {
        "window": window,
        "ma": round(float(ma), 4),
        "deviationPct": deviation,
        "closeSide": CLOSE_ABOVE if above else CLOSE_BELOW,
        "touchType": touch,
        "deltaPp": _delta_pp(deviation, previous_ma, previous_close),
        "streakDays": _streak_days(adj, moving, above),
        # 明细与判定同源：与 `/screenings/ma_touch` 的同一只票同一天逐字相同
        "why": why.touch_rows(
            ma=float(ma),
            high=float(adj_high[-1]),
            low=float(adj_low[-1]),
            adj_open=float(adj_open[-1]),
            close=close,
            touch=touch,
            prev_close=previous_close,
            prev_ma=None if previous_ma is None else float(previous_ma),
            window=window,
        ),
    }


def _delta_pp(deviation: float, previous_ma: float | None, previous_close: float | None) -> float | None:
    """较昨日偏离变化（pp）；昨日窗口不足时不给数——0 会被读成「今天和昨天一样」。"""
    if previous_ma is None or previous_close is None:
        return None
    if not np.isfinite(previous_ma) or previous_ma <= 0:
        return None
    previous_deviation = round((previous_close - previous_ma) / previous_ma * 100, 2)
    return round(deviation - previous_deviation, 2)


def _streak_days(adj: np.ndarray, moving: list[float | None], above: bool) -> int | None:
    """从当日往回数收盘位于同一侧的交易日数；停牌行已不在窗口里，方向翻转即停。

    上限由窗口决定：MA5 最多数 86 天、MA20 71 天、MA60 31 天（见 `LOOKBACK_BARS`）。
    """
    count = 0
    for index in range(len(adj) - 1, -1, -1):
        ma = moving[index]
        if ma is None or not np.isfinite(ma) or ma <= 0:
            break
        if (float(adj[index]) >= ma) != above:
            break
        count += 1
    return count or None


def _moving_average(adj: np.ndarray, window: int) -> list[float | None]:
    """与窗口等长的均线序列；每个位置用「含自己在内的最近 window 个样本」，不足处为 None。"""
    sums = np.concatenate(([0.0], np.cumsum(adj)))
    return [
        None if index + 1 < window else (sums[index + 1] - sums[index + 1 - window]) / window
        for index in range(len(adj))
    ]


def _alignment(rows: list[dict]) -> str | None:
    """三条均线的相对位置（只看均线值、不看斜率）；任一条为空时整体为空。"""
    values = [row["ma"] for row in rows]
    if any(value is None for value in values):
        return None
    short, middle, long = values
    if short > middle > long:
        return ALIGN_BULL
    if short < middle < long:
        return ALIGN_BEAR
    return ALIGN_MIXED


def _number(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)
