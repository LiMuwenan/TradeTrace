# -*- coding: utf-8 -*-
"""指标层：详情页副图指标（均线、EMA、MACD）与共享指标（ATR、均线斜率）。

这些是纯函数，只吃 bar 序列，不碰存储——边界（停牌、复权）由调用方先处理好。
"""
from __future__ import annotations

import pytest

from app.services import indicators


def bars(prices: list[float], volumes: list[float | None] | None = None) -> list[dict]:
    return [
        {
            "date": f"2026-01-{index + 1:02d}",
            "close": price,
            "adjClose": price * 2,
            "volume": 1000.0 if volumes is None else volumes[index],
        }
        for index, price in enumerate(prices)
    ]


def ohlc_bar(
    close: float,
    *,
    high: float | None = None,
    low: float | None = None,
    tradestatus: int = 1,
    factor: float = 1.0,
) -> dict:
    """一根带后复权价的 K 线：raw 价 × factor；停牌行也保留价格，与真实数据一致。"""
    high = close if high is None else high
    low = close if low is None else low
    return {
        "close": close,
        "high": high,
        "low": low,
        "adjClose": round(close * factor, 4),
        "adjHigh": round(high * factor, 4),
        "adjLow": round(low * factor, 4),
        "tradestatus": tradestatus,
    }


def slope_bars(prices: list[float], *, factor: float = 1.0) -> list[dict]:
    return [ohlc_bar(price, factor=factor) for price in prices]


def test_moving_average_stays_aligned_and_leaves_head_empty():
    result = indicators.moving_average(bars([10, 11, 12, 13, 14, 15]), 5, "close")

    assert len(result) == 6
    assert result[:4] == [None, None, None, None]
    assert result[4] == pytest.approx(12.0)
    assert result[5] == pytest.approx(13.0)


def test_moving_average_reads_the_requested_field():
    # adjClose 是 close 的两倍：均值必须跟着字段走，不能写死 close
    assert indicators.moving_average(bars([10, 11]), 2, "adjClose")[-1] == pytest.approx(21.0)


def test_moving_average_is_null_when_window_contains_missing_value():
    """成交量缺失（停牌、指数无该字段）时不给均值，而不是把它当 0 拉低均线。"""
    result = indicators.moving_average(bars([10, 11, 12], [1000.0, None, 3000.0]), 2, "volume")

    assert result == [None, None, None]

    recovered = indicators.moving_average(bars([10, 11, 12, 13], [1000.0, None, 3000.0, 5000.0]), 2, "volume")
    assert recovered[-1] == pytest.approx(4000.0)


def test_ema_starts_from_first_value_and_converges_on_a_ramp():
    """线性序列（每天 +1）的 EMA 稳定滞后 (n-1)/2：span 12 → 滞后 5.5。"""
    prices = [float(index) for index in range(200)]
    result = indicators.ema(prices, 12)

    assert result[0] == pytest.approx(0.0)
    assert result[-1] == pytest.approx(prices[-1] - 5.5, abs=1e-3)


def test_macd_dif_equals_ema_gap_on_a_ramp():
    prices = [10.0 + index for index in range(200)]
    result = indicators.macd(bars(prices), "close", 12, 26, 9)

    # DIF 稳态 = b × ((26-1)/2 - (12-1)/2) = 7；DEA 追上 DIF 后柱归零
    assert result["dif"][-1] == pytest.approx(7.0, abs=1e-2)
    assert result["dea"][-1] == pytest.approx(7.0, abs=1e-2)
    assert result["hist"][-1] == pytest.approx(0.0, abs=1e-2)


def test_macd_histogram_is_double_the_gap():
    """国内软件的柱是 2 × (DIF − DEA)，不是国际标准的 DIF − DEA。"""
    result = indicators.macd(bars([10, 11, 9, 12, 8, 13, 7] * 8), "close", 3, 6, 3)

    for dif, dea, hist in zip(result["dif"], result["dea"], result["hist"]):
        if dif is None:
            continue
        # 三个序列都保留 4 位小数，逐元素比对按舍入误差放宽（2 × 5e-5 ≈ 1e-4）
        assert hist == pytest.approx(2 * (dif - dea), abs=5e-4)


def test_macd_leaves_warmup_empty():
    """前 slow + signal - 1 根留空：第 35 根（下标 34）才有值。"""
    result = indicators.macd(bars([10.0 + index for index in range(60)]), "close", 12, 26, 9)

    for key in ("dif", "dea", "hist"):
        assert result[key][:34] == [None] * 34
        assert result[key][34] is not None


def test_macd_warmup_follows_custom_params():
    result = indicators.macd(bars([10.0 + index for index in range(30)]), "close", 5, 10, 3)

    assert result["dif"][:12] == [None] * 12
    assert result["dif"][12] is not None


def test_parse_macd_params_defaults_and_overrides():
    assert indicators.parse_macd_params("") == (12, 26, 9)
    assert indicators.parse_macd_params("  ") == (12, 26, 9)
    assert indicators.parse_macd_params("5,13,4") == (5, 13, 4)


@pytest.mark.parametrize(
    "raw",
    [
        "12,26",          # 少一个
        "12,26,9,1",      # 多一个
        "12,x,9",         # 非整数
        "26,12,9",        # fast 不小于 slow
        "0,26,9",         # 非正数
        "12,26,0",
        "12,500,9",       # 超出上限
    ],
)
def test_parse_macd_params_rejects_bad_input(raw):
    with pytest.raises(ValueError):
        indicators.parse_macd_params(raw)


# --- 共享指标：ATR(14) ------------------------------------------------------

def atr_bars(ranges: list[float]) -> list[dict]:
    """收盘恒定 10、高低围绕 10 对称：昨收也是 10，每根真实波幅恰为给定全幅。"""
    return [
        ohlc_bar(10.0, high=10.0 + span / 2, low=10.0 - span / 2) for span in ranges
    ]


def test_atr_uses_wilder_smoothing_and_leaves_first_13_bars_empty():
    result = indicators.atr(atr_bars([2.0] * 13 + [4.0, 6.0]))

    assert len(result) == 15
    assert result[:13] == [None] * 13
    # 第 14 根：前 14 个 TR 的简单平均 = (13×2 + 4) ÷ 14
    assert result[13] == pytest.approx(30 / 14, abs=5e-5)
    # 第 15 根：Wilder 平滑 = (前一 ATR × 13 + 6) ÷ 14
    assert result[14] == pytest.approx((30 / 14 * 13 + 6) / 14, abs=5e-5)


def test_atr_skips_suspended_bars():
    clean = atr_bars([2.0] * 13 + [4.0, 6.0])
    noisy = atr_bars([2.0] * 13 + [4.0, 6.0])
    noisy.insert(5, ohlc_bar(50.0, high=100.0, low=1.0, tradestatus=0))

    result = indicators.atr(noisy)

    assert len(result) == 16
    assert result[5] is None
    assert result[13] is None
    assert result[14] == pytest.approx(2.1429, abs=1e-4)
    assert result[15] == pytest.approx(2.4184, abs=1e-4)
    # 与不含停牌行的干净序列同值：停牌行没有进窗口
    assert [value for index, value in enumerate(result) if index != 5] == indicators.atr(clean)


def test_atr_returns_empty_values_when_window_insufficient():
    assert indicators.atr([]) == []
    assert indicators.atr(atr_bars([2.0] * 13)) == [None] * 13


def test_atr_reads_back_adjusted_prices_only():
    # 不复权全幅 2，后复权因子 2 后全幅 4；混用不复权价会得到 2
    series = [ohlc_bar(5.0, high=6.0, low=4.0, factor=2.0) for _ in range(14)]

    assert indicators.atr(series)[13] == pytest.approx(4.0)


def test_atr_has_no_lookahead():
    series = atr_bars([2.0] * 13 + [4.0, 6.0, 3.0, 8.0])
    full = indicators.atr(series)

    for cut in (0, 12, 13, 14, 16):
        assert indicators.atr(series[: cut + 1]) == full[: cut + 1]


# --- 共享指标：MA60 斜率 ----------------------------------------------------

def test_ma_slope_classifies_up_flat_and_down():
    up = indicators.ma_slope(slope_bars([1.0 + index for index in range(65)]))
    assert up[:64] == [None] * 64
    assert up[64] == indicators.MaSlope(change=5.0, change_pct=16.3934, direction="up")

    down = indicators.ma_slope(slope_bars([70.0 - index for index in range(65)]))
    assert down[64] == indicators.MaSlope(change=-5.0, change_pct=-12.3457, direction="down")

    flat = indicators.ma_slope(slope_bars([10.0] * 65))
    assert flat[64] == indicators.MaSlope(change=0.0, change_pct=0.0, direction="flat")


def test_ma_slope_is_empty_until_window_plus_lookback_bars():
    assert indicators.ma_slope(slope_bars([10.0] * 64)) == [None] * 64
    assert indicators.ma_slope(slope_bars([10.0] * 65))[-1] is not None

    # 回看天数 N 作为参数：60 + 3 根才出第一个值
    assert indicators.ma_slope(slope_bars([10.0] * 62), lookback=3) == [None] * 62
    assert indicators.ma_slope(slope_bars([10.0] * 63), lookback=3)[-1] is not None


def test_ma_slope_skips_suspended_bars():
    series = slope_bars([10.0] * 65)
    series.insert(10, ohlc_bar(500.0, tradestatus=0))

    result = indicators.ma_slope(series)

    assert len(result) == 66
    assert result[10] is None
    assert result[:10] == [None] * 10
    assert result[65] == indicators.MaSlope(change=0.0, change_pct=0.0, direction="flat")


def test_ma_slope_reads_back_adjusted_closes_without_mixing_raw():
    # 不复权收盘恒定、后复权收盘单边上行：混用不复权价会判成 flat
    series = [
        {"close": 10.0, "adjClose": 10.0 + index, "tradestatus": 1}
        for index in range(65)
    ]

    result = indicators.ma_slope(series)

    assert result[-1] is not None and result[-1].direction == "up"


def test_ma_slope_has_no_lookahead():
    series = slope_bars([10.0 + index * 0.3 for index in range(70)])
    full = indicators.ma_slope(series)

    for cut in (63, 64, 69):
        assert indicators.ma_slope(series[: cut + 1]) == full[: cut + 1]


def test_ma_slope_flat_tolerance_marks_tiny_change_flat():
    series = slope_bars([10.0 + index * 0.001 for index in range(65)])

    strict = indicators.ma_slope(series)[-1]
    tolerant = indicators.ma_slope(series, flat_pct=0.1)[-1]

    assert strict is not None and strict.direction == "up"
    assert tolerant is not None and tolerant.direction == "flat"
