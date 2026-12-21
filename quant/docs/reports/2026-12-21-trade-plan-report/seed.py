# -*- coding: utf-8 -*-
r"""10 号票日报页面取证：在隔离临时目录里造三份日报（正常 / 未同步 / 陈旧）。

跑法（在 quant/backend 下）：.\.venv\Scripts\python.exe ..\docs\reports\2026-12-21-trade-plan-report\seed.py
输出：临时目录 %TEMP%/quant-trade-plan-report 下的 config.toml 与 data；不改真实用户数据。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve()
QUANT_ROOT = HERE.parents[3]
BACKEND = QUANT_ROOT / "backend"
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

from app.config import load_settings  # noqa: E402
from app.services import holdings as holdings_service  # noqa: E402
from app.services import notify, plan_eval, plans as plans_service, report  # noqa: E402
from app.services.notify import PushOutcome  # noqa: E402
from app.storage import meta_db, notify_store  # noqa: E402
from app.storage.stock_names import StockNameCache  # noqa: E402
from factories import write_market  # noqa: E402

ROOT = Path(tempfile.gettempdir()) / "quant-trade-plan-report"
CODE_A = "sh.600519"  # 持有中 + 新鲜快照
CODE_B = "sh.600000"  # 待入场 → 入场提醒（已推送）
CODE_C = "sh.600036"  # 待入场 → 入场提醒（超限未推送）
CODE_D = "sz.000001"  # 持有中（较早入场）；未同步 / 陈旧阶段展示
NAMES = {
    CODE_A: "贵州茅台",
    CODE_B: "浦发银行",
    CODE_C: "招商银行",
    CODE_D: "平安银行",
}
PARAMS = {
    "breakoutWindow": 10,
    "volumeWindow": 2,
    "minVolumeRatio": 1.0,
    "trendMaWindow": 20,
    "maSlopeLookback": 1,
    "maSlopeFlatPct": 0.0,
    "deviationMaWindow": 5,
    "maxDeviationPct": 50.0,
    "timeStopDays": 3,
    "trailingType": "drawdown",
    "trailingDrawdownPct": 8.0,
}


class FakeProvider:
    def fetch_names(self) -> dict[str, str]:
        return dict(NAMES)


class SeedNotifier:
    """只标记已推送，不发任何真实网络请求。"""

    configured = True

    def send(self, alert: dict) -> PushOutcome:
        return PushOutcome(ok=True, channel="ntfy")

    def send_report(self, report: dict) -> PushOutcome:  # pragma: no cover - 不投递
        return PushOutcome(ok=False, error="seed 不投递")


def business_days(count: int, start: str = "2026-01-05") -> list[str]:
    day = date.fromisoformat(start)
    days: list[str] = []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day = date.fromordinal(day.toordinal() + 1)
    return days


def market_row(code: str, trade_date: str, close: float, prev: float | None, volume: float) -> dict:
    preclose = close if prev is None else prev
    return {
        "date": trade_date,
        "code": code,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "preclose": preclose,
        "volume": volume,
        "amount": 100_000_000.0,
        "adjustflag": 3,
        "turn": 1.0,
        "tradestatus": 1,
        "pctChg": (close - preclose) / preclose * 100 if preclose else 0.0,
        "peTTM": 10.0,
        "pbMRQ": 1.0,
        "psTTM": 1.0,
        "pcfNcfTTM": 1.0,
        "isST": 0,
        "back_factor": 1.0,
    }


def trend_rows(code: str, days: list[str]) -> list[dict]:
    rows: list[dict] = []
    prev: float | None = None
    for index, day in enumerate(days):
        if index < 18:
            close = 10.0
        elif index < 21:
            close = 10.1
        elif index == 21:
            close = 10.6
        elif index == 22:
            close = 10.8
        elif index == 23:
            close = 9.8
        elif index == 24:
            close = 11.0
        else:
            close = 11.0
        volume = 3000.0 if index in (21, 22, 24) else 1000.0
        rows.append(market_row(code, day, close, prev, volume))
        prev = close
    return rows


def exit_rows(code: str, days: list[str]) -> list[dict]:
    rows: list[dict] = []
    prev: float | None = None
    for index, day in enumerate(days):
        if index <= 20:
            close = 10.1
        elif index == 21:
            close = 10.5
        elif index == 22:
            close = 10.4
        elif index == 23:
            close = 10.3
        elif index == 24:
            close = 9.0
        else:
            close = 8.8
        rows.append(market_row(code, day, close, prev, 1000.0))
        prev = close
    return rows


def main() -> None:
    shutil.rmtree(ROOT, ignore_errors=True)
    ROOT.mkdir(parents=True)
    config = ROOT / "config.toml"
    config.write_text(
        "\n".join(
            [
                "[server]",
                'host = "127.0.0.1"',
                "port = 8141",
                "",
                "[data]",
                f'raw_dir = "{(ROOT / "raw").as_posix()}"',
                f'parquet_dir = "{(ROOT / "parquet").as_posix()}"',
                f'meta_dir = "{(ROOT / "meta").as_posix()}"',
                "",
                "[app]",
                'timezone = "Asia/Shanghai"',
                'cors_origins = ["http://127.0.0.1:8141"]',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    settings = load_settings(config)
    (ROOT / "meta").mkdir(parents=True, exist_ok=True)
    StockNameCache(settings.meta_dir, FakeProvider()).refresh()
    days = business_days(30)
    write_market(
        settings,
        exit_rows(CODE_A, days)
        + trend_rows(CODE_B, days)
        + trend_rows(CODE_C, days)
        + trend_rows(CODE_D, days),
    )

    state = {
        "today": date.fromisoformat(days[0]),
        "now": datetime.fromisoformat(f"{days[5]}T04:00:00+00:00").astimezone(timezone.utc),
    }
    plans_service._today = lambda _settings: state["today"]
    holdings_service._utcnow = lambda: state["now"]
    plan_eval._utcnow = lambda: state["now"]

    # 1) 从未同步持仓：只有 D 一张较早入场的持有中计划
    plan_d = plans_service.create_plan(
        settings, code=CODE_D, template="trend_breakout", params=PARAMS, names=NAMES
    )
    plans_service.confirm_entry(settings, plan_d["id"], entry_date=days[0], names=NAMES)
    report.generate(settings, days[5], deliver=False)

    # 2) 新鲜快照：A 持有中；B / C 待入场并产生两条入场提醒（每日上限 1：一条已推送、一条未推送）
    state["today"] = date.fromisoformat(days[21])
    state["now"] = datetime.fromisoformat(f"{days[21]}T13:00:00+00:00").astimezone(timezone.utc)
    plan_a = plans_service.create_plan(
        settings, code=CODE_A, template="trend_breakout", params=PARAMS, names=NAMES
    )
    plans_service.confirm_entry(settings, plan_a["id"], entry_date=days[21], names=NAMES)
    plans_service.create_plan(
        settings, code=CODE_B, template="trend_breakout", params=PARAMS, names=NAMES
    )
    plans_service.create_plan(
        settings, code=CODE_C, template="trend_breakout", params=PARAMS, names=NAMES
    )
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        notify_store.save_config(
            conn,
            {"ntfy_topic": "seed-topic", "daily_limit": 1, "limit_enabled": 1},
            timezone=settings.timezone,
        )
    finally:
        conn.close()
    holdings_service.receive_snapshot(
        settings,
        {
            "schemaVersion": 1,
            "snapshotId": "snap-seed-fresh",
            "generatedAt": f"{days[21]}T12:00:00Z",
            "dataRevision": 1,
            "holdings": [
                {
                    "accountId": "acc-1",
                    "accountName": "华泰证券",
                    "code": "600519",
                    "name": "贵州茅台",
                    "shares": 100,
                    "avgCost": 10.0,
                    "cycleCost": -1000.0,
                    "cycleStartDate": days[21],
                },
                {
                    "accountId": "acc-1",
                    "accountName": "华泰证券",
                    "code": "000001",
                    "name": "平安银行",
                    "shares": 200,
                    "avgCost": 10.0,
                    "cycleCost": -2000.0,
                    "cycleStartDate": days[0],
                },
            ],
            "unmapped": [],
        },
    )
    plan_eval.evaluate_day(settings, days[21], notifier=SeedNotifier())
    report.generate(settings, days[21], deliver=False)

    # 3) 陈旧快照：时间推进 9 天后再生成一份日报（最新收盘按 days[23]）
    state["today"] = date.fromisoformat(days[23])
    state["now"] = datetime.fromisoformat(
        f"{days[21]}T13:00:00+00:00"
    ).astimezone(timezone.utc) + timedelta(days=9)
    report.generate(settings, days[23], deliver=False)

    print(f"seeded {ROOT}")
    print(f"fresh={days[21]} unsynced={days[5]} stale={days[23]}")


if __name__ == "__main__":
    main()
