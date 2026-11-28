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
