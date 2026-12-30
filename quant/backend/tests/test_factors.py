# -*- coding: utf-8 -*-
"""因子内核（接缝 1）：16 个因子的公式、股票池与窗口规则、横截面预处理与得分合成。

全部用合成小样本手算断言：输入 DataFrame → 输出原始因子值 / 0~1 位次得分 / 综合得分 S。
缺失一律为空（NaN / None），绝不填 0；因子计算不剔除涨跌停。
"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from app.backtest import factors


def trade_dates(count: int, start: str = "2025-01-02") -> list[str]:
    """生成 count 个连续工作日日期（仅作为交易日序列，不接真实日历）。"""
    day = date.fromisoformat(start)
    dates: list[str] = []
    while len(dates) < count:
        if day.weekday() < 5:
            dates.append(day.isoformat())
        day += timedelta(days=1)
    return dates


def _num(value) -> float:
    if value is None:
        return float("nan")
    return float(value)


def _column(value, count: int) -> list:
    if isinstance(value, (list, tuple)):
        assert len(value) == count, f"列长度 {len(value)} 与行情根数 {count} 不一致"
        return list(value)
    return [value] * count


def make_frame(
    closes: list[float],
    *,
    code: str = "sh.600000",
    dates: list[str] | None = None,
    back_factor=1.0,
    highs: list[float] | None = None,
    lows: list[float] | None = None,
    volumes=1000.0,
    amounts=100_000_000.0,
    turns=1.0,
    tradestatus=1,
    is_st=0,
    pe=10.0,
    pb=1.0,
    ps=1.0,
    precloses: list[float] | None = None,
    with_adj_close: bool = True,
) -> pd.DataFrame:
    """构造单只标的日线行情 DataFrame（默认 60+ 根、全字段齐备、复权因子 1）。"""
    count = len(closes)
    if dates is None:
        dates = trade_dates(count)
    closes_arr = [float(value) for value in closes]
    if precloses is None:
        precloses = [closes_arr[0]] + closes_arr[:-1]
    if highs is None:
        highs = closes_arr
    if lows is None:
        lows = closes_arr

    columns = {
        "high": _column(highs, count),
        "low": _column(lows, count),
        "volume": _column(volumes, count),
        "amount": _column(amounts, count),
        "turn": _column(turns, count),
        "tradestatus": _column(tradestatus, count),
        "isST": _column(is_st, count),
        "peTTM": _column(pe, count),
        "pbMRQ": _column(pb, count),
        "psTTM": _column(ps, count),
        "back_factor": _column(back_factor, count),
    }
    rows = []
    for index in range(count):
        close = closes_arr[index]
        bf = _num(columns["back_factor"][index])
        row = {
            "date": dates[index],
            "code": code,
            "open": close,
            "high": _num(columns["high"][index]),
            "low": _num(columns["low"][index]),
            "close": close,
            "preclose": _num(precloses[index]),
            "volume": _num(columns["volume"][index]),
            "amount": _num(columns["amount"][index]),
            "turn": _num(columns["turn"][index]),
            "tradestatus": _num(columns["tradestatus"][index]),
            "isST": _num(columns["isST"][index]),
            "peTTM": _num(columns["peTTM"][index]),
            "pbMRQ": _num(columns["pbMRQ"][index]),
            "psTTM": _num(columns["psTTM"][index]),
            "back_factor": bf,
        }
        if with_adj_close:
            row["adjClose"] = close * bf
        rows.append(row)
    return pd.DataFrame(rows)


def last_value(frame: pd.DataFrame, factor_id: str, params: dict | None = None) -> float:
    result = factors.compute_factor_values(frame, [factor_id], params=params)
    return float(result[factor_id].iloc[-1])


# ---------------------------------------------------------------------------
# 因子注册表
# ---------------------------------------------------------------------------


def test_registry_contains_all_16_factors_with_metadata():
    expected = {
        "reversal_20": (-1, "base"),
        "momentum_60": (1, "base"),
        "volatility_20": (-1, "base"),
        "turnover_mean_20": (-1, "base"),
        "amount_mean_20": (-1, "base"),
        "float_mktcap": (-1, "base"),
        "ep": (1, "base"),
        "bp": (1, "base"),
        "sp": (1, "base"),
        "boll_pct_b": (0, "derived_indicator"),
        "boll_bandwidth": (0, "derived_indicator"),
        "rsi_14": (0, "derived_indicator"),
        "macd_hist_ratio": (0, "derived_indicator"),
        "kdj_k": (0, "derived_indicator"),
        "ma_pos": (0, "derived_indicator"),
        "range_pos_60": (0, "derived_indicator"),
    }
    assert set(factors.FACTOR_REGISTRY) == set(expected)
    assert set(factors.FACTOR_IDS) == set(expected)
    for factor_id, (direction, subtype) in expected.items():
        spec = factors.FACTOR_REGISTRY[factor_id]
        assert spec["id"] == factor_id
        assert spec["type"] == "factor"
        assert spec["subtype"] == subtype
        assert spec["direction"] == direction
        assert isinstance(spec["name"], str) and spec["name"]
        assert isinstance(spec["lookback"], int) and spec["lookback"] >= 1
        assert isinstance(spec["params"], dict)


def test_registry_declares_default_window_schema_and_lookback():
    assert factors.resolve_factor_params("reversal_20") == {"window": 20}
    assert factors.resolve_factor_params("momentum_60") == {"window": 60}
    assert factors.resolve_factor_params("volatility_20") == {"window": 20}
    assert factors.resolve_factor_params("turnover_mean_20") == {"window": 20}
    assert factors.resolve_factor_params("amount_mean_20") == {"window": 20}
    assert factors.resolve_factor_params("float_mktcap") == {}
    assert factors.resolve_factor_params("ep") == {}
    assert factors.resolve_factor_params("bp") == {}
    assert factors.resolve_factor_params("sp") == {}
    assert factors.resolve_factor_params("boll_pct_b") == {"window": 20, "width": 2.0}
    assert factors.resolve_factor_params("boll_bandwidth") == {"window": 20, "width": 2.0}
    assert factors.resolve_factor_params("rsi_14") == {"window": 14}
    assert factors.resolve_factor_params("macd_hist_ratio") == {"fast": 12, "slow": 26, "signal": 9}
    assert factors.resolve_factor_params("kdj_k") == {"window": 9, "k_period": 3, "d_period": 3}
    assert factors.resolve_factor_params("ma_pos") == {"window": 20}
    assert factors.resolve_factor_params("range_pos_60") == {"window": 60}

    for factor_id in ("reversal_20", "momentum_60", "rsi_14", "range_pos_60", "boll_pct_b"):
        schema = factors.FACTOR_REGISTRY[factor_id]["params"]["window"]
        assert schema["min"] <= schema["default"] <= schema["max"]
    # 收益类要拿到 t−w 的复权价；RSI 要 n 个涨跌幅；MACD 暖机 slow+signal−1 根
    assert factors.FACTOR_REGISTRY["reversal_20"]["lookback"] == 21
    assert factors.FACTOR_REGISTRY["momentum_60"]["lookback"] == 61
    assert factors.FACTOR_REGISTRY["volatility_20"]["lookback"] == 21
    assert factors.FACTOR_REGISTRY["rsi_14"]["lookback"] == 15
    assert factors.FACTOR_REGISTRY["macd_hist_ratio"]["lookback"] == 35
    assert factors.FACTOR_REGISTRY["range_pos_60"]["lookback"] == 60


def test_resolve_factor_params_validates_unknown_factor_param_and_range():
    assert factors.resolve_factor_params("reversal_20", {"window": 10}) == {"window": 10}
    assert factors.resolve_factor_params("macd_hist_ratio", {"fast": 5, "slow": 10}) == {
        "fast": 5,
        "slow": 10,
        "signal": 9,
    }
    with pytest.raises(ValueError):
        factors.resolve_factor_params("no_such_factor")
    with pytest.raises(ValueError):
        factors.resolve_factor_params("reversal_20", {"window": 0})
    with pytest.raises(ValueError):
        factors.resolve_factor_params("reversal_20", {"unknown": 1})
    with pytest.raises(ValueError):
        factors.resolve_factor_params("ep", {"window": 5})
    with pytest.raises(ValueError):
        factors.resolve_factor_params("macd_hist_ratio", {"fast": 30, "slow": 26})


# ---------------------------------------------------------------------------
# 收益类因子：reversal_20 / momentum_60 / volatility_20
# ---------------------------------------------------------------------------


def test_reversal_and_momentum_use_adj_close_over_window():
    frame = make_frame([float(value) for value in range(1, 81)])
    result = factors.compute_factor_values(frame, ["reversal_20", "momentum_60"])

    # 下标 79：80 / 60 − 1；动量 80 / 20 − 1
    assert result["reversal_20"].iloc[79] == pytest.approx(80 / 60 - 1, rel=1e-9)
    assert result["momentum_60"].iloc[79] == pytest.approx(80 / 20 - 1, rel=1e-9)
    # 下标 60：61 / 41 − 1；61 / 1 − 1
    assert result["reversal_20"].iloc[60] == pytest.approx(61 / 41 - 1, rel=1e-9)
    assert result["momentum_60"].iloc[60] == pytest.approx(61.0 - 1, rel=1e-9)


def test_window_params_override_defaults():
    frame = make_frame([float(value) for value in range(1, 66)])
    result = factors.compute_factor_values(frame, ["reversal_20"], params={"reversal_20": {"window": 5}})
    assert result["reversal_20"].iloc[-1] == pytest.approx(65 / 60 - 1, rel=1e-9)


def test_volatility_uses_sample_std_of_valid_daily_returns():
    closes = [10.0] * 40
    for index in range(20):
        rate = 0.01 if index % 2 == 0 else -0.01
        closes.append(closes[-1] * (1 + rate))
    frame = make_frame(closes)  # 60 根，最后 20 个交易日收益交替 +1% / −1%

    expected = 0.01 * (20 / 19) ** 0.5  # 样本标准差 ddof=1（总体标准差会是 0.01）
    assert last_value(frame, "volatility_20") == pytest.approx(expected, rel=1e-6)


def test_volatility_requires_15_valid_returns_in_window():
    closes = [10.0 + 0.1 * (index % 7) for index in range(65)]
    frame = make_frame(closes)
    frame.loc[frame.index[50:56], "tradestatus"] = 0  # 窗口内 6 天停牌 → 只剩 14 个有效收益
    short = factors.compute_factor_values(frame, ["volatility_20"])
    assert pd.isna(short["volatility_20"].iloc[64])

    frame.loc[frame.index[50:55], "tradestatus"] = 1  # 剩 5 天停牌 → 15 个有效收益
    ok = factors.compute_factor_values(frame, ["volatility_20"])
    assert np.isfinite(ok["volatility_20"].iloc[64])


# ---------------------------------------------------------------------------
# 换手 / 成交额 / 流通市值 / 估值类因子
# ---------------------------------------------------------------------------


def test_turnover_and_amount_means_count_only_valid_days():
    count = 65
    turns = [1.0] * 45 + [2.0] * 15 + [None] * 5
    amounts = [1e8] * 45 + [3e8] * 15 + [None] * 5
    frame = make_frame([10.0] * count, turns=turns, amounts=amounts)
    result = factors.compute_factor_values(frame, ["turnover_mean_20", "amount_mean_20"])
    assert result["turnover_mean_20"].iloc[-1] == pytest.approx(2.0)
    assert result["amount_mean_20"].iloc[-1] == pytest.approx(3e8)

    short_turns = [1.0] * 45 + [2.0] * 14 + [None] * 6  # 有效日只剩 14 个
    short = factors.compute_factor_values(make_frame([10.0] * count, turns=short_turns), ["turnover_mean_20"])
    assert pd.isna(short["turnover_mean_20"].iloc[-1])


def test_float_mktcap_and_valuation_reciprocals():
    frame = make_frame([10.0] * 61, volumes=2000.0, turns=2.0, pe=20.0, pb=2.0, ps=4.0)
    result = factors.compute_factor_values(frame, ["float_mktcap", "ep", "bp", "sp"])
    last = result.iloc[-1]
    assert last["float_mktcap"] == pytest.approx(1_000_000.0)
    assert last["ep"] == pytest.approx(0.05)
    assert last["bp"] == pytest.approx(0.5)
    assert last["sp"] == pytest.approx(0.25)


def test_zero_turn_and_non_positive_valuation_are_null_not_zero():
    count = 70
    turns = [2.0] * count
    turns[65] = 0.0
    turns[66] = None
    pe = [20.0] * count
    pe[65], pe[66], pe[67] = -5.0, 0.0, None
    pb = [2.0] * count
    pb[65], pb[66], pb[67] = -1.0, 0.0, None
    ps = [4.0] * count
    ps[65], ps[66], ps[67] = -2.0, 0.0, None
    frame = make_frame([10.0] * count, volumes=2000.0, turns=turns, pe=pe, pb=pb, ps=ps)
    result = factors.compute_factor_values(frame, ["float_mktcap", "ep", "bp", "sp"])

    assert pd.isna(result["float_mktcap"].iloc[65])  # turn=0
    assert pd.isna(result["float_mktcap"].iloc[66])  # turn 缺失
    assert result["float_mktcap"].iloc[67] == pytest.approx(1_000_000.0)
    for factor_id in ("ep", "bp", "sp"):
        assert pd.isna(result[factor_id].iloc[65])
        assert pd.isna(result[factor_id].iloc[66])
        assert pd.isna(result[factor_id].iloc[67])
    assert result["ep"].iloc[68] == pytest.approx(0.05)
    assert result["bp"].iloc[68] == pytest.approx(0.5)
    assert result["sp"].iloc[68] == pytest.approx(0.25)


# ---------------------------------------------------------------------------
# 指标衍生因子
# ---------------------------------------------------------------------------


def test_boll_pct_b_and_bandwidth_use_population_std_boll():
    frame = make_frame([10.0] * 50 + [float(value) for value in range(1, 21)])
    result = factors.compute_factor_values(frame, ["boll_pct_b", "boll_bandwidth"])
    last = result.iloc[-1]
    # 窗口 1..20：mid=10.5，总体标准差 sqrt(33.25)，upper/lower = 10.5 ± 2σ
    assert last["boll_pct_b"] == pytest.approx(0.9118772355, abs=1e-6)
    assert last["boll_bandwidth"] == pytest.approx(2.1966785895, abs=1e-6)


def test_boll_factors_return_null_when_denominator_is_zero():
    flat = make_frame([10.0] * 70)
    result = factors.compute_factor_values(flat, ["boll_pct_b", "boll_bandwidth"])
    assert pd.isna(result["boll_pct_b"].iloc[-1])  # upper − lower = 0 → 空
    assert result["boll_bandwidth"].iloc[-1] == pytest.approx(0.0)  # 真实带宽 0

    zero_mid = make_frame([0.0] * 70)
    zero_result = factors.compute_factor_values(zero_mid, ["boll_pct_b", "boll_bandwidth"])
    assert pd.isna(zero_result["boll_pct_b"].iloc[-1])
    assert pd.isna(zero_result["boll_bandwidth"].iloc[-1])  # mid = 0 → 空


def test_rsi_14_matches_wilder_smoothing():
    closes = [10.0] * 60 + [11.0, 10.0, 11.0, 10.0, 11.0]
    frame = make_frame(closes)
    result = factors.compute_factor_values(frame, ["rsi_14"], params={"rsi_14": {"window": 2}})
    assert result["rsi_14"].iloc[-1] == pytest.approx(67.7419354839, abs=1e-6)


def test_rsi_14_is_100_on_pure_uptrend_and_50_on_flat():
    rising = make_frame([10.0 + 0.1 * index for index in range(70)])
    assert last_value(rising, "rsi_14") == pytest.approx(100.0)
    flat = make_frame([10.0] * 70)
    assert last_value(flat, "rsi_14") == pytest.approx(50.0)


def test_macd_hist_ratio_uses_adj_close_macd_divided_by_raw_close():
    frame = make_frame([10.0] * 40 + [20.0] * 40, back_factor=2.0)
    # adjClose = 2 × close = [20]×40 + [40]×40；MACD(12,26,9) 柱 ÷ 原始 close(20)
    result = factors.compute_factor_values(frame, ["macd_hist_ratio"])
    assert result["macd_hist_ratio"].iloc[-1] == pytest.approx(-0.0372240402, abs=1e-6)
    assert np.isfinite(result["macd_hist_ratio"].iloc[59])  # 暖机 34 根后已有值


def test_kdj_k_matches_recursive_k_from_initial_50():
    highs = [11.0] * 60 + [12.0] * 3
    lows = [9.0] * 60 + [10.0] * 3
    closes = [10.0] * 60 + [12.0] * 3
    frame = make_frame(closes, highs=highs, lows=lows)
    result = factors.compute_factor_values(
        frame,
        ["kdj_k"],
        params={"kdj_k": {"window": 3, "k_period": 3, "d_period": 3}},
    )
    # 前 60 根 RSV=50 → K=50；最后 3 根 RSV=100 → K 依次 66.6667 / 77.7778 / 85.1852
    assert result["kdj_k"].iloc[-1] == pytest.approx(85.1851851852, abs=1e-6)


def test_ma_pos_divides_adj_close_by_rolling_mean():
    closes = [10.0] * 45 + [15.0] * 19 + [18.0]
    frame = make_frame(closes)
    # 窗口 20 = 19×15 + 18 → MA = 15.15
    assert last_value(frame, "ma_pos") == pytest.approx(18 / 15.15 - 1, rel=1e-9)


def test_range_pos_60_uses_adjusted_high_low_over_window():
    closes = [10.0] * 10 + [10.0 + index for index in range(60)]
    highs = [close + 1 for close in closes]
    lows = [close - 1 for close in closes]
    frame = make_frame(closes, highs=highs, lows=lows)
    # 窗口内 minLow=9，maxHigh=70，adjClose=69 → (69 − 9) / (70 − 9)
    assert last_value(frame, "range_pos_60") == pytest.approx(60 / 61, rel=1e-9)

    # 复权因子整体缩放：adjHigh / adjLow / adjClose 同比例 → 结果不变
    scaled = make_frame(closes, highs=highs, lows=lows, back_factor=3.0)
    assert last_value(scaled, "range_pos_60") == pytest.approx(60 / 61, rel=1e-9)


def test_range_pos_60_is_null_when_range_is_zero():
    flat = make_frame([10.0] * 70)
    assert pd.isna(last_value(flat, "range_pos_60"))


# ---------------------------------------------------------------------------
# 股票池、窗口与缺失规则
# ---------------------------------------------------------------------------


def test_suspended_or_st_day_has_no_factor_values():
    closes = [10.0 + 0.1 * index for index in range(70)]

    suspended = make_frame(closes)
    suspended.loc[suspended.index[69], "tradestatus"] = 0
    assert pd.isna(last_value(suspended, "reversal_20"))

    st_frame = make_frame(closes)
    st_frame.loc[st_frame.index[69], "isST"] = 1
    assert pd.isna(last_value(st_frame, "reversal_20"))

    # 前一日 ST 只影响当日：次日恢复产出
    yesterday = make_frame(closes)
    yesterday.loc[yesterday.index[68], "isST"] = 1
    result = factors.compute_factor_values(yesterday, ["reversal_20"])
    assert pd.isna(result["reversal_20"].iloc[68])
    assert np.isfinite(result["reversal_20"].iloc[69])


def test_factor_requires_at_least_60_history_bars():
    frame = make_frame([10.0 + 0.1 * index for index in range(60)])
    result = factors.compute_factor_values(frame, ["reversal_20", "momentum_60"])
    assert result["reversal_20"].iloc[58:59].isna().all()
    assert np.isfinite(result["reversal_20"].iloc[59])  # 第 60 根起可产出
    assert pd.isna(result["momentum_60"].iloc[59])  # 60 日动量还差 1 根（需 61 根）

    short = make_frame([10.0 + 0.1 * index for index in range(59)])
    short_result = factors.compute_factor_values(short, ["reversal_20"])
    assert short_result["reversal_20"].isna().all()


def test_limit_up_days_are_not_excluded():
    closes = [10.0 * (1.1**index) for index in range(70)]  # 连续涨停
    frame = make_frame(closes)
    assert last_value(frame, "momentum_60") == pytest.approx(1.1**60 - 1, rel=1e-9)


def test_ex_rights_day_does_not_create_fake_jump_in_momentum():
    # 10 送 10：前 40 天 close=10；除权日起 preclose 减半为 5、close≈5.2、back_factor 翻倍为 2
    closes = [10.0] * 40 + [5.2] * 30
    precloses = [10.0] * 40 + [5.0] + [5.2] * 29
    back_factors = [1.0] * 40 + [2.0] * 30
    frame = make_frame(closes, precloses=precloses, back_factor=back_factors)
    # 对齐后的 adjClose：前 40 天 10.0、除权日起 10.4 → 60 日动量 10.4/10 − 1 = 0.04
    result = factors.compute_factor_values(frame, ["reversal_20", "momentum_60"])
    assert result["momentum_60"].iloc[-1] == pytest.approx(0.04, rel=1e-9)
    assert result["reversal_20"].iloc[-1] == pytest.approx(0.0, abs=1e-12)

    # 没有 adjClose 列时按 close × back_factor 派生同一条复权序列
    derived = frame.drop(columns=["adjClose"])
    derived_result = factors.compute_factor_values(derived, ["reversal_20", "momentum_60"])
    assert derived_result["momentum_60"].iloc[-1] == pytest.approx(0.04, rel=1e-9)


def test_compute_factor_values_validates_inputs_and_filters_dates():
    frame = make_frame([10.0 + 0.1 * index for index in range(65)])
    last_date = frame["date"].iloc[64]
    filtered = factors.compute_factor_values(frame, ["reversal_20"], dates=[last_date])
    assert list(filtered.columns) == ["date", "code", "reversal_20"]
    assert len(filtered) == 1
    assert filtered["reversal_20"].iloc[0] == pytest.approx(16.4 / 14.4 - 1, rel=1e-9)

    everything = factors.compute_factor_values(frame)
    assert set(factors.FACTOR_REGISTRY).issubset(everything.columns)
    assert len(everything) == len(frame)

    with pytest.raises(ValueError):
        factors.compute_factor_values(frame, ["no_such_factor"])
    with pytest.raises(ValueError):
        factors.compute_factor_values(frame.drop(columns=["peTTM"]), ["ep"])
    duplicate = pd.concat([frame, frame.iloc[[0]]], ignore_index=True)
    with pytest.raises(ValueError):
        factors.compute_factor_values(duplicate, ["reversal_20"])


def test_missing_rows_in_window_do_not_count_as_zero():
    # 60 个交易日里删掉 5 行 → 只有 55 根，仍不足 60 根
    frame = make_frame([10.0 + 0.1 * index for index in range(60)])
    missing_rows = frame.drop(index=[10, 11, 12, 13, 14]).reset_index(drop=True)
    result = factors.compute_factor_values(missing_rows, ["reversal_20"])
    assert result["reversal_20"].isna().all()


# ---------------------------------------------------------------------------
# 横截面预处理：缩尾 → 位次 → 方向
# ---------------------------------------------------------------------------


def test_winsorize_clips_to_1_and_99_percent_quantiles_when_20_or_more_samples():
    values = pd.Series([float(value) for value in range(1, 102)])  # 101 个样本
    result = factors.winsorize_cross_section(values)
    # 1% 分位 = 位置 1.0 → 2；99% 分位 = 位置 99.0 → 100
    assert result.iloc[0] == pytest.approx(2.0)
    assert result.iloc[1] == pytest.approx(2.0)
    assert result.iloc[2] == pytest.approx(3.0)
    assert result.iloc[50] == pytest.approx(51.0)
    assert result.iloc[99] == pytest.approx(100.0)
    assert result.iloc[100] == pytest.approx(100.0)


def test_winsorize_is_skipped_below_20_samples():
    nineteen = pd.Series([float(value) for value in range(1, 19)] + [1000.0])  # 19 个
    assert factors.winsorize_cross_section(nineteen).iloc[-1] == pytest.approx(1000.0)

    twenty = pd.Series([float(value) for value in range(1, 20)] + [1000.0])  # 20 个
    # 99% 分位 = 19 + 0.81 × (1000 − 19) = 813.61
    assert factors.winsorize_cross_section(twenty).iloc[-1] == pytest.approx(813.61)


def test_winsorize_preserves_nulls_and_ignores_them_in_quantiles():
    clean = pd.Series([float(value) for value in range(1, 21)])
    with_null = pd.Series([np.nan] + clean.tolist() + [np.nan])
    result = factors.winsorize_cross_section(with_null)
    assert pd.isna(result.iloc[0])
    assert pd.isna(result.iloc[-1])
    # 20 个有效样本 → 缩尾生效：最小值 1 → 1% 分位 1.19
    assert result.iloc[1] == pytest.approx(1.19)
    assert result.iloc[-2] == pytest.approx(19.81)


def test_preprocess_scores_rank_to_unit_interval_with_direction():
    values = pd.Series([10.0, 20.0, 30.0, 40.0, 50.0], index=list("abcde"))
    assert factors.preprocess_cross_section(values, 1).tolist() == pytest.approx([0.0, 0.25, 0.5, 0.75, 1.0])
    assert factors.preprocess_cross_section(values, -1).tolist() == pytest.approx([1.0, 0.75, 0.5, 0.25, 0.0])


def test_preprocess_keeps_nulls_out_of_ranking():
    values = pd.Series([np.nan, 10.0, 20.0, np.nan, 30.0], index=list("abcde"))
    result = factors.preprocess_cross_section(values, 1)
    assert pd.isna(result["a"]) and pd.isna(result["d"])
    assert result["b"] == pytest.approx(0.0)
    assert result["c"] == pytest.approx(0.5)
    assert result["e"] == pytest.approx(1.0)


def test_preprocess_averages_ties_and_returns_half_for_all_equal_or_single():
    values = pd.Series([10.0, 30.0, 20.0, 20.0], index=list("abcd"))
    result = factors.preprocess_cross_section(values, 1)
    assert result["a"] == pytest.approx(0.0)  # 名次 1
    assert result["b"] == pytest.approx(1.0)  # 名次 4
    assert result["c"] == pytest.approx(0.5)  # 并列平均名次 2.5 → (2.5 − 1) / 3
    assert result["d"] == pytest.approx(0.5)

    all_equal = pd.Series([5.0, 5.0, 5.0], index=list("abc"))
    assert factors.preprocess_cross_section(all_equal, 1).tolist() == pytest.approx([0.5, 0.5, 0.5])
    assert factors.preprocess_cross_section(all_equal, -1).tolist() == pytest.approx([0.5, 0.5, 0.5])
    assert factors.preprocess_cross_section(pd.Series([7.0]), 1).tolist() == pytest.approx([0.5])
    assert factors.preprocess_cross_section(pd.Series([7.0]), -1).tolist() == pytest.approx([0.5])


def test_preprocess_winsorizes_before_ranking_and_rejects_observation_direction():
    values = pd.Series([float(value) for value in range(1, 102)])
    result = factors.preprocess_cross_section(values, 1)
    # 缩尾后最小/最大与相邻值并列（平均名次 1.5 / 100.5）→ (1.5−1)/100、 (100.5−1)/100
    assert result.iloc[0] == pytest.approx(0.005)
    assert result.iloc[1] == pytest.approx(0.005)
    assert result.iloc[99] == pytest.approx(0.995)
    assert result.iloc[100] == pytest.approx(0.995)
    assert result.min() >= 0.0 and result.max() <= 1.0

    with pytest.raises(ValueError, match="方向"):
        factors.preprocess_cross_section(values, 0)


# ---------------------------------------------------------------------------
# 综合得分与批量入口
# ---------------------------------------------------------------------------


def test_composite_score_normalizes_by_effective_weight():
    scores = pd.DataFrame(
        {
            "reversal_20": [1.0, 0.0, 0.5, np.nan],
            "ep": [0.0, 1.0, np.nan, np.nan],
        },
        index=["a", "b", "c", "d"],
    )
    configs = [
        {"id": "reversal_20", "weight": 2, "direction": -1},
        {"id": "ep", "weight": 1, "direction": 1},
    ]
    result = factors.composite_score(scores, configs)
    assert result["a"] == pytest.approx(2 / 3)
    assert result["b"] == pytest.approx(1 / 3)
    assert result["c"] == pytest.approx(0.5)  # 仅 reversal 有效 → 2×0.5 / 2
    assert pd.isna(result["d"])  # 全部为空 → 综合得分为空


def test_composite_score_ignores_zero_weight_factors():
    scores = pd.DataFrame({"reversal_20": [1.0, 0.0], "ep": [0.0, 1.0]}, index=["a", "b"])
    result = factors.composite_score(
        scores,
        [
            {"id": "reversal_20", "weight": 1, "direction": -1},
            {"id": "ep", "weight": 0, "direction": 1},
        ],
    )
    assert result["a"] == pytest.approx(1.0)
    assert result["b"] == pytest.approx(0.0)


def test_factor_config_validation_errors():
    scores = pd.DataFrame({"reversal_20": [1.0], "ep": [0.5], "rsi_14": [0.2]}, index=["a"])
    # direction=0 的观察方向因子权重 > 0 且未指定 ±1 → 报错
    with pytest.raises(ValueError, match="该因子需指定方向"):
        factors.composite_score(scores, [{"id": "rsi_14", "weight": 1}])
    # 显式给 direction=0 也视为未指定
    with pytest.raises(ValueError, match="该因子需指定方向"):
        factors.composite_score(scores, [{"id": "rsi_14", "weight": 1, "direction": 0}])
    # 显式指定 +1 后合法
    ok = factors.composite_score(scores, [{"id": "rsi_14", "weight": 1, "direction": 1}])
    assert ok["a"] == pytest.approx(0.2)
    with pytest.raises(ValueError):
        factors.composite_score(scores, [{"id": "ep", "weight": 0}])  # 权重全 0
    with pytest.raises(ValueError):
        factors.composite_score(scores, [{"id": "ep", "weight": -1}])  # 负权重
    with pytest.raises(ValueError):
        factors.composite_score(scores, [{"id": "unknown", "weight": 1}])  # 未知因子
    with pytest.raises(ValueError):
        factors.composite_score(scores, [])  # 空配置
    with pytest.raises(ValueError):
        factors.composite_score(scores, [{"id": "ep"}])  # 缺权重
    with pytest.raises(ValueError):
        factors.composite_score(pd.DataFrame({"reversal_20": [1.0]}), [{"id": "ep", "weight": 1}])


def _four_stock_frame(pe_for_fourth: float = 10.0) -> tuple[pd.DataFrame, list[str]]:
    dates = trade_dates(65)
    frames = []
    for code, growth, pe in (
        ("sh.600001", 0.01, 50.0),
        ("sh.600002", 0.005, 25.0),
        ("sh.600003", 0.0, 20.0),
        ("sh.600004", -0.005, pe_for_fourth),
    ):
        closes = [10.0] * 45
        for _ in range(20):
            closes.append(closes[-1] * (1 + growth))
        frames.append(make_frame(closes, code=code, dates=dates, pe=pe))
    return pd.concat(frames, ignore_index=True), dates


def test_compute_strategy_scores_returns_raw_scores_and_composite():
    frame, dates = _four_stock_frame()
    configs = [
        {"id": "reversal_20", "weight": 1, "direction": -1},
        {"id": "ep", "weight": 1, "direction": 1},
    ]
    result = factors.compute_strategy_scores(frame, configs, signal_dates=[dates[-1]])
    assert list(result.columns) == [
        "date",
        "code",
        "score",
        "reversal_20_raw",
        "reversal_20_score",
        "ep_raw",
        "ep_score",
    ]
    assert len(result) == 4
    assert (result["date"] == dates[-1]).all()

    by_code = result.set_index("code")
    # 20 日涨幅：D < C(0) < B < A；方向 −1 → 涨得最少的得分最高
    assert by_code.loc["sh.600004", "reversal_20_raw"] == pytest.approx((-0.005 + 1) ** 20 - 1)
    assert by_code.loc["sh.600004", "reversal_20_score"] == pytest.approx(1.0)
    assert by_code.loc["sh.600003", "reversal_20_score"] == pytest.approx(2 / 3)
    assert by_code.loc["sh.600002", "reversal_20_score"] == pytest.approx(1 / 3)
    assert by_code.loc["sh.600001", "reversal_20_score"] == pytest.approx(0.0)
    # EP：PE 50/25/20/10 → 1/PE 升序 A<B<C<D；方向 +1
    assert by_code.loc["sh.600001", "ep_raw"] == pytest.approx(0.02)
    assert by_code.loc["sh.600001", "ep_score"] == pytest.approx(0.0)
    assert by_code.loc["sh.600004", "ep_score"] == pytest.approx(1.0)
    # 等权合成 S = (s1 + s2) / 2
    assert by_code.loc["sh.600001", "score"] == pytest.approx(0.0)
    assert by_code.loc["sh.600002", "score"] == pytest.approx(1 / 3)
    assert by_code.loc["sh.600003", "score"] == pytest.approx(2 / 3)
    assert by_code.loc["sh.600004", "score"] == pytest.approx(1.0)


def test_compute_strategy_scores_renormalizes_when_one_factor_is_missing():
    frame, dates = _four_stock_frame(pe_for_fourth=-5.0)
    configs = [
        {"id": "reversal_20", "weight": 1, "direction": -1},
        {"id": "ep", "weight": 1, "direction": 1},
    ]
    result = factors.compute_strategy_scores(frame, configs, signal_dates=[dates[-1]]).set_index("code")
    # PE ≤ 0 → EP 空；该标的综合得分只按反转（有效权重 1）归一，而不是当 0 求平均
    assert pd.isna(result.loc["sh.600004", "ep_raw"])
    assert pd.isna(result.loc["sh.600004", "ep_score"])
    assert result.loc["sh.600004", "reversal_20_score"] == pytest.approx(1.0)
    assert result.loc["sh.600004", "score"] == pytest.approx(1.0)
    # EP 横截面剔除 D 后剩 3 只（A→0、B→0.5、C→1.0）；C 综合 = (2/3 + 1) / 2
    assert result.loc["sh.600003", "ep_score"] == pytest.approx(1.0)
    assert result.loc["sh.600003", "score"] == pytest.approx((2 / 3 + 1.0) / 2)
    assert result.loc["sh.600002", "score"] == pytest.approx((1 / 3 + 0.5) / 2)


def test_compute_strategy_scores_direction_defaults_and_unresolved_direction_errors():
    frame = make_frame([10.0] * 65)
    last_date = frame["date"].iloc[-1]
    # reversal_20 省略 direction → 取注册表默认 −1；rsi_14 默认 0 且权重 > 0 → 报错
    with pytest.raises(ValueError, match="该因子需指定方向"):
        factors.compute_strategy_scores(frame, [{"id": "rsi_14", "weight": 1}])
    result = factors.compute_strategy_scores(
        frame,
        [{"id": "rsi_14", "weight": 1, "direction": 1}],
        signal_dates=[last_date],
    )
    # 恒定收盘 → RSI = 50 → 全同值横截面得分 0.5
    assert result["score"].iloc[0] == pytest.approx(0.5)


def test_compute_strategy_scores_returns_null_composite_when_all_scores_missing():
    frame = make_frame([10.0] * 65)
    frame.loc[frame.index[-1], "tradestatus"] = 0  # 信号日停牌 → 无因子值
    result = factors.compute_strategy_scores(
        frame,
        [{"id": "reversal_20", "weight": 1}],
        signal_dates=[frame["date"].iloc[-1]],
    )
    assert len(result) == 1
    assert pd.isna(result["reversal_20_raw"].iloc[0])
    assert pd.isna(result["reversal_20_score"].iloc[0])
    assert pd.isna(result["score"].iloc[0])


def test_compute_strategy_scores_only_outputs_codes_present_on_signal_date():
    frame, dates = _four_stock_frame()
    present = frame[~((frame["code"] == "sh.600003") & (frame["date"] == dates[-1]))]
    result = factors.compute_strategy_scores(
        present,
        [{"id": "reversal_20", "weight": 1, "direction": -1}],
        signal_dates=[dates[-1]],
    )
    assert set(result["code"]) == {"sh.600001", "sh.600002", "sh.600004"}


# ---------------------------------------------------------------------------
# 审计补充：复权高低点同口径、缺失行窗口、缺失复权价、非数值输入容错
# ---------------------------------------------------------------------------


def test_kdj_and_range_pos_align_high_low_with_adj_close():
    """adjHigh/adjLow 必须与 adjClose 同一复权比例，而不是沿用原始 back_factor。"""
    closes = [10.0] * 70
    frame = make_frame(closes, highs=[11.0] * 70, lows=[9.0] * 70, back_factor=1.0)
    # adjClose 用对齐后 2 倍复权（如收益链重算结果），原始 back_factor 仍是 1；
    # 无 adjHigh/adjLow 列时按 adjClose/close 的同比例换算高低点。
    aligned = frame.assign(adjClose=frame["close"] * 2.0).drop(columns=["back_factor"])
    result = factors.compute_factor_values(aligned, ["range_pos_60", "kdj_k"])
    # adjLow=18、adjHigh=22、adjClose=20 → 区间位置 (20−18)/(22−18)=0.5；KDJ RSV=50 恒为 50
    assert result["range_pos_60"].iloc[-1] == pytest.approx(0.5)
    assert result["kdj_k"].iloc[-1] == pytest.approx(50.0)

    # 显式传入对齐后的 adjHigh/adjLow 时优先使用，且不再需要原始 high/low 列
    explicit = frame.assign(
        adjClose=frame["close"] * 2.0,
        adjHigh=frame["high"] * 2.0,
        adjLow=frame["low"] * 2.0,
        back_factor=1.0,
    ).drop(columns=["high", "low"])
    explicit_result = factors.compute_factor_values(explicit, ["range_pos_60", "kdj_k"])
    assert explicit_result["range_pos_60"].iloc[-1] == pytest.approx(0.5)
    assert explicit_result["kdj_k"].iloc[-1] == pytest.approx(50.0)


def test_range_pos_skips_missing_rows_inside_window():
    """窗口内缺失（停牌/无行）日不计入高低点分母，不因一天缺行整段变空。"""
    dates = trade_dates(70)
    target = make_frame([10.0] * 70, highs=[11.0] * 70, lows=[9.0] * 70, dates=dates)
    gapped = target.drop(index=[65]).reset_index(drop=True)  # 该日期在另一只票上仍存在
    other = make_frame([20.0] * 70, code="sh.600001", dates=dates)
    frame = pd.concat([gapped, other], ignore_index=True)
    result = factors.compute_factor_values(frame, ["range_pos_60"])
    last = result[(result["date"] == dates[-1]) & (result["code"] == "sh.600000")]
    assert len(last) == 1
    assert last["range_pos_60"].iloc[0] == pytest.approx(0.5)


def test_macd_hist_ratio_and_boll_bandwidth_are_null_when_current_adj_close_missing():
    closes = [10.0 + 0.1 * (index % 3) for index in range(70)]
    frame = make_frame(closes)
    frame.loc[frame.index[-1], "adjClose"] = np.nan  # 当日有交易但复权价缺失
    result = factors.compute_factor_values(
        frame, ["macd_hist_ratio", "boll_bandwidth", "boll_pct_b", "range_pos_60"]
    )
    for factor_id in ("macd_hist_ratio", "boll_bandwidth", "boll_pct_b", "range_pos_60"):
        assert pd.isna(result[factor_id].iloc[-1]), factor_id
    assert np.isfinite(result["macd_hist_ratio"].iloc[-2])


def test_cross_section_accepts_numeric_strings_and_nullable_na():
    values = pd.Series([1.0, "2", None, "bad", 3.0], dtype=object)
    winsorized = factors.winsorize_cross_section(values)
    assert winsorized.iloc[0] == pytest.approx(1.0)
    assert winsorized.iloc[1] == pytest.approx(2.0)
    assert pd.isna(winsorized.iloc[2]) and pd.isna(winsorized.iloc[3])
    assert winsorized.iloc[4] == pytest.approx(3.0)

    scores = factors.preprocess_cross_section(values, 1)
    assert pd.isna(scores.iloc[2]) and pd.isna(scores.iloc[3])
    assert scores.iloc[0] == pytest.approx(0.0)
    assert scores.iloc[1] == pytest.approx(0.5)
    assert scores.iloc[4] == pytest.approx(1.0)

    nullable = pd.Series([2.0, pd.NA, 1.0], dtype="Float64")
    nullable_scores = factors.preprocess_cross_section(nullable, -1).tolist()
    assert nullable_scores[0] == pytest.approx(0.0)
    assert pd.isna(nullable_scores[1])
    assert nullable_scores[2] == pytest.approx(1.0)


def test_observation_factor_with_zero_weight_is_allowed_and_not_scored():
    frame = make_frame([10.0 + 0.1 * index for index in range(65)])
    last_date = frame["date"].iloc[-1]
    result = factors.compute_strategy_scores(
        frame,
        [{"id": "reversal_20", "weight": 1, "direction": -1}, {"id": "rsi_14", "weight": 0}],
        signal_dates=[last_date],
    )
    assert np.isfinite(result["rsi_14_raw"].iloc[0])
    assert pd.isna(result["rsi_14_score"].iloc[0])
    assert result["score"].iloc[0] == pytest.approx(0.5)  # 仅反转参与，单样本 0.5


def test_non_mapping_params_are_rejected_even_when_empty():
    frame = make_frame([10.0 + 0.1 * index for index in range(65)])
    with pytest.raises(ValueError):
        factors.compute_factor_values(frame, ["reversal_20"], params=[])
    with pytest.raises(ValueError):
        factors.normalize_factor_configs([{"id": "reversal_20", "weight": 1, "params": []}])
