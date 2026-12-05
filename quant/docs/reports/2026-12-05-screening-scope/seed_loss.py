# -*- coding: utf-8 -*-
"""给「亏损股百分位显示破折号」造一份小规模行情（临时目录，不进仓库数据目录）。

为什么另造一份：满量数据下行业内 `pct=20` 命中 500+ 只，而结果只展示前 100 只，
亏损股按口径恒排末尾——它永远落在截断线之外，界面上看不到那一格破折号。
所以这里只留 6 个一级行业 × 各 50 只，让命中数落在 100 以内，末段的亏损股才看得见。
只用于看渲染，不是口径证据（口径由 `tests/test_industry_percentile.py` 守着）。

跑法：
    cd quant/backend && .venv/Scripts/python.exe ../../quant/docs/reports/<dir>/seed_loss.py
"""
from __future__ import annotations

import random
import sys
from collections import defaultdict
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
TMP = Path("C:/Users/bearg/AppData/Local/Temp/tradetrace-screening-dash")
DAYS = 70
START = date(2026, 9, 1)
SEED = 20261205
INDUSTRIES = 6
PER_INDUSTRY = 50


def trading_days(count: int) -> list[str]:
    day, out = START, []
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def stock_codes() -> list[tuple[str, str]]:
    from openpyxl import load_workbook

    book = load_workbook(WORKBOOK, read_only=True, data_only=True)
    sheet = book["个股归属"]
    rows = list(sheet.iter_rows(values_only=True))
    header = [str(cell or "") for cell in rows[0]]
    index = {name: header.index(name) for name in ("code", "sw1")}
    buckets: dict[str, list[str]] = defaultdict(list)
    for row in rows[1:]:
        code = row[index["code"]]
        sw1 = str(row[index["sw1"]] or "").strip()
        if code and sw1:
            buckets[sw1].append(str(code))
    book.close()
    picked: list[tuple[str, str]] = []
    for sw1 in list(buckets)[:INDUSTRIES]:
        picked.extend((code, sw1) for code in buckets[sw1][:PER_INDUSTRY])
    return picked


def build(settings: Settings) -> None:
    rng = random.Random(SEED)
    days = trading_days(DAYS)
    stocks = stock_codes()
    rows: list[dict] = []
    for code, _sw1 in stocks:
        price = rng.uniform(4.0, 60.0)
        # 约 35% 的票亏损（PE 为负）：命中数里要留出几只亏损股，末段才看得到破折号
        pe = rng.uniform(-25.0, -1.0) if rng.random() < 0.35 else rng.uniform(4.0, 55.0)
        pb = rng.uniform(0.4, 6.0)
        pcf = rng.uniform(0.5, 18.0)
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
                    "volume": round(rng.uniform(2e5, 4e7), 1),
                    "amount": round(rng.uniform(6e7, 6e8), 1),
                    "adjustflag": 3,
                    "turn": round(rng.uniform(0.3, 4.0), 3),
                    "tradestatus": 1,
                    "pctChg": round((price / preclose - 1) * 100, 4),
                    "peTTM": round(pe, 3),
                    "pbMRQ": round(pb, 3),
                    "psTTM": round(rng.uniform(0.5, 12.0), 3),
                    "pcfNcfTTM": round(pcf, 3),
                    "isST": 0,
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
        port=8322,
        raw_dir=TMP / "raw",
        parquet_dir=TMP / "parquet",
        meta_dir=TMP / "meta",
        industry_file=WORKBOOK,
        timezone="Asia/Shanghai",
        log_level="WARNING",
        cors_origins=["http://127.0.0.1:5173"],
    )
    for directory in (settings.raw_dir, settings.parquet_dir, settings.meta_dir):
        directory.mkdir(parents=True, exist_ok=True)
    build(settings)
    (TMP / "config.toml").write_text(
        "\n".join(
            [
                "[server]",
                'host = "127.0.0.1"',
                "port = 8322",
                "",
                "[data]",
                f'raw_dir = "{settings.raw_dir.as_posix()}"',
                f'parquet_dir = "{settings.parquet_dir.as_posix()}"',
                f'meta_dir = "{settings.meta_dir.as_posix()}"',
                f'industry_file = "{WORKBOOK.as_posix()}"',
                "",
                "[app]",
                'timezone = "Asia/Shanghai"',
                'log_level = "WARNING"',
                'cors_origins = ["http://127.0.0.1:5173"]',
                "",
                "[schedule]",
                "enabled = false",
                'time = "18:00"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    print(f"数据目录：{TMP}")


if __name__ == "__main__":
    main()
