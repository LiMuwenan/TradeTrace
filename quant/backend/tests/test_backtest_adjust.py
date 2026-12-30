# -*- coding: utf-8 -*-
"""`preclose` 收益链纯函数测试：连续复权价与对齐后复权因子。

全部用合成序列，不读真实行情目录。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.backtest.adjust import align_back_factor, compute_adj_close

COLUMNS = ["date", "close", "preclose", "tradestatus", "back_factor"]


def make_series(rows: list[tuple]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=COLUMNS)


def test_ten_for_ten_split_adj_close_follows_preclose_chain():
    """10 送 10：preclose 减半、原始 back_factor 跳变，复权价当日涨幅只认 close/preclose。"""
    frame = make_series(
        [
            ("2020-01-02", 20.0, 20.0, 1, 1.0),
            ("2020-01-03", 20.0, 20.0, 1, 1.0),
            ("2020-01-06", 11.0, 10.0, 1, 2.0),
            ("2020-01-07", 11.5, 11.0, 1, 2.0),
        ]
    )

    result = compute_adj_close(frame)

    adj = result["adjClose"].to_numpy(dtype=float)
    np.testing.assert_allclose(adj, [20.0, 20.0, 22.0, 23.0], rtol=0, atol=1e-12)
    returns = adj[1:] / adj[:-1] - 1
    expected = frame["close"].to_numpy() / frame["preclose"].to_numpy() - 1
    np.testing.assert_allclose(returns, expected[1:], rtol=0, atol=1e-12)


def test_cash_dividend_ex_rights_has_no_fake_drop():
    """现金分红除权：原始 close×back_factor 记成 -1%，收益链应记成真实的 +10%。"""
    frame = make_series(
        [
            ("2020-01-02", 10.0, 10.0, 1, 1.0),
            ("2020-01-03", 10.0, 10.0, 1, 1.0),
            ("2020-01-06", 9.9, 9.0, 1, 1.0),
            ("2020-01-07", 9.8, 9.9, 1, 1.0),
        ]
    )

    result = compute_adj_close(frame)

    adj = result["adjClose"].to_numpy(dtype=float)
    np.testing.assert_allclose(adj, [10.0, 10.0, 11.0, 11.0 * 9.8 / 9.9], rtol=0, atol=1e-12)
    ex_day_return = adj[2] / adj[1] - 1
    assert ex_day_return == pytest.approx(9.9 / 9.0 - 1, abs=1e-12)
    raw_return = 9.9 * 1.0 / (10.0 * 1.0) - 1
    assert raw_return < -0.005  # 老口径的假跌被收益链抹掉


def test_compute_adj_close_anchor_uses_first_row_original_back_factor():
    frame = make_series(
        [
            ("2020-01-02", 10.0, 10.0, 1, 5.97),
            ("2020-01-03", 11.0, 10.0, 1, 5.97),
        ]
    )
    frame = frame.assign(code="sz.300114")

    result = compute_adj_close(frame)

    assert "adjClose" not in frame.columns  # 不修改调用方传入的 DataFrame
    assert result is not frame
    assert result["code"].tolist() == ["sz.300114", "sz.300114"]
    adj = result["adjClose"].to_numpy(dtype=float)
    np.testing.assert_allclose(adj, [10.0 * 5.97, 10.0 * 5.97 * 1.1], rtol=0, atol=1e-12)


def test_first_row_invalid_still_uses_first_row_factor_as_anchor_and_stays_flat():
    """首行无有效价格：锚点因子仍取首行原始 back_factor，锚定到首个有效日并向前平盘填充。"""
    frame = make_series(
        [
            ("2020-01-02", np.nan, np.nan, 1, 2.0),
            ("2020-01-03", 10.0, 10.0, 1, 2.0),
            ("2020-01-06", 11.0, 10.0, 1, 2.0),
        ]
    )

    result = compute_adj_close(frame)

    np.testing.assert_allclose(
        result["adjClose"].to_numpy(dtype=float), [20.0, 20.0, 22.0], rtol=0, atol=1e-12
    )


def test_non_ex_right_days_keep_factor_bit_identical():
    """非除权日（preclose == 上一行 close）因子沿用上一行，不因复权价往返除法产生末位漂移。

    因子末位漂移在超大累计因子（如早年数据导致 1e80 级）上会被放大成 1e64 的绝对差，
    让下游「复权因子有变化即除权日」的判定（绝对差 > 1e-9）每天误报。
    """
    frame = make_series(
        [
            ("2020-01-02", 1.005, 1.0, 1, 1.0),
            ("2020-01-03", 1.011, 1.005, 1, 1.0),
            ("2020-01-06", 1.017, 1.011, 1, 1.0),
            ("2020-01-07", 1.013, 1.017, 1, 1.0),
        ]
    )

    aligned = align_back_factor(frame)
    factor = aligned.frame["back_factor_aligned"].to_numpy(dtype=float)

    assert factor[1] == factor[0]
    assert factor[2] == factor[1]
    assert factor[3] == factor[2]


def test_suspended_rows_keep_factor_flat():
    """tradestatus != 1：无论 preclose 写什么，m=1，复权价与因子都平盘延续。"""
    frame = make_series(
        [
            ("2020-01-02", 10.0, 10.0, 1, 1.0),
            ("2020-01-03", 11.0, 10.0, 1, 1.0),
            ("2020-01-06", 11.0, 10.0, 0, 1.0),
            ("2020-01-07", 11.5, 11.0, 1, 1.0),
        ]
    )

    aligned = align_back_factor(frame)
    out = aligned.frame
    adj = out["adjClose"].to_numpy(dtype=float)
    factor = out["back_factor_aligned"].to_numpy(dtype=float)

    assert aligned.anomalous_rows == 0
    assert adj[2] == adj[1] == 11.0
    assert factor[2] == factor[1] == 1.0
    assert adj[3] == pytest.approx(11.5, abs=1e-12)
    assert adj[3] / adj[2] - 1 == pytest.approx(11.5 / 11.0 - 1, abs=1e-12)


def test_mixed_factor_baseline_splice_removed_after_align():
    """模拟 302132：因子在 1.0 与 5.97 两套基准间跳变，重算后日收益严格等于 preclose 链。"""
    frame = make_series(
        [
            ("2020-01-02", 10.0, 10.0, 1, 1.0),
            ("2020-01-03", 10.2, 10.0, 1, 1.0),
            ("2020-01-06", 10.1, 10.2, 1, 1.0),
            ("2020-01-07", 10.2, 10.1, 1, 5.97),
            ("2020-01-08", 10.3, 10.2, 1, 5.97),
            ("2020-01-09", 10.2, 10.3, 1, 5.97),
        ]
    )

    old_product = frame["close"].to_numpy() * frame["back_factor"].to_numpy()
    old_returns = old_product[1:] / old_product[:-1] - 1
    assert old_returns[2] > 4.0  # 老口径在拼接日造出 +500% 级假收益

    aligned = align_back_factor(frame)
    out = aligned.frame
    close = out["close"].to_numpy(dtype=float)
    adj = out["adjClose"].to_numpy(dtype=float)
    factor = out["back_factor_aligned"].to_numpy(dtype=float)

    assert aligned.anomalous_rows == 0
    new_returns = adj[1:] / adj[:-1] - 1
    expected = close / out["preclose"].to_numpy(dtype=float) - 1
    np.testing.assert_allclose(new_returns, expected[1:], rtol=0, atol=1e-12)
    assert np.max(np.abs(new_returns)) < 0.05
    # 拼接日因子不再跳回 5.97，而是沿着 1.0 基准平滑累积
    assert factor[2] == pytest.approx(1.0, abs=1e-9)
    assert factor[3] == pytest.approx(1.0, abs=1e-9)
    # 恒等式：close × 重算因子 == adjClose
    np.testing.assert_allclose(close * factor, adj, rtol=0, atol=1e-9)


def test_align_back_factor_null_close_inherits_previous_factor_and_counts_anomaly():
    frame = make_series(
        [
            ("2020-01-02", np.nan, np.nan, 1, 2.0),
            ("2020-01-03", 10.0, 10.0, 1, 2.0),
            ("2020-01-06", 11.0, 10.0, 1, 2.0),
            ("2020-01-07", np.nan, 11.0, 1, 2.0),
            ("2020-01-08", 12.0, 11.0, 1, 2.0),
        ]
    )

    aligned = align_back_factor(frame)
    out = aligned.frame
    close = out["close"].to_numpy(dtype=float)
    adj = out["adjClose"].to_numpy(dtype=float)
    factor = out["back_factor_aligned"].to_numpy(dtype=float)

    assert aligned.anomalous_rows == 2
    np.testing.assert_allclose(adj, [20.0, 20.0, 22.0, 22.0, 24.0], rtol=0, atol=1e-12)
    np.testing.assert_allclose(factor, [2.0, 2.0, 2.0, 2.0, 2.0], rtol=0, atol=1e-12)
    assert factor[3] == factor[2]  # 空收盘价行沿用前一行有效因子
    valid = np.isfinite(close) & (close > 0)
    np.testing.assert_allclose(close[valid] * factor[valid], adj[valid], rtol=0, atol=1e-9)


def test_align_back_factor_empty_series():
    empty = make_series([])

    assert compute_adj_close(empty)["adjClose"].tolist() == []
    aligned = align_back_factor(empty)
    assert aligned.anomalous_rows == 0
    assert aligned.frame["back_factor_aligned"].tolist() == []


def test_missing_required_column_raises():
    frame = pd.DataFrame({"date": ["2020-01-02"], "close": [10.0]})
    with pytest.raises(ValueError, match="back_factor"):
        compute_adj_close(frame)


def test_unsorted_dates_raise():
    frame = make_series(
        [
            ("2020-01-03", 10.0, 10.0, 1, 1.0),
            ("2020-01-02", 10.0, 10.0, 1, 1.0),
        ]
    )
    with pytest.raises(ValueError, match="升序"):
        align_back_factor(frame)
