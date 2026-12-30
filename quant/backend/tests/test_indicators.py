# -*- coding: utf-8 -*-
"""详情页副图指标：均线、EMA、MACD、成交量均线、参数解析。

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


# ---------------------------------------------------------------------------
# 回测内核新增的指标：默认参数、BOLL/KDJ/RSI/量比/OBV/MFI/ATR/DMI 口径
# ---------------------------------------------------------------------------


def ohlc_bars(rows: list[dict]) -> list[dict]:
    """按需构造带 high/low/close/preclose/volume 的 bar，缺省 high=low=close、preclose=close。"""
    result = []
    for index, row in enumerate(rows):
        close = row["close"]
        result.append(
            {
                "date": f"2026-02-{index + 1:02d}",
                "close": close,
                "high": row.get("high", close),
                "low": row.get("low", close),
                "preclose": row.get("preclose", close),
                "volume": row.get("volume", 100.0),
            }
        )
    return result


def test_ma_defaults_to_window_20():
    result = indicators.ma(bars([float(value) for value in range(1, 26)]))

    assert result[:19] == [None] * 19
    assert result[19] == pytest.approx(10.5)
    assert result[24] == pytest.approx(15.5)


def test_ema_defaults_to_span_26():
    prices = [float(value) for value in range(200)]
    result = indicators.ema(prices)

    assert result[0] == pytest.approx(0.0)
    # 线性序列 EMA 稳态滞后 (span - 1) / 2 = 12.5
    assert result[-1] == pytest.approx(prices[-1] - 12.5, abs=1e-2)


def test_macd_default_params_use_12_26_9():
    sample = bars([10.0 + index * 0.3 for index in range(80)])
    result = indicators.macd(sample)

    for key in ("dif", "dea", "hist"):
        assert result[key][:34] == [None] * 34
        assert result[key][34] is not None
    for dif, dea, hist in zip(result["dif"], result["dea"], result["hist"]):
        if dif is not None:
            assert hist == pytest.approx(2 * (dif - dea), abs=5e-4)


def test_boll_uses_population_std_and_leaves_warmup_empty():
    sample = bars([1.0, 2.0, 3.0, 4.0, 5.0])
    result = indicators.boll(sample, window=5, width=2.0)

    assert result["mid"][:4] == [None] * 4
    assert result["mid"][4] == pytest.approx(3.0)
    # 总体标准差 sqrt(2)（ddof=0）；误用样本标准差会得到 3 ± 2×sqrt(2.5) ≈ 6.1623
    assert result["upper"][4] == pytest.approx(3.0 + 2 * 2**0.5, abs=1e-4)
    assert result["lower"][4] == pytest.approx(3.0 - 2 * 2**0.5, abs=1e-4)


def test_boll_series_matches_bar_api_and_keeps_full_precision():
    result = indicators.boll_series([1.0, 2.0, 3.0, 4.0, 5.0], window=5, width=2.0)

    assert result["mid"][:4] == [None] * 4
    assert result["upper"][4] == pytest.approx(3.0 + 2 * 2**0.5, abs=1e-9)


def test_boll_requires_complete_window():
    # 窗口内有一个缺失值 → 整段 None，不当 0 处理
    result = indicators.boll(bars([1.0, 2.0, 3.0, 4.0, 5.0, 6.0]), window=3, field="volume")
    assert result["mid"][:2] == [None, None]
    assert result["mid"][2] is not None
    missing = ohlc_bars([{"close": 1.0}, {"close": 2.0}, {"close": None}, {"close": 4.0}])
    result = indicators.boll(missing, window=2)
    assert result["mid"][3] is None


def test_kdj_uses_initial_50_and_recursive_smoothing():
    # 收盘恒等于最高价 → RSV 恒为 100；n=3 从下标 2 起有值
    sample = ohlc_bars([{"close": 10.0, "high": 10.0, "low": 0.0} for _ in range(5)])
    result = indicators.kdj(sample, n=3, k_period=3, d_period=3)

    assert result["k"][:2] == [None] * 2
    assert result["k"][2] == pytest.approx(66.6667, abs=1e-4)
    assert result["k"][3] == pytest.approx(77.7778, abs=1e-4)
    assert result["d"][2] == pytest.approx(55.5556, abs=1e-4)
    assert result["j"][2] == pytest.approx(88.8889, abs=1e-4)
    assert result["j"][4] == pytest.approx(114.8148, abs=1e-4)
    for k, d, j in zip(result["k"], result["d"], result["j"]):
        if k is not None:
            assert j == pytest.approx(3 * k - 2 * d, abs=3e-4)


def test_kdj_rsv_falls_back_to_50_when_range_is_zero():
    sample = ohlc_bars([{"close": 10.0, "high": 10.0, "low": 10.0} for _ in range(4)])
    result = indicators.kdj(sample, n=3, k_period=3, d_period=3)

    assert result["k"][2] == pytest.approx(50.0)
    assert result["d"][2] == pytest.approx(50.0)
    assert result["j"][2] == pytest.approx(50.0)


def test_kdj_default_window_warms_up_for_nine_bars():
    sample = ohlc_bars([{"close": 10.0, "high": 11.0, "low": 9.0} for _ in range(12)])
    result = indicators.kdj(sample)

    assert result["k"][:8] == [None] * 8
    assert result["k"][8] is not None


def test_rsi_uses_wilder_smoothing_on_known_series():
    sample = bars([10.0, 11.0, 10.0, 11.0, 10.0])
    result = indicators.rsi(sample, n=2)

    assert result[:2] == [None, None]
    assert result[2] == pytest.approx(50.0)
    assert result[3] == pytest.approx(75.0)
    assert result[4] == pytest.approx(37.5)


def test_rsi_series_matches_bar_api():
    result = indicators.rsi_series([10.0, 11.0, 10.0, 11.0, 10.0], n=2)

    assert result[:2] == [None, None]
    assert result[2:] == pytest.approx([50.0, 75.0, 37.5])


def test_rsi_handles_zero_average_down_and_both_zero():
    rising = bars([float(value) for value in range(1, 20)])
    result = indicators.rsi(rising, n=14)
    assert result[:14] == [None] * 14
    assert result[14] == pytest.approx(100.0)

    falling = bars([float(value) for value in range(20, 1, -1)])
    assert indicators.rsi(falling, n=14)[14] == pytest.approx(0.0)

    flat = bars([5.0] * 20)
    assert indicators.rsi(flat, n=14)[14] == pytest.approx(50.0)


def test_volume_ratio_divides_by_previous_window_excluding_today():
    sample = bars([10.0] * 6, volumes=[100.0, 100.0, 100.0, 100.0, 100.0, 200.0])
    result = indicators.volume_ratio(sample, window=5)

    assert result[:5] == [None] * 5
    assert result[5] == pytest.approx(2.0)


def test_volume_ratio_requires_all_previous_days_present():
    sample = bars([10.0] * 8, volumes=[100.0, None, 100.0, 100.0, 100.0, 100.0, 100.0, 50.0])
    result = indicators.volume_ratio(sample, window=5)

    # 下标 5、6 的前 5 日均量含缺失 → None；下标 7 的窗口（2..6）全有效 → 0.5
    assert result[5] is None
    assert result[6] is None
    assert result[7] == pytest.approx(0.5)


def test_volume_ratio_is_none_when_previous_average_is_zero():
    sample = bars([10.0] * 4, volumes=[0.0, 0.0, 0.0, 10.0])
    result = indicators.volume_ratio(sample, window=2)

    assert result[2] is None
    assert result[3] is None


def test_obv_uses_preclose_for_direction():
    sample = ohlc_bars(
        [
            {"close": 10.0, "preclose": 10.0, "volume": 100.0},
            {"close": 11.0, "preclose": 10.0, "volume": 100.0},
            {"close": 9.0, "preclose": 11.0, "volume": 50.0},
            # 除权日：close 低于前一日 close(9) 但高于当日 preclose(8) → 仍计流入
            {"close": 8.5, "preclose": 8.0, "volume": 200.0},
            {"close": 8.5, "preclose": 8.5, "volume": 300.0},
        ]
    )
    result = indicators.obv(sample)

    assert result == pytest.approx([0.0, 100.0, 50.0, 250.0, 250.0])


def test_obv_marks_missing_preclose_as_none_and_keeps_running_total():
    sample = ohlc_bars(
        [
            {"close": 10.0, "preclose": 10.0, "volume": 100.0},
            {"close": 11.0, "preclose": 10.0, "volume": 100.0},
            {"close": 12.0, "preclose": None, "volume": 100.0},
            {"close": 13.0, "preclose": 12.0, "volume": 100.0},
        ]
    )
    result = indicators.obv(sample)

    assert result[0] == pytest.approx(0.0)
    assert result[1] == pytest.approx(100.0)
    assert result[2] is None
    assert result[3] == pytest.approx(200.0)


def test_mfi_uses_typical_price_money_flow():
    sample = ohlc_bars(
        [
            {"high": 10.0, "low": 8.0, "close": 9.0, "volume": 100.0},    # TP 9
            {"high": 11.0, "low": 9.0, "close": 10.0, "volume": 100.0},   # TP 10 涨，流入 1000
            {"high": 10.0, "low": 8.0, "close": 8.0, "volume": 300.0},    # TP 8.6667 跌，流出 2600
            {"high": 12.0, "low": 10.0, "close": 11.0, "volume": 200.0},  # TP 11 涨，流入 2200
        ]
    )
    result = indicators.mfi(sample, n=2)

    assert result[:2] == [None, None]
    assert result[2] == pytest.approx(100 * 1000 / 3600, abs=1e-3)
    assert result[3] == pytest.approx(100 * 2200 / 4800, abs=1e-3)


def test_mfi_handles_zero_negative_flow_and_flat_typical_price():
    rising = ohlc_bars(
        [{"high": 11.0 + index, "low": 9.0 + index, "close": 10.0 + index, "volume": 100.0} for index in range(4)]
    )
    assert indicators.mfi(rising, n=2)[3] == pytest.approx(100.0)

    flat = ohlc_bars([{"high": 11.0, "low": 9.0, "close": 10.0, "volume": 100.0} for _ in range(4)])
    assert indicators.mfi(flat, n=2)[3] == pytest.approx(50.0)


def test_atr_uses_preclose_true_range_and_wilder_smoothing():
    sample = ohlc_bars(
        [
            {"high": 11.0, "low": 9.0, "preclose": 10.0, "close": 10.0},  # TR 2
            {"high": 12.0, "low": 8.0, "preclose": 10.0, "close": 9.0},   # TR 4
            {"high": 10.0, "low": 7.0, "preclose": 8.0, "close": 8.0},    # TR 3
            {"high": 10.0, "low": 9.0, "preclose": 9.5, "close": 9.5},    # TR 1
            {"high": 11.0, "low": 9.0, "preclose": 10.0, "close": 10.0},  # TR 2
        ]
    )
    result = indicators.atr(sample, n=3)

    assert result[:3] == [None, None, None]
    assert result[3] == pytest.approx((4 + 3 + 1) / 3, abs=1e-4)
    assert result[4] == pytest.approx(((4 + 3 + 1) / 3 * 2 + 2) / 3, abs=1e-4)


def test_atr_true_range_uses_same_day_preclose_not_previous_close():
    # 除权日：前一日 close=10，当日 preclose=5、high=6、low=5 → TR = max(1, 1, 0) = 1
    sample = ohlc_bars(
        [
            {"high": 11.0, "low": 9.0, "preclose": 10.0, "close": 10.0},
            {"high": 6.0, "low": 5.0, "preclose": 5.0, "close": 5.5},
        ]
    )
    result = indicators.atr(sample, n=1)

    assert result[0] is None
    assert result[1] == pytest.approx(1.0)


def test_dmi_uses_wilder_smoothing_and_2n_minus_1_adx_warmup():
    sample = ohlc_bars(
        [
            {"high": 10.0, "low": 9.0, "close": 9.5},
            {"high": 11.0, "low": 10.0, "close": 10.5},
            {"high": 12.0, "low": 10.0, "close": 10.5},
            {"high": 11.0, "low": 8.0, "close": 8.5},
        ]
    )
    result = indicators.dmi(sample, n=2)

    assert result["pdi"][:2] == [None, None]
    assert result["mdi"][:2] == [None, None]
    assert result["pdi"][2] == pytest.approx(100 * 2 / 3.5, abs=1e-3)
    assert result["mdi"][2] == pytest.approx(0.0)
    assert result["pdi"][3] == pytest.approx(100 * 1 / 4.75, abs=1e-3)
    assert result["mdi"][3] == pytest.approx(100 * 2 / 4.75, abs=1e-3)
    assert result["adx"][:3] == [None, None, None]
    assert result["adx"][3] == pytest.approx((100 + 100 / 3) / 2, abs=1e-3)
