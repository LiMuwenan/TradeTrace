# -*- coding: utf-8 -*-
"""波段离线回测（11 号票）：最高层服务入口 + 极小 fixture 行情。

覆盖：T 日信号 / T+1 开盘成交、涨停买不进放弃、跌停与停牌卖不出顺延、
后复权判定与不复权撮合、费用与滑点手算、样本门槛分类、80/20 划分、
参数扫描、组合级持仓上限与固定排序、报告头部与旧报告不覆盖。
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.services import backtest
from factories import write_market

START = "2026-01-05"

TREND_PARAMS = {
    "breakoutWindow": 10,
    "volumeWindow": 5,
    "minVolumeRatio": 1.0,
    "trendMaWindow": 20,
    "maSlopeLookback": 1,
    "maSlopeFlatPct": 0.0,
    "deviationMaWindow": 20,
    "maxDeviationPct": 10.0,
    "timeStopDays": 5,
    "trailingType": "ma_break",
    "trailingMaWindow": 20,
    "chandelierAtrMult": 2.5,
    "trailingDrawdownPct": 8.0,
}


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
    volume: float = 1000.0,
    amount: float = 100_000_000.0,
    tradestatus: int = 1,
    is_st: int = 0,
    back_factor: float = 1.0,
    pct_chg: float | None = None,
) -> dict:
    preclose = close if prev_close is None else prev_close
    open_value = close if open_px is None else open_px
    high_value = max(open_value, close) if high is None else high
    low_value = min(open_value, close) if low is None else low
    pct = (
        (close - preclose) / preclose * 100
        if preclose and pct_chg is None
        else (0.0 if pct_chg is None else pct_chg)
    )
    return {
        "date": trade_date,
        "code": code,
        "open": open_value,
        "high": high_value,
        "low": low_value,
        "close": close,
        "preclose": preclose,
        "volume": volume,
        "amount": amount,
        "adjustflag": 3,
        "turn": 1.0,
        "tradestatus": tradestatus,
        "pctChg": pct,
        "peTTM": 10.0,
        "pbMRQ": 1.0,
        "psTTM": 1.0,
        "pcfNcfTTM": 1.0,
        "isST": is_st,
        "back_factor": back_factor,
    }


def trend_rows(
    code: str,
    *,
    count: int = 26,
    start: str = START,
    overrides: dict[int, dict] | None = None,
) -> list[dict]:
    """22 根均线暖机 + idx21 放量突破（10.5）的基准序列，可按日覆盖字段。"""
    overrides = overrides or {}
    days = business_days(count, start)
    rows: list[dict] = []
    previous: float | None = None
    for index, day in enumerate(days):
        if index <= 20:
            spec = {"close": 10.0, "open_px": 10.0, "high": 10.05, "low": 9.95, "volume": 1000.0}
        elif index == 21:
            spec = {"close": 10.5, "open_px": 10.0, "high": 10.55, "low": 9.95, "volume": 2000.0}
        elif index == 22:
            spec = {"close": 10.7, "open_px": 10.6, "high": 10.75, "low": 10.55, "volume": 1000.0}
        else:
            spec = {"close": 10.7, "open_px": 10.7, "high": 10.75, "low": 10.65, "volume": 1000.0}
        spec.update(overrides.get(index, {}))
        kwargs = {
            "prev_close": spec.pop("prev_close", previous),
            "open_px": spec.pop("open_px", None),
            "high": spec.pop("high", None),
            "low": spec.pop("low", None),
            "volume": spec.pop("volume", 1000.0),
            "amount": spec.pop("amount", 100_000_000.0),
            "tradestatus": spec.pop("tradestatus", 1),
            "is_st": spec.pop("is_st", 0),
            "back_factor": spec.pop("back_factor", 1.0),
            "pct_chg": spec.pop("pct_chg", None),
        }
        close = spec.pop("close")
        assert not spec, spec
        row = market_row(code, day, close, **kwargs)
        rows.append(row)
        previous = close
    return rows


def pullback_rows(code: str, count: int = 26) -> list[dict]:
    days = business_days(count)
    rows: list[dict] = []
    previous: float | None = None
    for index, day in enumerate(days):
        if index <= 20:
            close = round(10.0 + 0.1 * index, 2)
            rows.append(
                market_row(
                    code,
                    day,
                    close,
                    prev_close=previous,
                    open_px=close,
                    high=close + 0.05,
                    low=close - 0.05,
                )
            )
            previous = close
        elif index == 21:
            rows.append(
                market_row(
                    code,
                    day,
                    12.2,
                    prev_close=previous,
                    open_px=11.6,
                    high=12.3,
                    low=11.5,
                )
            )
            previous = 12.2
        elif index == 22:
            rows.append(
                market_row(
                    code,
                    day,
                    12.3,
                    prev_close=previous,
                    open_px=12.25,
                    high=12.35,
                    low=12.2,
                )
            )
            previous = 12.3
        else:
            rows.append(
                market_row(
                    code,
                    day,
                    12.3,
                    prev_close=previous,
                    open_px=12.3,
                    high=12.3,
                    low=12.3,
                )
            )
            previous = 12.3
    return rows


def oversold_rows(code: str, count: int = 26) -> list[dict]:
    days = business_days(count)
    rows: list[dict] = []
    previous: float | None = None
    path = {16: 11.5, 17: 11.0, 18: 10.5, 19: 10.0}
    for index, day in enumerate(days):
        if index <= 15:
            close = 12.0
            rows.append(
                market_row(
                    code,
                    day,
                    close,
                    prev_close=previous,
                    open_px=close,
                    high=close + 0.2,
                    low=close - 0.2,
                )
            )
            previous = close
        elif index in path:
            close = path[index]
            rows.append(
                market_row(
                    code,
                    day,
                    close,
                    prev_close=previous,
                    open_px=close,
                    high=close + 0.2,
                    low=close - 0.2,
                )
            )
            previous = close
        elif index == 20:
            rows.append(
                market_row(
                    code,
                    day,
                    10.3,
                    prev_close=previous,
                    open_px=9.7,
                    high=10.5,
                    low=9.6,
                )
            )
            previous = 10.3
        else:
            close = 10.4
            rows.append(
                market_row(
                    code,
                    day,
                    close,
                    prev_close=previous,
                    open_px=close,
                    high=close,
                    low=close,
                )
            )
            previous = close
    return rows


def run_backtest(local_settings, tmp_path, **kwargs):
    """测试统一走最高层服务入口；默认不跑参数扫描、报告写进 tmp。"""
    kwargs.setdefault("templates", ["trend_breakout"])
    kwargs.setdefault("params", {"trend_breakout": TREND_PARAMS})
    kwargs.setdefault("scan", {})
    kwargs.setdefault("report_dir", tmp_path / "reports")
    kwargs.setdefault("report_date", "2026-12-21")
    return backtest.run_swing_backtest(local_settings, **kwargs)


def template_result(result: dict, template_id: str = "trend_breakout") -> dict:
    return result["templates"][template_id]


def test_t_plus_one_open_uses_adjusted_signal_and_raw_fill(local_settings, tmp_path):
    """除权日因子变化：后复权判定出新高于 T，T+1 用不复权开盘撮合、后复权算收益。"""
    days = business_days(26)
    rows: list[dict] = []
    for index, day in enumerate(days):
        if index <= 20:
            rows.append(market_row("sh.600000", day, 10.0, prev_close=10.0, volume=1000.0))
        elif index == 21:
            # 除权日：raw 5.25 < 前 raw 最高 10，但 adjClose=10.5 创前 10 日后复权新高
            rows.append(
                market_row(
                    "sh.600000",
                    day,
                    5.25,
                    prev_close=5.0,
                    open_px=5.0,
                    high=5.3,
                    low=4.95,
                    volume=2000.0,
                    back_factor=2.0,
                    pct_chg=5.0,
                )
            )
        elif index == 22:
            rows.append(
                market_row(
                    "sh.600000",
                    day,
                    5.4,
                    prev_close=5.25,
                    open_px=5.3,
                    high=5.45,
                    low=5.25,
                    back_factor=2.0,
                    pct_chg=0.95,
                )
            )
        else:
            rows.append(
                market_row(
                    "sh.600000",
                    day,
                    5.4,
                    prev_close=5.4,
                    open_px=5.4,
                    high=5.45,
                    low=5.35,
                    back_factor=2.0,
                    pct_chg=0.0,
                )
            )
    write_market(local_settings, rows)

    result = run_backtest(local_settings, tmp_path)
    event = template_result(result)["eventStudy"]

    assert event["signalCount"] == 1
    assert event["entries"] == 1
    assert event["abandoned"] == {"limitUp": 0, "suspended": 0, "missing": 0}
    # T+1 开盘 adjOpen = 5.3 × 2 = 10.6；T+1 收盘 adjClose = 5.4 × 2 = 10.8
    assert event["forward"]["1"]["count"] == 1
    assert event["forward"]["1"]["mean"] == pytest.approx(10.8 / 10.6 - 1.0, abs=1e-9)
    assert event["forward"]["3"]["mean"] == pytest.approx(10.8 / 10.6 - 1.0, abs=1e-9)


def test_limit_up_is_abandoned_while_growth_board_can_enter(local_settings, tmp_path):
    """主板/ST 涨停开盘放弃信号；创业板 20% 限幅下同为 +10% 不算触板。"""
    days = business_days(26)
    rows: list[dict] = []
    # 主板 10%：open = 10.5 × 1.10 = 11.55，触板放弃
    rows += trend_rows(
        "sh.600000",
        overrides={
            22: {
                "open_px": 11.55,
                "close": 11.55,
                "high": 11.55,
                "low": 11.55,
                "pct_chg": 10.0,
            }
        },
    )
    # ST 5%：open = 10.5 × 1.05 = 11.025，触板放弃
    rows += trend_rows(
        "sh.600001",
        overrides={
            22: {
                "open_px": 11.025,
                "close": 11.025,
                "high": 11.025,
                "low": 11.025,
                "is_st": 1,
                "pct_chg": 5.0,
            }
        },
    )
    # 创业板 20%：+10% 离 20% 限幅还远，正常入场
    rows += trend_rows(
        "sz.300001",
        overrides={
            22: {
                "open_px": 11.55,
                "close": 11.7,
                "high": 11.75,
                "low": 11.5,
                "pct_chg": 10.0,
            }
        },
    )
    write_market(local_settings, rows)

    result = run_backtest(local_settings, tmp_path)
    event = template_result(result)["eventStudy"]

    assert event["signalCount"] == 3
    assert event["abandoned"]["limitUp"] == 2
    assert event["entries"] == 1
    assert all(trade["code"] == "sz.300001" for trade in event["trades"])


def test_limit_down_and_suspension_postpone_sell_to_next_tradable_open(
    local_settings, tmp_path
):
    days = business_days(26)
    rows: list[dict] = []
    # 两只票 idx21 信号，idx22 开盘 10.6、收盘 9.9 跌破初始止损 10.0 → idx23 计划卖出
    rows += trend_rows(
        "sh.600000",
        overrides={
            22: {
                "open_px": 10.6,
                "close": 9.9,
                "high": 10.65,
                "low": 9.85,
                "pct_chg": (9.9 - 10.5) / 10.5 * 100,
            },
            23: {
                "open_px": 8.91,
                "close": 8.91,
                "high": 8.91,
                "low": 8.91,
                "prev_close": 9.9,
                "pct_chg": -10.0,
            },
            24: {
                "open_px": 9.0,
                "close": 9.0,
                "high": 9.05,
                "low": 8.95,
                "prev_close": 8.91,
                "pct_chg": (9.0 - 8.91) / 8.91 * 100,
            },
        },
    )
    rows += trend_rows(
        "sh.600001",
        overrides={
            22: {
                "open_px": 10.6,
                "close": 9.9,
                "high": 10.65,
                "low": 9.85,
                "pct_chg": (9.9 - 10.5) / 10.5 * 100,
            },
            23: {
                "open_px": 8.91,
                "close": 8.91,
                "high": 8.91,
                "low": 8.91,
                "prev_close": 9.9,
                "tradestatus": 0,
                "pct_chg": -10.0,
            },
            24: {
                "open_px": 9.0,
                "close": 9.0,
                "high": 9.05,
                "low": 8.95,
                "prev_close": 8.91,
                "pct_chg": (9.0 - 8.91) / 8.91 * 100,
            },
        },
    )
    write_market(local_settings, rows)

    result = run_backtest(local_settings, tmp_path)
    trades = {
        trade["code"]: trade
        for trade in template_result(result)["eventStudy"]["trades"]
    }

    assert set(trades) == {"sh.600000", "sh.600001"}
    for trade in trades.values():
        assert trade["entryDate"] == days[22]
        assert trade["exitSignalDate"] == days[22]
        assert trade["exitDate"] == days[24]
        assert trade["holdingDays"] == 2
        assert trade["entryRef"] == pytest.approx(10.6)
        assert trade["exitRef"] == pytest.approx(9.0)
        assert "initial_stop" in trade["reasons"]


def test_fees_slippage_and_sensitivity_are_hand_computable(local_settings, tmp_path):
    params = dict(TREND_PARAMS, timeStopDays=1)
    rows = trend_rows(
        "sh.600000",
        overrides={
            22: {
                "open_px": 10.6,
                "close": 10.45,
                "high": 10.65,
                "low": 10.4,
                "pct_chg": (10.45 - 10.5) / 10.5 * 100,
            },
            23: {
                "open_px": 10.45,
                "close": 10.5,
                "high": 10.55,
                "low": 10.4,
                "pct_chg": (10.5 - 10.45) / 10.45 * 100,
            },
            24: {
                "open_px": 10.5,
                "close": 10.5,
                "high": 10.55,
                "low": 10.45,
                "pct_chg": 0.0,
            },
        },
    )
    write_market(local_settings, rows)

    result = run_backtest(
        local_settings,
        tmp_path,
        params={"trend_breakout": params},
        slippage=backtest.DEFAULT_SLIPPAGE,
    )
    item = template_result(result)
    event = item["eventStudy"]
    trade = event["trades"][0]
    default_stats = event["ruleExits"]["ma_break"]

    assert trade["entryDate"] == business_days(26)[22]
    assert trade["exitSignalDate"] == business_days(26)[23]
    assert trade["exitDate"] == business_days(26)[24]
    assert trade["holdingDays"] == 2
    assert trade["reasons"] == ["time_stop"]
    assert trade["risk"] == pytest.approx(10.6 - 10.0)
    assert default_stats["count"] == 1
    assert default_stats["winRate"] is None  # < 30 笔不展示胜率
    assert default_stats["sampleLabel"] == backtest.classify_sample(1)

    def expected(slippage: float) -> tuple[float, float]:
        entry_cost = 10.6 * (1 + slippage) * (1 + backtest.COMMISSION_RATE)
        exit_net = 10.5 * (1 - slippage) * (1 - backtest.SELL_FEE_RATE)
        return exit_net / entry_cost - 1.0, (exit_net - entry_cost) / 0.6

    expected_return, expected_r = expected(backtest.DEFAULT_SLIPPAGE)
    assert default_stats["meanReturn"] == pytest.approx(expected_return, abs=1e-12)
    assert default_stats["expectancyR"] == pytest.approx(expected_r, abs=1e-12)
    assert trade["netReturn"] == pytest.approx(expected_return, abs=1e-12)

    sensitivity = {
        row["slippage"]: row for row in default_stats["slippageSensitivity"]
    }
    assert set(sensitivity) == {0.0, 0.0005, 0.001}
    for slippage, row in sensitivity.items():
        net_return, r_multiple = expected(slippage)
        assert row["meanReturn"] == pytest.approx(net_return, abs=1e-12)
        assert row["expectancyR"] == pytest.approx(r_multiple, abs=1e-12)

    report_text = open(result["reportPath"], encoding="utf-8").read()
    assert "佣金" in report_text and "印花税" in report_text and "滑点" in report_text
    assert "0% / 0.05% / 0.1%" in report_text


def test_forward_window_with_suspension_is_missing_not_filled(local_settings, tmp_path):
    rows = trend_rows(
        "sh.600000",
        overrides={23: {"tradestatus": 0}},
    )
    write_market(local_settings, rows)

    result = run_backtest(local_settings, tmp_path)
    forward = template_result(result)["eventStudy"]["forward"]

    assert forward["1"]["count"] == 1
    assert forward["3"]["count"] == 0
    assert forward["3"]["mean"] is None
    assert forward["5"]["count"] == 0


@pytest.mark.parametrize(
    ("stock_count", "expected_label", "has_win_rate"),
    [
        (3, backtest.classify_sample(3), False),
        (35, backtest.classify_sample(35), True),
        (105, backtest.classify_sample(105), True),
    ],
)
def test_sample_threshold_classification(
    local_settings, tmp_path, stock_count, expected_label, has_win_rate
):
    params = dict(TREND_PARAMS, timeStopDays=1)
    rows: list[dict] = []
    for index in range(stock_count):
        rows += trend_rows(f"sh.{600000 + index:06d}")
    write_market(local_settings, rows)

    result = run_backtest(
        local_settings,
        tmp_path,
        params={"trend_breakout": params},
    )
    item = template_result(result)
    stats = item["eventStudy"]["ruleExits"]["ma_break"]

    assert stats["count"] == stock_count
    assert stats["sampleLabel"] == expected_label
    assert item["threshold"]["label"] == expected_label
    assert (stats["winRate"] is not None) is has_win_rate
    if stock_count < 30:
        assert "不展示胜率" in expected_label
    elif stock_count < 100:
        assert expected_label == "初步观察"
    else:
        assert expected_label == "可下结论"


def test_eighty_twenty_split_assigns_trades_and_verdict_structure(
    local_settings, tmp_path
):
    params = dict(TREND_PARAMS, timeStopDays=1)
    rows = trend_rows(
        "sh.600000",
        count=45,
        overrides={
            37: {
                "close": 11.0,
                "open_px": 10.8,
                "high": 11.05,
                "low": 10.75,
                "volume": 2000.0,
                "pct_chg": (11.0 - 10.7) / 10.7 * 100,
            },
            38: {
                "open_px": 11.05,
                "close": 11.0,
                "high": 11.1,
                "low": 10.95,
                "prev_close": 11.0,
                "pct_chg": (11.0 - 11.0) / 11.0 * 100,
            },
            39: {
                "open_px": 11.0,
                "close": 11.0,
                "high": 11.05,
                "low": 10.95,
                "prev_close": 11.0,
                "pct_chg": 0.0,
            },
            40: {
                "open_px": 11.0,
                "close": 11.0,
                "high": 11.05,
                "low": 10.95,
                "prev_close": 11.0,
                "pct_chg": 0.0,
            },
        },
    )
    write_market(local_settings, rows)

    result = run_backtest(
        local_settings,
        tmp_path,
        params={"trend_breakout": params},
    )
    days = business_days(45)
    sample = result["sample"]

    assert sample["tradingDays"] == 45
    assert sample["inSampleEnd"] == days[35]
    assert sample["outOfSampleStart"] == days[36]
    stats = template_result(result)["eventStudy"]["ruleExits"]["ma_break"]
    assert stats["count"] == 2
    assert stats["inSample"]["count"] == 1
    assert stats["outOfSample"]["count"] == 1
    assert stats["inSample"]["count"] + stats["outOfSample"]["count"] == stats["count"]

    verdict = template_result(result)["verdict"]
    assert set(verdict["checks"]) == {"sample", "expectancy", "benchmark"}
    assert verdict["passed"] is False
    assert "sample" in verdict["reasons"]  # 2 笔远不足 100 笔


def test_parameter_scan_reports_variants(local_settings, tmp_path):
    params = dict(TREND_PARAMS, timeStopDays=1)
    write_market(local_settings, trend_rows("sh.600000"))

    result = run_backtest(
        local_settings,
        tmp_path,
        params={"trend_breakout": params},
        scan={"trend_breakout": {"minVolumeRatio": [1.0, 2.5]}},
    )
    rows = template_result(result)["scan"]

    assert [(row["parameter"], row["value"]) for row in rows] == [
        ("minVolumeRatio", 1.0),
        ("minVolumeRatio", 2.5),
    ]
    # 信号日量比 = 2000 / 1000 = 2.0：下限 1.0 保留，下限 2.5 筛掉
    assert rows[0]["validTrades"] == 1
    assert rows[1]["validTrades"] == 0
    report_text = open(result["reportPath"], encoding="utf-8").read()
    assert "## 二、参数扫描" in report_text
    assert "minVolumeRatio" in report_text


def test_portfolio_max_positions_and_fixed_signal_order(local_settings, tmp_path):
    params = dict(TREND_PARAMS, timeStopDays=1)
    rows: list[dict] = []
    # 信号日成交额从低到高：满仓 5 只时最低成交额 sh.600001 被丢弃
    for index in range(6):
        code = f"sh.{600001 + index:06d}"
        rows += trend_rows(
            code,
            overrides={
                21: {"amount": 100_000_000.0 + index * 10_000_000.0},
            },
        )
    write_market(local_settings, rows)

    result = run_backtest(
        local_settings,
        tmp_path,
        params={"trend_breakout": params},
        max_positions=5,
    )
    portfolio = template_result(result)["portfolio"]
    metrics = portfolio["metrics"]
    trade_codes = {trade["code"] for trade in portfolio["trades"]}

    assert trade_codes == {f"sh.{600002 + index:06d}" for index in range(5)}
    assert "sh.600001" not in trade_codes
    assert portfolio["discarded"]["full"] == 1
    assert metrics["tradeCount"] == 5
    distribution = {row["positions"]: row for row in metrics["holdingsDistribution"]}
    assert distribution[5]["days"] >= 1
    assert distribution[0]["days"] + sum(
        row["days"] for positions, row in distribution.items() if positions > 0
    ) == metrics["days"]
    assert metrics["cashRatio"] == pytest.approx(
        distribution[0]["days"] / metrics["days"]
    )


def test_ma_pullback_and_oversold_templates_run_event_study(local_settings, tmp_path):
    rows = pullback_rows("sh.600000") + oversold_rows("sh.600001")
    write_market(local_settings, rows)
    params = {
        "ma_pullback": {
            "pullbackMaWindow": 5,
            "trendMaWindow": 20,
            "maSlopeLookback": 1,
            "maSlopeFlatPct": 0.0,
            "deviationMaWindow": 5,
            "maxDeviationPct": 10.0,
            "timeStopDays": 1,
            "trailingType": "ma_break",
            "trailingMaWindow": 10,
        },
        "oversold_rebound": {
            "oversoldWindow": 10,
            "oversoldThreshold": 10.0,
            "atrStopMult": 2.0,
            "deviationMaWindow": 5,
            "maxDeviationPct": 10.0,
            "timeStopDays": 1,
            "trailingType": "ma_break",
            "trailingMaWindow": 10,
        },
    }
    result = run_backtest(
        local_settings,
        tmp_path,
        templates=["ma_pullback", "oversold_rebound"],
        params=params,
    )

    pullback = template_result(result, "ma_pullback")["eventStudy"]
    oversold = template_result(result, "oversold_rebound")["eventStudy"]
    assert pullback["signalCount"] == 1
    assert pullback["entries"] == 1
    assert pullback["ruleExits"]["ma_break"]["count"] == 1
    assert pullback["trades"][0]["code"] == "sh.600000"
    assert oversold["signalCount"] == 1
    assert oversold["entries"] == 1
    assert oversold["ruleExits"]["ma_break"]["count"] == 1
    assert oversold["trades"][0]["code"] == "sh.600001"


def test_report_header_fields_and_old_report_not_overwritten(local_settings, tmp_path):
    write_market(local_settings, trend_rows("sh.600000"))
    report_dir = tmp_path / "reports"
    kwargs = {
        "templates": ["trend_breakout"],
        "params": {"trend_breakout": dict(TREND_PARAMS, timeStopDays=1)},
        "scan": {"trend_breakout": {"minVolumeRatio": [1.0]}},
        "report_dir": report_dir,
        "report_date": "2026-12-21",
    }
    first = backtest.run_swing_backtest(local_settings, **kwargs)
    first_path = first["reportPath"]
    first_text = open(first_path, encoding="utf-8").read()

    second = backtest.run_swing_backtest(local_settings, **kwargs)
    second_path = second["reportPath"]

    assert first_path != second_path
    assert first_path.endswith("2026-12-21-swing-backtest.md")
    assert second_path.endswith("2026-12-21-swing-backtest-2.md")
    assert open(first_path, encoding="utf-8").read() == first_text

    data_as_of = business_days(26)[-1]
    for expected in (
        "数据截至日",
        data_as_of,
        "样本区间",
        START,
        "佣金",
        "印花税",
        "滑点",
        "成交口径",
        "样本数与门槛判定",
        "不展示胜率",
        "## 一、事件研究",
        "## 二、参数扫描",
        "## 三、组合级回测",
        "## 四、通过判定",
        "趋势突破",
    ):
        assert expected in first_text
    # 不落数据库表
    assert not (local_settings.meta_dir / "meta.db").exists()
