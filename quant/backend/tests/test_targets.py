# -*- coding: utf-8 -*-
"""目标持仓生成器（接缝 1，04 号票）：信号日锚定、硬过滤、过滤条件、并列 tie-break 与权重分配。

全部用合成小样本 DataFrame 手算断言，不读 Parquet、不连库。
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from app.backtest.strategy_config import StrategyConfigError
from app.backtest.targets import build_target_portfolio, resolve_signal_dates

DEFAULT_HARD_FILTER = {
    "enabled": True,
    "minAmount": 50_000_000,
    "minClose": 2,
    "minBars": 60,
    "excludeST": True,
}


def trade_dates(count: int, start: str = "2025-01-02") -> list[str]:
    day = date.fromisoformat(start)
    out: list[str] = []
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def growth_closes(growth: float, *, flat: int = 45, tail: int = 20) -> list[float]:
    """先横盘 flat 天再按固定日涨幅走 tail 天：20 日反转因子原始值 = (1+growth)^tail − 1。"""
    closes = [10.0] * flat
    price = 10.0
    for _ in range(tail):
        price *= 1.0 + growth
        closes.append(price)
    return closes


def stock_frame(
    code: str,
    closes: list[float],
    dates: list[str],
    *,
    amount=100_000_000.0,
    turn=1.0,
    pe=10.0,
    is_st=0,
    tradestatus=1,
) -> pd.DataFrame:
    count = len(closes)
    assert len(dates) == count, "dates 长度必须与 closes 一致"

    def column(value, default):
        if value is None:
            return [default] * count
        if isinstance(value, (list, tuple)):
            assert len(value) == count
            return list(value)
        return [value] * count

    amounts = column(amount, None)
    turns = column(turn, None)
    pes = column(pe, None)
    st_flags = column(is_st, None)
    statuses = column(tradestatus, None)

    rows = []
    for index, close in enumerate(closes):
        price = float(close)
        rows.append(
            {
                "date": dates[index],
                "code": code,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "preclose": float(closes[index - 1]) if index else price,
                "volume": 1000.0,
                "amount": float("nan") if amounts[index] is None else float(amounts[index]),
                "turn": float("nan") if turns[index] is None else float(turns[index]),
                "tradestatus": statuses[index],
                "isST": st_flags[index],
                "peTTM": float("nan") if pes[index] is None else float(pes[index]),
                "pbMRQ": 1.0,
                "psTTM": 1.0,
                "back_factor": 1.0,
                "adjClose": price,
            }
        )
    return pd.DataFrame(rows)


def concat_frames(frames: list[pd.DataFrame]) -> pd.DataFrame:
    return pd.concat(frames, ignore_index=True)


def strategy_config(
    *,
    factors: list[dict] | None = None,
    filters: list[dict] | None = None,
    universe: dict | None = None,
    rebalance: dict | None = None,
    portfolio: dict | None = None,
) -> dict:
    return {
        "schemaVersion": 1,
        "name": "测试策略",
        "universe": universe if universe is not None else {"type": "all", "hardFilter": dict(DEFAULT_HARD_FILTER)},
        "factors": factors
        if factors is not None
        else [{"id": "reversal_20", "weight": 1, "direction": -1, "params": {"window": 20}}],
        "filters": filters if filters is not None else [],
        "rebalance": rebalance if rebalance is not None else {"freq": "everyNDays", "n": 20},
        "portfolio": portfolio if portfolio is not None else {"topN": 5, "weightMethod": "equal", "maxWeight": None},
    }


def hard_filter(**overrides) -> dict:
    merged = dict(DEFAULT_HARD_FILTER)
    merged.update(overrides)
    return merged


# ---------------------------------------------------------------------------
# 调仓信号日锚定
# ---------------------------------------------------------------------------


def test_every_n_days_signal_anchors_first_trading_day_then_every_n_indices():
    dates = trade_dates(10)
    assert resolve_signal_dates(dates, {"freq": "everyNDays", "n": 3}) == [
        dates[0],
        dates[3],
        dates[6],
        dates[9],
    ]
    assert resolve_signal_dates(dates, {"freq": "everyNDays", "n": 20}) == [dates[0]]
    assert resolve_signal_dates(dates, {"freq": "everyNDays", "n": 1}) == dates

    dates25 = trade_dates(25)
    assert resolve_signal_dates(dates25, {"freq": "everyNDays", "n": 20}) == [dates25[0], dates25[20]]
    assert resolve_signal_dates([], {"freq": "everyNDays", "n": 20}) == []


def test_weekly_signal_takes_last_trading_day_of_each_iso_week_plus_first_day():
    dates = [
        "2025-01-06",  # 周一（D[0]）
        "2025-01-07",
        "2025-01-08",
        "2025-01-09",
        "2025-01-10",  # 周五，第 1 周最后交易日
        "2025-01-13",
        "2025-01-14",
        "2025-01-15",
        "2025-01-16",
        "2025-01-17",  # 周五，第 2 周最后交易日
    ]
    assert resolve_signal_dates(dates, {"freq": "weekly", "n": 20}) == [
        "2025-01-06",
        "2025-01-10",
        "2025-01-17",
    ]

    # D[0] 就是当周最后交易日（周五）：作为初始建仓信号且不重复
    starts_friday = ["2025-01-10", "2025-01-13", "2025-01-14"]
    assert resolve_signal_dates(starts_friday, {"freq": "weekly", "n": 20}) == [
        "2025-01-10",
        "2025-01-14",
    ]

    # 当周最后一个交易日是周四（周五无行情）：取周内最大日期，D[0] 仍为初始信号
    holiday_week = ["2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09"]
    assert resolve_signal_dates(holiday_week, {"freq": "weekly", "n": 20}) == [
        "2025-01-06",
        "2025-01-09",
    ]


def test_weekly_signal_first_day_same_week_when_range_starts_midweek():
    # D 从周三开始、到周五结束：周五是当周最后交易日，D[0]（周三）也要建仓
    dates = ["2025-01-08", "2025-01-09", "2025-01-10"]
    assert resolve_signal_dates(dates, {"freq": "weekly", "n": 20}) == [
        "2025-01-08",
        "2025-01-10",
    ]


def test_monthly_signal_takes_last_trading_day_of_each_month_plus_first_day():
    dates = ["2025-01-30", "2025-01-31", "2025-02-03", "2025-02-04", "2025-02-28", "2025-03-03"]
    assert resolve_signal_dates(dates, {"freq": "monthly", "n": 20}) == [
        "2025-01-30",
        "2025-01-31",
        "2025-02-28",
        "2025-03-03",
    ]
    # D[0] 恰为月末：不重复，仍为初始建仓信号
    assert resolve_signal_dates(["2025-01-31", "2025-02-03", "2025-02-04"], {"freq": "monthly", "n": 20}) == [
        "2025-01-31",
        "2025-02-04",
    ]


def test_resolve_signal_dates_validates_rebalance_params():
    dates = trade_dates(5)
    with pytest.raises(ValueError, match="rebalance.freq"):
        resolve_signal_dates(dates, {"freq": "daily", "n": 20})
    with pytest.raises(ValueError, match="rebalance.n"):
        resolve_signal_dates(dates, {"freq": "everyNDays", "n": 0})
    with pytest.raises(ValueError, match="rebalance.n"):
        resolve_signal_dates(dates, {"freq": "everyNDays", "n": 121})
    with pytest.raises(ValueError):
        resolve_signal_dates(["2025/01/02"], {"freq": "everyNDays", "n": 1})


# ---------------------------------------------------------------------------
# 目标范围与预热窗口
# ---------------------------------------------------------------------------


def test_targets_only_cover_requested_trading_dates_not_warmup():
    dates = trade_dates(65)
    frame = concat_frames(
        [
            stock_frame("sh.600001", growth_closes(-0.01), dates),
            stock_frame("sh.600002", growth_closes(0.01), dates),
        ]
    )
    target_range = dates[60:]

    targets = build_target_portfolio(
        frame,
        strategy_config(rebalance={"freq": "everyNDays", "n": 2}),
        trading_dates=target_range,
    )

    assert list(targets) == [target_range[0], target_range[2], target_range[4]]
    for day in targets:
        assert set(targets[day]) == {"sh.600001", "sh.600002"}
        assert sum(targets[day].values()) == pytest.approx(1.0)


def test_trading_dates_default_to_all_frame_dates_and_weekly_matches_resolver():
    dates = trade_dates(65)
    frame = concat_frames(
        [
            stock_frame("sh.600001", growth_closes(-0.01), dates),
            stock_frame("sh.600002", growth_closes(0.01), dates),
        ]
    )
    default_targets = build_target_portfolio(
        frame, strategy_config(rebalance={"freq": "everyNDays", "n": 20})
    )
    # 默认 D = frame 全部交易日；前三个信号日不足 60 根 K 线 → 目标为空仓
    assert list(default_targets) == [dates[0], dates[20], dates[40], dates[60]]
    assert default_targets[dates[0]] == {}
    assert default_targets[dates[20]] == {}
    assert default_targets[dates[40]] == {}
    assert set(default_targets[dates[60]]) == {"sh.600001", "sh.600002"}

    target_range = dates[55:]
    weekly = build_target_portfolio(
        frame,
        strategy_config(rebalance={"freq": "weekly", "n": 20}),
        trading_dates=target_range,
    )
    assert list(weekly) == resolve_signal_dates(target_range, {"freq": "weekly", "n": 20})


# ---------------------------------------------------------------------------
# 硬过滤（universe）
# ---------------------------------------------------------------------------


def test_suspension_is_excluded_even_when_hard_filter_disabled():
    dates = trade_dates(65)
    frame = concat_frames(
        [
            stock_frame("sh.600001", growth_closes(-0.02), dates),
            stock_frame("sh.600002", growth_closes(-0.01), dates),
            stock_frame("sh.600003", growth_closes(0.0), dates),
            stock_frame("sh.600004", growth_closes(0.01), dates, tradestatus=[1] * 64 + [0]),
        ]
    )
    config = strategy_config(universe={"type": "all", "hardFilter": hard_filter(enabled=False)})
    targets = build_target_portfolio(frame, config, trading_dates=[dates[-1]])

    assert set(targets[dates[-1]]) == {"sh.600001", "sh.600002", "sh.600003"}
    assert targets[dates[-1]]["sh.600001"] == pytest.approx(1 / 3)


def test_exclude_st_hard_filter_excludes_st_on_signal_day():
    dates = trade_dates(65)
    frame = concat_frames(
        [
            stock_frame("sh.600001", growth_closes(-0.01), dates),
            stock_frame("sh.600002", growth_closes(0.01), dates),
            stock_frame("sh.600003", growth_closes(0.02), dates, is_st=[0] * 64 + [1]),
        ]
    )
    targets = build_target_portfolio(frame, strategy_config(), trading_dates=[dates[-1]])
    assert set(targets[dates[-1]]) == {"sh.600001", "sh.600002"}

    # excludeST=False 时筛选前不再按 ST 剔除，但因子内核规定「当日 ST 因子值为空」，
    # 因此该标的仍不会入选（这是 spec §5 的统一口径，不是漏测开关）
    relaxed_config = strategy_config(universe={"type": "all", "hardFilter": hard_filter(excludeST=False)})
    relaxed = build_target_portfolio(frame, relaxed_config, trading_dates=[dates[-1]])
    assert set(relaxed[dates[-1]]) == {"sh.600001", "sh.600002"}


def test_min_amount_hard_filter_boundary_and_toggle():
    dates = trade_dates(65)
    frame = concat_frames(
        [
            stock_frame("sh.600001", growth_closes(-0.02), dates, amount=60_000_000.0),
            stock_frame("sh.600002", growth_closes(-0.01), dates, amount=50_000_000.0),  # 恰好等于阈值 → 保留
            stock_frame("sh.600003", growth_closes(0.0), dates, amount=49_999_999.0),  # 低于阈值 → 剔除
        ]
    )
    targets = build_target_portfolio(frame, strategy_config(), trading_dates=[dates[-1]])
    assert set(targets[dates[-1]]) == {"sh.600001", "sh.600002"}

    relaxed = build_target_portfolio(
        frame,
        strategy_config(universe={"type": "all", "hardFilter": hard_filter(enabled=False)}),
        trading_dates=[dates[-1]],
    )
    assert set(relaxed[dates[-1]]) == {"sh.600001", "sh.600002", "sh.600003"}


def test_min_close_hard_filter_boundary():
    dates = trade_dates(65)
    below = [2.0] * 45 + [2.0 * (0.999**i) for i in range(1, 21)]  # 末日收盘约 1.96 < 2
    frame = concat_frames(
        [
            stock_frame("sh.600001", [2.0] * 65, dates),  # 恰好等于 2 → 保留
            stock_frame("sh.600002", below, dates),  # 低于 2 → 剔除
            stock_frame("sh.600003", growth_closes(0.01), dates),
        ]
    )
    targets = build_target_portfolio(frame, strategy_config(), trading_dates=[dates[-1]])
    assert set(targets[dates[-1]]) == {"sh.600001", "sh.600003"}

    relaxed = build_target_portfolio(
        frame,
        strategy_config(universe={"type": "all", "hardFilter": hard_filter(minClose=1.5)}),
        trading_dates=[dates[-1]],
    )
    assert set(relaxed[dates[-1]]) == {"sh.600001", "sh.600002", "sh.600003"}


def test_min_bars_counts_available_history_rows_in_frame():
    dates = trade_dates(65)
    rows_60 = [10.0] * 40 + [10.0 * (1.005**i) for i in range(1, 21)]  # 60 根：因子有效
    rows_59 = [10.0] * 39 + [10.0 * (1.005**i) for i in range(1, 21)]  # 59 根：因子本身无得分
    frame = concat_frames(
        [
            stock_frame("sh.600001", growth_closes(-0.01), dates),
            stock_frame("sh.600002", rows_60, dates[-60:]),
            stock_frame("sh.600003", rows_59, dates[-59:]),
        ]
    )
    # minBars=60：60 根代码通过（59 根代码本来就没有因子得分）
    targets = build_target_portfolio(
        frame,
        strategy_config(universe={"type": "all", "hardFilter": hard_filter(minBars=60)}),
        trading_dates=[dates[-1]],
    )
    assert set(targets[dates[-1]]) == {"sh.600001", "sh.600002"}

    # minBars=61：60 根代码虽有合法因子得分，但被硬过滤剔除
    strict = build_target_portfolio(
        frame,
        strategy_config(universe={"type": "all", "hardFilter": hard_filter(minBars=61)}),
        trading_dates=[dates[-1]],
    )
    assert set(strict[dates[-1]]) == {"sh.600001"}

    # 关闭硬过滤后 minBars 不再生效，60 根代码重新入选
    relaxed = build_target_portfolio(
        frame,
        strategy_config(universe={"type": "all", "hardFilter": hard_filter(enabled=False, minBars=61)}),
        trading_dates=[dates[-1]],
    )
    assert set(relaxed[dates[-1]]) == {"sh.600001", "sh.600002"}


def test_watchlist_universe_restricts_candidates_to_passed_codes():
    dates = trade_dates(65)
    frame = concat_frames(
        [
            stock_frame("sh.600001", growth_closes(-0.02), dates),
            stock_frame("sh.600002", growth_closes(-0.01), dates),
            stock_frame("sh.600003", growth_closes(0.0), dates),
        ]
    )
    watchlist_config = strategy_config(universe={"type": "watchlist", "hardFilter": hard_filter()})

    targets = build_target_portfolio(
        frame,
        watchlist_config,
        trading_dates=[dates[-1]],
        watchlist=["sh.600001", "sh.600003"],
    )
    assert set(targets[dates[-1]]) == {"sh.600001", "sh.600003"}
    assert targets[dates[-1]]["sh.600001"] == pytest.approx(0.5)

    # 未传 watchlist：无候选 → 目标为空（当日清空仓位语义）
    empty = build_target_portfolio(frame, watchlist_config, trading_dates=[dates[-1]])
    assert empty[dates[-1]] == {}

    # universe.type="all" 时忽略传入的 watchlist
    all_targets = build_target_portfolio(
        frame, strategy_config(), trading_dates=[dates[-1]], watchlist=["sh.600001"]
    )
    assert set(all_targets[dates[-1]]) == {"sh.600001", "sh.600002", "sh.600003"}


# ---------------------------------------------------------------------------
# 过滤条件：AND 语义、5 种算子边界、行业字段拒绝
# ---------------------------------------------------------------------------

PE_VALUES = [9.9999, 10.0, 10.0001, 20.0, 20.0001]
PE_CODES = {f"sh.60000{index}": value for index, value in enumerate(PE_VALUES, start=1)}


def make_pe_frame() -> tuple[pd.DataFrame, str]:
    dates = trade_dates(65)
    frames = []
    for index, pe in enumerate(PE_VALUES):
        growth = -0.02 + index * 0.005
        frames.append(stock_frame(f"sh.60000{index + 1}", growth_closes(growth), dates, pe=pe))
    return concat_frames(frames), dates[-1]


@pytest.mark.parametrize(
    ("op", "value", "max_value", "expected"),
    [
        ("gt", 10.0, None, {"sh.600003", "sh.600004", "sh.600005"}),
        ("lt", 10.0, None, {"sh.600001"}),
        ("gte", 10.0, None, {"sh.600002", "sh.600003", "sh.600004", "sh.600005"}),
        ("lte", 10.0, None, {"sh.600001", "sh.600002"}),
        ("between", 10.0, 20.0, {"sh.600002", "sh.600003", "sh.600004"}),
        ("between", 10.00005, 20.00005, {"sh.600003", "sh.600004"}),
        ("between", 10.00005, 20.0002, {"sh.600003", "sh.600004", "sh.600005"}),
        ("gt", 20.0001, None, set()),
    ],
)
def test_filter_operator_boundaries(op, value, max_value, expected):
    frame, last_date = make_pe_frame()
    flt = {"field": "peTTM", "op": op, "value": value}
    if max_value is not None:
        flt["max"] = max_value
    targets = build_target_portfolio(
        frame, strategy_config(filters=[flt]), trading_dates=[last_date]
    )
    assert set(targets[last_date]) == expected
    if expected:
        assert sum(targets[last_date].values()) == pytest.approx(1.0, abs=1e-9)


def test_filters_are_combined_with_and():
    frame, last_date = make_pe_frame()
    turns = {"sh.600001": 5.0, "sh.600002": 4.0, "sh.600003": 3.0, "sh.600004": 2.0, "sh.600005": 1.0}
    frame["turn"] = frame["code"].map(turns)
    config = strategy_config(
        filters=[
            {"field": "peTTM", "op": "gte", "value": 10.0},
            {"field": "turn", "op": "lte", "value": 2.0},
        ]
    )
    targets = build_target_portfolio(frame, config, trading_dates=[last_date])
    assert set(targets[last_date]) == {"sh.600004", "sh.600005"}


def test_filter_value_nan_does_not_pass():
    frame, last_date = make_pe_frame()
    # peTTM 在信号日缺失的标的任何比较都不成立
    mask = (frame["code"] == "sh.600002") & (frame["date"] == last_date)
    frame.loc[mask, "peTTM"] = float("nan")
    config = strategy_config(filters=[{"field": "peTTM", "op": "gte", "value": 0}])
    targets = build_target_portfolio(frame, config, trading_dates=[last_date])
    assert "sh.600002" not in targets[last_date]
    assert set(targets[last_date]) == {"sh.600001", "sh.600003", "sh.600004", "sh.600005"}


def test_filter_on_precomputed_indicator_column():
    frame, last_date = make_pe_frame()
    ma20_by_code = {"sh.600001": 5.0, "sh.600002": 10.0, "sh.600003": 15.0, "sh.600004": 20.0, "sh.600005": 25.0}
    frame["ma20"] = frame["code"].map(ma20_by_code)
    config = strategy_config(filters=[{"field": "ma20", "op": "gte", "value": 15.0}])
    targets = build_target_portfolio(frame, config, trading_dates=[last_date])
    assert set(targets[last_date]) == {"sh.600003", "sh.600004", "sh.600005"}


def test_filter_field_missing_from_frame_or_non_numeric_is_rejected():
    frame, last_date = make_pe_frame()
    with pytest.raises(ValueError, match="ma20"):
        build_target_portfolio(
            frame,
            strategy_config(filters=[{"field": "ma20", "op": "gte", "value": 15.0}]),
            trading_dates=[last_date],
        )
    frame["ma20"] = "not-a-number"
    with pytest.raises(ValueError, match="ma20"):
        build_target_portfolio(
            frame,
            strategy_config(filters=[{"field": "ma20", "op": "gte", "value": 15.0}]),
            trading_dates=[last_date],
        )


@pytest.mark.parametrize("field", ["industryCode", "sw3", "行业", "sw1"])
def test_industry_filter_fields_are_rejected_before_generation(field):
    frame, last_date = make_pe_frame()
    with pytest.raises(StrategyConfigError, match="行业"):
        build_target_portfolio(
            frame,
            strategy_config(filters=[{"field": field, "op": "eq", "value": 1}]),
            trading_dates=[last_date],
        )


# ---------------------------------------------------------------------------
# Top N 与并列 tie-break
# ---------------------------------------------------------------------------


def test_top_n_truncates_by_composite_score_desc():
    dates = trade_dates(65)
    growths = [-0.03, -0.02, -0.01, 0.0, 0.01, 0.02, 0.03]
    frames = [
        stock_frame(f"sh.60000{index + 1}", growth_closes(growth), dates)
        for index, growth in enumerate(growths)
    ]
    frame = concat_frames(frames)
    targets = build_target_portfolio(
        frame,
        strategy_config(portfolio={"topN": 5, "weightMethod": "equal", "maxWeight": None}),
        trading_dates=[dates[-1]],
    )
    # 反转方向 −1：growth 越小得分越高 → 前 5 只为 600001~600005
    assert list(targets[dates[-1]]) == [
        "sh.600001",
        "sh.600002",
        "sh.600003",
        "sh.600004",
        "sh.600005",
    ]
    for weight in targets[dates[-1]].values():
        assert weight == pytest.approx(0.2)


def test_tie_break_uses_amount_mean_20_desc_then_code_asc():
    dates = trade_dates(65)
    top_closes = growth_closes(-0.02)  # 高分并列组（3 只）
    low_closes = growth_closes(0.02)  # 低分并列组（3 只，只取 2 只）
    frame = concat_frames(
        [
            stock_frame("sh.600011", top_closes, dates, amount=300_000_000.0),
            stock_frame("sh.600012", top_closes, dates, amount=300_000_000.0),
            stock_frame("sh.600013", top_closes, dates, amount=100_000_000.0),
            stock_frame("sh.600021", low_closes, dates, amount=500_000_000.0),
            stock_frame("sh.600022", low_closes, dates, amount=500_000_000.0),
            stock_frame("sh.600023", low_closes, dates, amount=100_000_000.0),
        ]
    )
    targets = build_target_portfolio(
        frame,
        strategy_config(portfolio={"topN": 5, "weightMethod": "equal", "maxWeight": None}),
        trading_dates=[dates[-1]],
    )
    weights = targets[dates[-1]]
    # 高分并列组内：成交额 3 亿 > 1 亿；同额按代码升序
    # 低分并列组争最后 2 个名额：成交额同为 5 亿的按代码升序（600021、600022），1 亿的 600023 落选
    assert list(weights) == ["sh.600011", "sh.600012", "sh.600013", "sh.600021", "sh.600022"]
    assert "sh.600023" not in weights
    for weight in weights.values():
        assert weight == pytest.approx(0.2)
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-9)


def test_factor_scores_are_computed_within_filtered_candidate_pool():
    """spec §5：先硬过滤与过滤条件筛出候选池，再在候选池内做缩尾/位次得分与加权合成 S。"""
    dates = trade_dates(65)
    frame = concat_frames(
        [
            # A 反转原始值最低（方向 −1 本应得分最高），但 peTTM 不满足过滤条件
            stock_frame("sh.600001", growth_closes(-0.03), dates, pe=100.0),
            stock_frame("sh.600002", growth_closes(-0.02), dates, pe=4.0),
            stock_frame("sh.600003", growth_closes(-0.01), dates, pe=4.0),
            stock_frame("sh.600004", growth_closes(0.0), dates, pe=4.0),
        ]
    )
    config = strategy_config(
        filters=[{"field": "peTTM", "op": "lte", "value": 5}],
        portfolio={"topN": 5, "weightMethod": "score", "maxWeight": None},
    )
    weights = build_target_portfolio(frame, config, trading_dates=[dates[-1]])[dates[-1]]

    # 候选池只剩 B/C/D：反转得分（方向 −1）为 [1, 0.5, 0]，平移 0.01 后按占比分配
    shifted = {"sh.600002": 1.01, "sh.600003": 0.51, "sh.600004": 0.01}
    total = sum(shifted.values())
    assert set(weights) == set(shifted)
    assert list(weights) == list(shifted)
    for code, value in shifted.items():
        assert weights[code] == pytest.approx(value / total, rel=1e-9)


def test_hard_filter_exclusion_reshapes_rank_scores_before_weighting():
    """硬过滤先于因子打分：被硬过滤剔除的标的不能占据位次或影响候选池的得分。"""
    dates = trade_dates(65)
    frame = concat_frames(
        [
            stock_frame("sh.600001", growth_closes(-0.03), dates, amount=10_000_000.0),
            stock_frame("sh.600002", growth_closes(-0.02), dates, amount=100_000_000.0),
            stock_frame("sh.600003", growth_closes(-0.01), dates, amount=100_000_000.0),
        ]
    )
    config = strategy_config(
        portfolio={"topN": 5, "weightMethod": "score", "maxWeight": None}
    )
    weights = build_target_portfolio(frame, config, trading_dates=[dates[-1]])[dates[-1]]

    shifted = {"sh.600002": 1.01, "sh.600003": 0.01}
    total = sum(shifted.values())
    assert list(weights) == list(shifted)
    for code, value in shifted.items():
        assert weights[code] == pytest.approx(value / total, rel=1e-9)


# ---------------------------------------------------------------------------
# 权重分配：equal / score / maxWeight 封顶与留现金
# ---------------------------------------------------------------------------


def test_equal_weights_are_uniform_and_sum_to_one():
    dates = trade_dates(65)
    frame = concat_frames(
        [
            stock_frame("sh.600001", growth_closes(-0.02), dates),
            stock_frame("sh.600002", growth_closes(-0.01), dates),
            stock_frame("sh.600003", growth_closes(0.0), dates),
        ]
    )
    weights = build_target_portfolio(frame, strategy_config(), trading_dates=[dates[-1]])[dates[-1]]
    assert set(weights) == {"sh.600001", "sh.600002", "sh.600003"}
    for weight in weights.values():
        assert weight == pytest.approx(1 / 3)
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-9)
    assert sum(weights.values()) <= 1.0 + 1e-9


def test_equal_weights_with_max_weight_all_capped_keeps_residual_cash():
    dates = trade_dates(65)
    frame = concat_frames(
        [
            stock_frame(f"sh.60000{index}", growth_closes(-0.02 + index * 0.01), dates)
            for index in range(1, 5)
        ]
    )
    capped = build_target_portfolio(
        frame,
        strategy_config(portfolio={"topN": 5, "weightMethod": "equal", "maxWeight": 0.2}),
        trading_dates=[dates[-1]],
    )[dates[-1]]
    assert set(capped) == {"sh.600001", "sh.600002", "sh.600003", "sh.600004"}
    for weight in capped.values():
        assert weight == pytest.approx(0.2)
    assert sum(capped.values()) == pytest.approx(0.8)
    assert sum(capped.values()) <= 1.0 + 1e-9

    # 上限不紧（0.25 = 1/4、0.3 > 1/4）→ 满仓等权
    for cap in (0.25, 0.3):
        loose = build_target_portfolio(
            frame,
            strategy_config(portfolio={"topN": 5, "weightMethod": "equal", "maxWeight": cap}),
            trading_dates=[dates[-1]],
        )[dates[-1]]
        for weight in loose.values():
            assert weight == pytest.approx(0.25)
        assert sum(loose.values()) == pytest.approx(1.0, abs=1e-9)


def _score_frame() -> tuple[pd.DataFrame, list[str]]:
    dates = trade_dates(65)
    growths = [0.0, 0.01, 0.02, 0.03]
    pes = [4.0, 3.0, 2.0, 1.0]
    frames = [
        stock_frame(f"sh.60000{index + 1}", growth_closes(growth), dates, pe=pe)
        for index, (growth, pe) in enumerate(zip(growths, pes))
    ]
    return concat_frames(frames), dates


def _score_config(max_weight: float | None = None) -> dict:
    return strategy_config(
        factors=[
            {"id": "reversal_20", "weight": 2, "direction": -1, "params": {"window": 20}},
            {"id": "ep", "weight": 1, "direction": 1},
        ],
        portfolio={"topN": 5, "weightMethod": "score", "maxWeight": max_weight},
    )


def test_score_weights_are_proportional_to_composite_scores_when_all_positive():
    frame, dates = _score_frame()
    weights = build_target_portfolio(frame, _score_config(), trading_dates=[dates[-1]])[dates[-1]]

    # 反转得分（方向 −1）[1, 2/3, 1/3, 0]；EP 得分（方向 +1）[0, 1/3, 2/3, 1]
    # 综合 S = (2×反转 + 1×EP)/3 = [2/3, 5/9, 4/9, 1/3]，全部为正 → 不平移
    scores = {"sh.600001": 2 / 3, "sh.600002": 5 / 9, "sh.600003": 4 / 9, "sh.600004": 1 / 3}
    total = sum(scores.values())
    assert list(weights) == list(scores)
    for code, score in scores.items():
        assert weights[code] == pytest.approx(score / total, rel=1e-9)
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-9)


def test_score_weights_shift_non_positive_min_to_0_01():
    dates = trade_dates(65)
    growths = [-0.02, -0.01, 0.0, 0.01]
    frame = concat_frames(
        [
            stock_frame(f"sh.60000{index + 1}", growth_closes(growth), dates)
            for index, growth in enumerate(growths)
        ]
    )
    config = strategy_config(
        portfolio={"topN": 5, "weightMethod": "score", "maxWeight": None}
    )
    weights = build_target_portfolio(frame, config, trading_dates=[dates[-1]])[dates[-1]]

    # 单因子反转方向 −1 → 综合 S = [1, 2/3, 1/3, 0]；含非正值 → 整体平移使最小值为 0.01
    shifted = {
        "sh.600001": 1.0 + 0.01,
        "sh.600002": 2 / 3 + 0.01,
        "sh.600003": 1 / 3 + 0.01,
        "sh.600004": 0.0 + 0.01,
    }
    total = sum(shifted.values())
    assert list(weights) == list(shifted)
    for code, value in shifted.items():
        assert weights[code] == pytest.approx(value / total, rel=1e-9)
    assert weights["sh.600004"] == pytest.approx(0.01 / total, rel=1e-9)
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-9)


def test_score_weights_apply_max_weight_cap_and_redistribute():
    frame, dates = _score_frame()
    weights = build_target_portfolio(frame, _score_config(max_weight=0.3), trading_dates=[dates[-1]])[
        dates[-1]
    ]
    # 原始占比 [1/3, 5/18, 2/9, 1/6]；600001 的 1/3 > 0.3 被封顶，剩余 0.7 按 5:4:3 分给其余三只
    assert weights["sh.600001"] == pytest.approx(0.3)
    assert weights["sh.600002"] == pytest.approx(0.7 * 5 / 12)
    assert weights["sh.600003"] == pytest.approx(0.7 * 4 / 12)
    assert weights["sh.600004"] == pytest.approx(0.7 * 3 / 12)
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-9)
    assert all(weight <= 0.3 + 1e-12 for weight in weights.values())


def test_score_weights_all_capped_sum_below_one_and_keep_cash_residual():
    frame, dates = _score_frame()
    weights = build_target_portfolio(frame, _score_config(max_weight=0.2), trading_dates=[dates[-1]])[
        dates[-1]
    ]
    assert set(weights) == {"sh.600001", "sh.600002", "sh.600003", "sh.600004"}
    for weight in weights.values():
        assert weight == pytest.approx(0.2)
    assert sum(weights.values()) == pytest.approx(0.8)
    assert sum(weights.values()) <= 1.0 + 1e-9


def test_output_is_deterministic_across_repeated_calls():
    frame, dates = _score_frame()
    config = _score_config(max_weight=0.3)
    first = build_target_portfolio(frame, config, trading_dates=[dates[-1]])
    second = build_target_portfolio(frame, config, trading_dates=[dates[-1]])
    assert first == second
    assert list(first[dates[-1]]) == list(second[dates[-1]])
    assert list(first) == list(second)


# ---------------------------------------------------------------------------
# 输入校验与按日期序列的 affordance
# ---------------------------------------------------------------------------


def test_invalid_config_or_frame_inputs_raise_clear_errors():
    frame, dates = _score_frame()
    bad_config = strategy_config(portfolio={"topN": 4, "weightMethod": "equal", "maxWeight": None})
    with pytest.raises(StrategyConfigError, match="topN"):
        build_target_portfolio(frame, bad_config, trading_dates=[dates[-1]])

    with pytest.raises(ValueError, match="amount"):
        build_target_portfolio(frame.drop(columns=["amount"]), _score_config(), trading_dates=[dates[-1]])

    duplicated = pd.concat([frame, frame.iloc[[-1]]], ignore_index=True)
    with pytest.raises(ValueError, match="重复"):
        build_target_portfolio(duplicated, _score_config(), trading_dates=[dates[-1]])

    with pytest.raises(ValueError, match="tradestatus"):
        build_target_portfolio(frame.drop(columns=["tradestatus"]), _score_config(), trading_dates=[dates[-1]])

    with pytest.raises(ValueError, match="close"):
        build_target_portfolio(frame.drop(columns=["close"]), _score_config(), trading_dates=[dates[-1]])
