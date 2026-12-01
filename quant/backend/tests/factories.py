# -*- coding: utf-8 -*-
"""测试用的行情数据构造器：只写最小必要字段，保持 CSV 的 18 列结构。"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from app.storage.schema import DAILY_COLUMNS, FACTOR_COLUMNS, STORE_COLUMNS

TRADE_DATE = "2026-06-15"


def bar(
    trade_date: str,
    code: str,
    close: float,
    *,
    preclose: float | None = None,
    volume: str | float = 1000,
    tradestatus: int = 1,
    pct_chg: float = 0,
) -> dict:
    return {
        "date": trade_date,
        "code": code,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "preclose": close if preclose is None else preclose,
        "volume": volume,
        "amount": 100_000,
        "adjustflag": 3,
        "turn": 0.1,
        "tradestatus": tradestatus,
        "pctChg": pct_chg,
        "peTTM": 10,
        "pbMRQ": 1,
        "psTTM": 1,
        "pcfNcfTTM": 1,
        "isST": 0,
    }


def write_daily(root: Path, trade_date: str, rows: list[dict]) -> None:
    path = root / "daily" / f"{trade_date}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=DAILY_COLUMNS).to_csv(path, index=False, encoding="utf-8-sig")


def market_rows(
    code: str,
    prices: list[float],
    *,
    start: str = "2026-01-05",
    volumes: list[float] | None = None,
    amounts: list[float] | None = None,
    opens: list[float] | None = None,
    highs: list[float] | None = None,
    lows: list[float] | None = None,
    pct_chgs: list[float] | None = None,
    turns: list[float] | None = None,
    back_factors: list[float] | None = None,
    pe_ttms: list[float] | None = None,
    pb_mrqs: list[float] | None = None,
    pcf_ncf_ttms: list[float] | None = None,
    turn: float = 1.0,
    back_factor: float = 1.0,
    is_st: int = 0,
    tradestatus: int | list[int] = 1,
) -> list[dict]:
    """构造可直接写入 ParquetStore 的日 K 行，供筛选/横截面测试使用。

    `highs` / `lows` 缺省等于收盘（一根没有振幅的 K 线）；`tradestatus` 可给整列同一个值，
    也可给逐行列表（停牌日仍带着价格，正如真实数据）。
    """
    day = date.fromisoformat(start)
    rows: list[dict] = []
    for index, close in enumerate(prices):
        while day.weekday() >= 5:
            day += timedelta(days=1)
        rows.append(
            {
                "date": day.isoformat(),
                "code": code,
                "open": close if opens is None else opens[index],
                "high": close if highs is None else highs[index],
                "low": close if lows is None else lows[index],
                "close": close,
                "preclose": close,
                "volume": 1000.0 if volumes is None else volumes[index],
                "amount": 100_000_000.0 if amounts is None else amounts[index],
                "adjustflag": 3,
                "turn": turn if turns is None else turns[index],
                "tradestatus": tradestatus if isinstance(tradestatus, int) else tradestatus[index],
                "pctChg": 0.0 if pct_chgs is None else pct_chgs[index],
                "peTTM": 10.0 if pe_ttms is None else pe_ttms[index],
                "pbMRQ": 1.0 if pb_mrqs is None else pb_mrqs[index],
                "psTTM": 1.0,
                "pcfNcfTTM": 1.0 if pcf_ncf_ttms is None else pcf_ncf_ttms[index],
                "isST": is_st,
                "back_factor": back_factor if back_factors is None else back_factors[index],
            }
        )
        day += timedelta(days=1)
    return rows


def write_market(settings, rows: list[dict]) -> None:
    """把行情行写进测试 settings 的 Parquet 目录。"""
    from app.storage.parquet_store import ParquetStore

    ParquetStore(settings.parquet_dir).merge(pd.DataFrame(rows, columns=STORE_COLUMNS))


def write_factors(root: Path, file_date: str, rows: list[tuple[str, str, float]]) -> None:
    path = root / "factors" / f"{file_date}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    factor_frame(rows).to_csv(path, index=False, encoding="utf-8-sig")


def write_yearly_factors(root: Path, year: str, rows: list[tuple[str, str, float]]) -> None:
    """按年归档的除权清单：`factors/YYYY.csv`。"""
    path = root / "factors" / f"{year}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    factor_frame(rows).to_csv(path, index=False, encoding="utf-8-sig")


def factor_frame(rows: list[tuple[str, str, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "code": code,
                "dividOperateDate": event_date,
                "foreAdjustFactor": 1 / factor,
                "backAdjustFactor": factor,
                "adjustFactor": factor,
            }
            for code, event_date, factor in rows
        ],
        columns=FACTOR_COLUMNS,
    )


def adj_bars(
    prices: list[float],
    *,
    volumes: list[float] | None = None,
    tradestatus: list[int] | None = None,
    start: str = "2026-01-05",
    code: str = "sh.600000",
) -> list[dict]:
    """构造 `ParquetStore.series()` 形状的行序列，因子为 1，故 adjClose == close。"""
    from datetime import date, timedelta

    day = date.fromisoformat(start)
    rows: list[dict] = []
    for index, price in enumerate(prices):
        while day.weekday() >= 5:
            day += timedelta(days=1)
        rows.append(
            {
                "date": day.isoformat(),
                "code": code,
                "close": price,
                "adjClose": price,
                "volume": 1000.0 if volumes is None else volumes[index],
                "tradestatus": 1 if tradestatus is None else tradestatus[index],
            }
        )
        day += timedelta(days=1)
    return rows
