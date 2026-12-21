# -*- coding: utf-8 -*-
"""网格离线回测（12 号票）：最高层服务入口 + 可手算的小 fixture 行情。

覆盖：建仓日近 60 日高低 / ATR(14) 格距 / 4–12 格 / 计划资金等分与 100 股整手、
区间内往返（买入 → 配对卖出 → 再买）、单边下跌下三种破网变体行为与推荐结论、
向上突破上沿清空并结束、参数扫描、报告表头与旧报告不覆盖。
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.services import backtest
from factories import write_market

START = "2026-01-05"
WARMUP_COUNT = 60
PLAN_CAPITAL = 100_000.0
# 暖机 60 日：high=10.5 / low=9.5 / close=10.0（建仓日 close=10.1）→
# 上下沿 10.5 / 9.5，TR 恒为 1.0 → ATR(14)=1.0；k=0.25 → 格距 0.25，5 档。
GRID_PARAMS = {
    "rangeWindow": 60,
    "atrMultiplier": 0.25,
    "minAtrPct": 1.5,
    "breakoutDropPct": 5.0,
}
LEVELS = [9.5, 9.75, 10.0, 10.25, 10.5]
SHARES = [2100, 2000, 2000, 1900, 1900]


def business_days(count: int, start: str = START) -> list[str]:
    day = date.fromisoformat(start)
    days: list[str] = []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += timedelta(days=1)
    return days


def market_row(
    code: str,
    trade_date: str,
    close: float,
    *,
    prev_close: float | None = None,
    open_px: float | None = None,
    high: float | None = None,
    low: float | None = None,
) -> dict:
    preclose = close if prev_close is None else prev_close
    open_value = close if open_px is None else open_px
    high_value = max(open_value, close) if high is None else high
    low_value = min(open_value, close) if low is None else low
    pct = (close - preclose) / preclose * 100 if preclose else 0.0
    return {
        "date": trade_date,
        "code": code,
        "open": open_value,
        "high": high_value,
        "low": low_value,
        "close": close,
        "preclose": preclose,
        "volume": 1000.0,
        "amount": 100_000_000.0,
        "adjustflag": 3,
        "turn": 1.0,
        "tradestatus": 1,
        "pctChg": pct,
        "peTTM": 10.0,
        "pbMRQ": 1.0,
        "psTTM": 1.0,
        "pcfNcfTTM": 1.0,
        "isST": 0,
        "back_factor": 1.0,
    }


def build_rows(
    code: str, scenario: list[dict]
) -> tuple[list[dict], list[str]]:
    """60 根建仓暖机 + 场景日；场景日字段：open_px / close / high / low。"""
    days = business_days(WARMUP_COUNT + len(scenario))
    rows: list[dict] = []
    previous: float | None = None
    for index, day in enumerate(days):
        if index < WARMUP_COUNT:
            close = 10.1 if index == WARMUP_COUNT - 1 else 10.0
            open_px, high, low = 10.0, 10.5, 9.5
        else:
            spec = scenario[index - WARMUP_COUNT]
            close = spec["close"]
            open_px = spec.get("open_px", close)
            high = spec.get("high", max(open_px, close))
            low = spec.get("low", min(open_px, close))
        rows.append(
            market_row(
                code,
                day,
                close,
                prev_close=previous if previous is not None else close,
                open_px=open_px,
                high=high,
                low=low,
            )
        )
        previous = close
    return rows, days


def setup_date() -> str:
    return business_days(WARMUP_COUNT)[-1]


def run_grid(local_settings, tmp_path, rows, **kwargs) -> dict:
    write_market(local_settings, rows)
    kwargs.setdefault("code", "sh.600000")
    kwargs.setdefault("setup_date", setup_date())
    kwargs.setdefault("params", GRID_PARAMS)
    kwargs.setdefault("plan_capital", PLAN_CAPITAL)
    kwargs.setdefault("scan", {})
    kwargs.setdefault("report_dir", tmp_path / "reports")
    kwargs.setdefault("report_date", "2026-12-21")
    return backtest.run_grid_backtest(local_settings, **kwargs)


def buy_details(price: float, shares: int, slippage: float = backtest.DEFAULT_SLIPPAGE) -> dict:
    fill = price * (1.0 + slippage)
    gross = shares * fill
    fee = gross * backtest.COMMISSION_RATE
    return {"fill": fill, "gross": gross, "fee": fee, "cost": gross + fee}


def sell_details(price: float, shares: int, slippage: float = backtest.DEFAULT_SLIPPAGE) -> dict:
    fill = price * (1.0 - slippage)
    gross = shares * fill
    fee = gross * backtest.SELL_FEE_RATE
    return {"fill": fill, "gross": gross, "fee": fee, "net": gross - fee}


def stock_result(result: dict, code: str = "sh.600000") -> dict:
    return result["stocks"][code]


def test_setup_levels_capital_and_round_trip_rebuy(local_settings, tmp_path):
    """区间内往返：L3 买入 → L4 配对卖出 → 回落再买 L3（并跨 L4）。"""
    scenario = [
        {"open_px": 10.0, "high": 10.05, "low": 9.85, "close": 9.9},   # 触 L3=10.0
        {"open_px": 10.0, "high": 10.0, "low": 9.95, "close": 10.0},   # 次日开盘买 L3
        {"open_px": 10.1, "high": 10.3, "low": 10.1, "close": 10.3},   # 触 L4=10.25 卖 L3
        {"open_px": 10.3, "high": 10.35, "low": 10.25, "close": 10.3}, # 次日开盘卖 L3
        {"open_px": 10.3, "high": 10.3, "low": 9.85, "close": 9.9},    # 回落到 L4/L3 待买
        {"open_px": 9.9, "high": 9.9, "low": 9.85, "close": 9.9},      # 次日开盘再买 L3（跨 L4）
    ]
    rows, days = build_rows("sh.600000", scenario)
    result = run_grid(local_settings, tmp_path, rows)
    item = stock_result(result)
    setup = item["setup"]

    assert item["status"] == "ok"
    assert setup["setupDate"] == days[59]
    assert setup["upper"] == pytest.approx(10.5)
    assert setup["lower"] == pytest.approx(9.5)
    assert setup["atr"] == pytest.approx(1.0)
    assert setup["step"] == pytest.approx(0.25)
    assert setup["levelCount"] == 5
    assert [level["price"] for level in setup["levels"]] == LEVELS
    assert [level["shares"] for level in setup["levels"]] == SHARES
    assert setup["perLevelBudget"] == pytest.approx(20_000.0)
    assert setup["firstBuyLevel"] == 3
    assert setup["firstBuyPrice"] == pytest.approx(10.0)

    shares3, shares4 = SHARES[2], SHARES[3]
    buy3 = buy_details(10.0, shares3)
    sell3 = sell_details(10.3, shares3)
    buy3_again = buy_details(9.9, shares3)
    buy4_again = buy_details(9.9, shares4)

    cash_after_buy = PLAN_CAPITAL - buy3["cost"]
    cash_after_sell = cash_after_buy + sell3["net"]
    cash_end = cash_after_sell - buy3_again["cost"] - buy4_again["cost"]

    variant = item["variants"]["stop_add"]
    daily = variant["daily"]
    assert [row["date"] for row in daily] == days[59:66]
    expected_equity = [
        PLAN_CAPITAL,
        PLAN_CAPITAL,
        cash_after_buy + shares3 * 10.0,
        cash_after_buy + shares3 * 10.3,
        cash_after_sell,
        cash_after_sell,
        cash_end + (shares3 + shares4) * 9.9,
    ]
    for row, expected in zip(daily, expected_equity):
        assert row["equity"] == pytest.approx(expected, abs=1e-6)

    trades = variant["trades"]
    assert len(trades) == 1
    trade = trades[0]
    assert trade["level"] == 3
    assert trade["shares"] == shares3
    assert trade["buyDate"] == days[61]
    assert trade["sellDate"] == days[63]
    assert trade["exitReason"] == "paired_sell"
    assert trade["pnl"] == pytest.approx(sell3["net"] - buy3["cost"], abs=1e-9)
    assert trade["return"] == pytest.approx(
        (sell3["net"] - buy3["cost"]) / buy3["cost"], abs=1e-12
    )

    metrics = variant["metrics"]
    assert metrics["tradeCount"] == 1
    assert metrics["winRate"] == pytest.approx(1.0)
    assert metrics["openLots"] == 2
    assert metrics["finalEquity"] == pytest.approx(expected_equity[-1], abs=1e-6)
    assert metrics["totalReturn"] == pytest.approx(
        expected_equity[-1] / PLAN_CAPITAL - 1.0, abs=1e-9
    )
    assert metrics["averageCapitalOccupation"] > 0
    assert daily[-1]["holdings"] == 2  # L3 再买 + 跨档 L4 再买

    comparison = item["comparison"]
    assert [row["variant"] for row in comparison] == list(backtest.GRID_VARIANTS)
    assert all(
        row["totalReturn"] == pytest.approx(metrics["totalReturn"]) for row in comparison
    )
    recommended = item["recommended"]
    assert recommended["variant"] == "stop_add"
    assert "指标一致" in recommended["rationale"]


def test_one_way_decline_three_breakdown_variants_and_recommendation(
    local_settings, tmp_path
):
    """单边下跌破下沿：三种破网变体同口径行为不同，推荐清仓止损。"""
    scenario = [
        {"open_px": 10.0, "high": 10.05, "low": 9.85, "close": 9.9},
        {"open_px": 10.0, "high": 10.0, "low": 9.85, "close": 10.0},  # 买 L3
        {"open_px": 9.9, "high": 9.95, "low": 9.35, "close": 9.4},    # 收盘 < 下沿 9.5
        {"open_px": 9.4, "high": 9.4, "low": 8.95, "close": 9.0},     # 再跌超 5% -> 9.025
        {"open_px": 9.0, "high": 9.0, "low": 8.4, "close": 8.5},
        {"open_px": 8.5, "high": 8.5, "low": 8.1, "close": 8.2},
    ]
    rows, days = build_rows("sh.600000", scenario)
    result = run_grid(local_settings, tmp_path, rows)
    item = stock_result(result)
    shares3 = SHARES[2]
    buy3 = buy_details(10.0, shares3)
    cash_after_buy = PLAN_CAPITAL - buy3["cost"]

    clear_on_break = item["variants"]["clear_on_break"]
    stop_add_clear = item["variants"]["stop_and_clear"]
    stop_add = item["variants"]["stop_add"]

    # clear_on_break：次日开盘（D63）按 9.4 清仓并结束
    sell_break = sell_details(9.4, shares3)
    cash_clear_on_break = cash_after_buy + sell_break["net"]
    assert clear_on_break["metrics"]["terminalReason"] == "breakout"
    assert clear_on_break["metrics"]["ended"] is True
    assert clear_on_break["metrics"]["terminalDate"] == days[63]
    assert clear_on_break["metrics"]["openLots"] == 0
    assert clear_on_break["metrics"]["tradeCount"] == 1
    assert clear_on_break["metrics"]["winRate"] == pytest.approx(0.0)
    assert clear_on_break["trades"][0]["sellDate"] == days[63]
    assert clear_on_break["trades"][0]["sellPrice"] == pytest.approx(
        sell_break["fill"], abs=1e-12
    )
    assert clear_on_break["trades"][0]["exitReason"] == "breakout_clear"
    break_daily = clear_on_break["daily"]
    assert break_daily[3]["equity"] == pytest.approx(cash_after_buy + shares3 * 9.4)  # D62
    assert break_daily[4]["equity"] == pytest.approx(cash_clear_on_break, abs=1e-6)   # D63
    assert break_daily[5]["equity"] == pytest.approx(cash_clear_on_break, abs=1e-6)
    assert break_daily[6]["equity"] == pytest.approx(cash_clear_on_break, abs=1e-6)

    # stop_add_clear_drop：D63 收盘 9.0 <= 9.5×0.95=9.025 触发清仓，D64 开盘 9.0 卖出
    sell_drop = sell_details(9.0, shares3)
    cash_stop_add_clear = cash_after_buy + sell_drop["net"]
    assert stop_add_clear["metrics"]["terminalReason"] == "breakout"
    assert stop_add_clear["metrics"]["terminalDate"] == days[64]
    assert stop_add_clear["metrics"]["openLots"] == 0
    assert stop_add_clear["metrics"]["tradeCount"] == 1
    assert stop_add_clear["metrics"]["winRate"] == pytest.approx(0.0)
    assert stop_add_clear["trades"][0]["sellDate"] == days[64]
    assert stop_add_clear["trades"][0]["sellPrice"] == pytest.approx(
        sell_drop["fill"], abs=1e-12
    )
    drop_daily = stop_add_clear["daily"]
    assert drop_daily[3]["equity"] == pytest.approx(cash_after_buy + shares3 * 9.4)
    assert drop_daily[4]["equity"] == pytest.approx(cash_after_buy + shares3 * 9.0)
    assert drop_daily[5]["equity"] == pytest.approx(cash_stop_add_clear, abs=1e-6)
    assert drop_daily[6]["equity"] == pytest.approx(cash_stop_add_clear, abs=1e-6)

    # stop_add：只停手不加仓，持仓保留到样本末，市值按 8.2 计
    assert stop_add["metrics"]["terminalReason"] == "open"
    assert stop_add["metrics"]["ended"] is False
    assert stop_add["metrics"]["openLots"] == 1
    assert stop_add["metrics"]["tradeCount"] == 0
    assert stop_add["metrics"]["winRate"] is None
    stop_daily = stop_add["daily"]
    assert stop_daily[4]["equity"] == pytest.approx(cash_after_buy + shares3 * 9.0)
    assert stop_daily[5]["equity"] == pytest.approx(cash_after_buy + shares3 * 8.5)
    assert stop_daily[6]["equity"] == pytest.approx(cash_after_buy + shares3 * 8.2)
    # 破下沿当天不产生新的买入（L2 未成交）
    assert stop_add["abandoned"] == {
        "limitUp": 0,
        "suspended": 0,
        "missing": 0,
        "noCash": 0,
    }

    assert cash_clear_on_break > cash_stop_add_clear > cash_after_buy + shares3 * 8.2
    ordering = {
        row["variant"]: row for row in item["comparison"]
    }
    assert abs(ordering["clear_on_break"]["maxDrawdown"]) < abs(
        ordering["stop_and_clear"]["maxDrawdown"]
    ) < abs(ordering["stop_add"]["maxDrawdown"])
    assert ordering["clear_on_break"]["tradeCount"] == 1
    assert ordering["clear_on_break"]["averageCapitalOccupation"] >= 0
    recommended = item["recommended"]
    assert recommended["variant"] == "clear_on_break"
    assert "总收益" in recommended["rationale"]
    assert "破下沿清仓" in recommended["rationale"]


def test_upward_breakout_clears_at_upper_and_ends(local_settings, tmp_path):
    """收盘突破上沿：清掉剩余持仓并结束，后续回落不再产生买入。"""
    scenario = [
        {"open_px": 10.0, "high": 10.05, "low": 9.85, "close": 9.9},
        {"open_px": 10.0, "high": 10.0, "low": 9.95, "close": 10.0},   # 买 L3
        {"open_px": 10.1, "high": 10.65, "low": 10.1, "close": 10.6},  # 收盘 > 上沿 10.5
        {"open_px": 10.6, "high": 10.65, "low": 10.55, "close": 10.6}, # 次日开盘清仓
        {"open_px": 10.5, "high": 10.5, "low": 10.0, "close": 10.0},   # 结束后回落不重买
        {"open_px": 10.0, "high": 10.0, "low": 9.9, "close": 9.9},
    ]
    rows, days = build_rows("sh.600000", scenario)
    result = run_grid(local_settings, tmp_path, rows)
    item = stock_result(result)
    shares3 = SHARES[2]
    buy3 = buy_details(10.0, shares3)
    sell3 = sell_details(10.6, shares3)
    cash_after_buy = PLAN_CAPITAL - buy3["cost"]
    cash_final = cash_after_buy + sell3["net"]

    for variant_name in backtest.GRID_VARIANTS:
        variant = item["variants"][variant_name]
        metrics = variant["metrics"]
        assert metrics["terminalReason"] == "completed"
        assert metrics["ended"] is True
        assert metrics["terminalDate"] == days[63]
        assert metrics["openLots"] == 0
        assert metrics["tradeCount"] == 1
        assert metrics["winRate"] == pytest.approx(1.0)
        assert metrics["finalEquity"] == pytest.approx(cash_final, abs=1e-6)
        assert variant["trades"][0]["exitReason"] == "upper_clear"
        daily = variant["daily"]
        assert daily[3]["equity"] == pytest.approx(cash_after_buy + shares3 * 10.6)
        assert daily[4]["equity"] == pytest.approx(cash_final, abs=1e-6)
        assert daily[5]["equity"] == pytest.approx(cash_final, abs=1e-6)
        assert daily[6]["equity"] == pytest.approx(cash_final, abs=1e-6)
        assert daily[6]["holdings"] == 0

    assert item["recommended"]["variant"] == "stop_add"
    assert "指标一致" in item["recommended"]["rationale"]


def test_parameter_scan_report_header_and_no_overwrite(local_settings, tmp_path):
    scenario = [
        {"open_px": 10.0, "high": 10.05, "low": 9.85, "close": 9.9},
        {"open_px": 10.0, "high": 10.0, "low": 9.85, "close": 10.0},
        {"open_px": 9.9, "high": 9.95, "low": 9.35, "close": 9.4},
        {"open_px": 9.4, "high": 9.4, "low": 8.95, "close": 9.0},
        {"open_px": 9.0, "high": 9.0, "low": 8.4, "close": 8.5},
        {"open_px": 8.5, "high": 8.5, "low": 8.1, "close": 8.2},
    ]
    rows, days = build_rows("sh.600000", scenario)
    scan = {
        "atrMultiplier": [0.25, 0.5],
        "minAtrPct": [1.5, 50.0],
    }
    result = run_grid(local_settings, tmp_path, rows, scan=scan)
    item = stock_result(result)
    scan_rows = item["scan"]
    assert [(row["parameter"], row["value"]) for row in scan_rows] == [
        ("atrMultiplier", 0.25),
        ("atrMultiplier", 0.5),
        ("minAtrPct", 1.5),
        ("minAtrPct", 50.0),
    ]
    assert [row["status"] for row in scan_rows] == ["ok", "rejected", "ok", "rejected"]
    assert scan_rows[0]["levelCount"] == 5
    assert scan_rows[0]["variant"] == item["recommended"]["variant"]
    assert scan_rows[1]["levelCount"] == 3
    assert scan_rows[1]["rejectionReason"] and "格数 3 少于下限 4 格" in scan_rows[1]["rejectionReason"]
    assert "ATR(14)/收盘" in scan_rows[3]["rejectionReason"]
    assert scan_rows[0]["tradeCount"] == 1
    assert scan_rows[1]["tradeCount"] == 0

    sensitivity = item["slippageSensitivity"]
    assert [row["slippage"] for row in sensitivity] == [0.0, 0.0005, 0.001]
    assert sensitivity[0]["totalReturn"] >= sensitivity[-1]["totalReturn"]
    assert all(row["tradeCount"] == 1 for row in sensitivity)

    report_dir = tmp_path / "reports"
    report_path = result["reportPath"]
    assert report_path.endswith("2026-12-21-grid-backtest.md")
    text = open(report_path, encoding="utf-8").read()
    for expected in (
        "数据截至日",
        days[-1],
        "样本区间",
        days[59],
        "佣金",
        "印花税",
        "滑点",
        "成交口径",
        "样本数与门槛判定",
        "不展示胜率",
        "## 一、网格档位与参数",
        "## 二、破网变体对比",
        "## 三、网格参数扫描",
        "## 四、滑点敏感性",
        "推荐默认变体",
        "破下沿清仓",
        "atrMultiplier",
        "minAtrPct",
        "50.0",
    ):
        assert expected in text

    again = run_grid(local_settings, tmp_path, rows, scan=scan)
    assert again["reportPath"] != report_path
    assert again["reportPath"].endswith("2026-12-21-grid-backtest-2.md")
    assert open(report_path, encoding="utf-8").read() == text
    # 不落数据库表
    assert not (local_settings.meta_dir / "meta.db").exists()


def test_plan_capital_below_one_lot_is_rejected(local_settings, tmp_path):
    scenario = [
        {"open_px": 10.0, "high": 10.05, "low": 9.85, "close": 9.9},
        {"open_px": 10.0, "high": 10.0, "low": 9.95, "close": 10.0},
    ]
    rows, _ = build_rows("sh.600000", scenario)
    result = run_grid(local_settings, tmp_path, rows, plan_capital=500.0)
    item = stock_result(result)
    assert item["status"] == "rejected"
    assert "每格资金不足以买入一手" in item["rejectionReason"]
    assert item["recommended"] is None
    for variant in item["variants"].values():
        metrics = variant["metrics"]
        assert metrics["tradeCount"] == 0
        assert metrics["totalReturn"] == pytest.approx(0.0)
    text = open(result["reportPath"], encoding="utf-8").read()
    assert "建仓拒绝原因" in text
