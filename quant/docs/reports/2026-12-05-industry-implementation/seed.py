# -*- coding: utf-8 -*-
"""给截图取证造一份完整规模的合成行情（只在临时目录，不进仓库数据目录）。

行业归属用仓库里的真实工作簿 `docs/data/申万行业分类2021.xlsx`，所以 31 个一级、
134 个二级、5216 只覆盖、各行业样本数分布都与真实场景同量级；价格、估值是随机游走，
只用于看布局与状态，不是口径证据（口径由 tests/ 下的断言守着）。

跑法：
    cd quant/backend && .venv/Scripts/python.exe ../../quant/docs/reports/<dir>/seed.py
"""
from __future__ import annotations

import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

BACKEND = Path(__file__).resolve().parents[3] / "backend"
sys.path.insert(0, str(BACKEND))

from app.config import Settings  # noqa: E402
from app.services.industry_import import import_industry  # noqa: E402
from app.storage.parquet_store import ParquetStore  # noqa: E402
from app.storage.schema import STORE_COLUMNS  # noqa: E402

WORKBOOK = Path("F:/Project/TradeTrace/docs/data/申万行业分类2021.xlsx")
TMP = Path("C:/Users/bearg/AppData/Local/Temp/tradetrace-industry-verify")
DAYS = 70
START = date(2026, 9, 1)
SEED = 20261205


def trading_days(count: int) -> list[str]:
    day, out = START, []
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def stock_codes() -> list[tuple[str, str, str, str, str]]:
    from openpyxl import load_workbook

    book = load_workbook(WORKBOOK, read_only=True, data_only=True)
    sheet = book["个股归属"]
    rows = list(sheet.iter_rows(values_only=True))
    header = [str(cell or "") for cell in rows[0]]
    index = {name: header.index(name) for name in ("code", "sw1", "sw2", "sw3", "sw3_code")}
    out = []
    for row in rows[1:]:
        code = row[index["code"]]
        if not code:
            continue
        out.append(
            (
                str(code),
                str(row[index["sw1"]] or ""),
                str(row[index["sw2"]] or ""),
                str(row[index["sw3"]] or ""),
                str(row[index["sw3_code"]] or ""),
            )
        )
    book.close()
    return out


def build(settings: Settings) -> None:
    rng = random.Random(SEED)
    days = trading_days(DAYS)
    stocks = stock_codes()
    rows: list[dict] = []
    for code, _sw1, _sw2, _sw3, _sw3_code in stocks:
        price = rng.uniform(4.0, 60.0)
        pe = rng.uniform(-25.0, 55.0) if rng.random() < 0.28 else rng.uniform(4.0, 55.0)
        pb = rng.uniform(0.4, 6.0)
        pcf = rng.uniform(-6.0, 18.0) if rng.random() < 0.5 else rng.uniform(0.5, 18.0)
        turn = rng.uniform(0.3, 4.0)
        volume = rng.uniform(2e5, 4e7)
        amount = rng.uniform(6e6, 6e8)
        is_st = 1 if rng.random() < 0.04 else 0
        for day in days:
            preclose = price
            price = max(1.2, price * (1 + rng.gauss(0.0005, 0.022)))
            rows.append(
                {
                    "date": day,
                    "code": code,
                    "open": round(preclose * (1 + rng.gauss(0, 0.006)), 3),
                    "high": round(max(preclose, price) * (1 + abs(rng.gauss(0, 0.006))), 3),
                    "low": round(min(preclose, price) * (1 - abs(rng.gauss(0, 0.006))), 3),
                    "close": round(price, 3),
                    "preclose": round(preclose, 3),
                    "volume": round(volume, 1),
                    "amount": round(amount, 1),
                    "adjustflag": 3,
                    "turn": round(turn, 3),
                    "tradestatus": 0 if rng.random() < 0.01 else 1,
                    "pctChg": round((price / preclose - 1) * 100, 4),
                    "peTTM": round(pe, 3),
                    "pbMRQ": round(pb, 3),
                    "psTTM": round(rng.uniform(0.5, 12.0), 3),
                    "pcfNcfTTM": round(pcf, 3),
                    "isST": is_st,
                    "back_factor": 1.0,
                }
            )
    frame = pd.DataFrame(rows, columns=STORE_COLUMNS)
    ParquetStore(settings.parquet_dir).merge(frame)
    print(f"行情：{len(stocks)} 只 × {len(days)} 个交易日 = {len(frame)} 行")

    result = import_industry(settings, "cli", file_bytes=WORKBOOK.read_bytes(), file_name=WORKBOOK.name)
    print(f"分类：{result.result}，覆盖 {result.preview.coverage} 只" if result.preview else result.result)


def main() -> None:
    settings = Settings(
        config_path=TMP / "config.toml",
        host="127.0.0.1",
        port=8321,
        raw_dir=TMP / "raw",
        parquet_dir=TMP / "parquet",
        meta_dir=TMP / "meta",
        industry_file=WORKBOOK,
        timezone="Asia/Shanghai",
        log_level="INFO",
        cors_origins=["http://127.0.0.1:5173"],
    )
    for directory in (settings.raw_dir, settings.parquet_dir, settings.meta_dir):
        directory.mkdir(parents=True, exist_ok=True)
    build(settings)
    print(f"数据目录：{TMP}")


if __name__ == "__main__":
    main()
