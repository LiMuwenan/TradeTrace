# -*- coding: utf-8 -*-
"""股票筛选：横截面窗口读取、趋势/超跌/放量方案与缓存。"""
from __future__ import annotations

import pandas as pd
import pytest

from app.services import ma_position, screening
from app.storage.parquet_store import MarketDataError, ParquetStore
from factories import market_rows, write_market


def last_dates(rows: list[dict], count: int) -> list[str]:
    return sorted({row["date"] for row in rows})[-count:]


def value_rows(
    code: str,
    volume: float,
    pe: float,
    *,
    pb: float = 1.0,
    pcf: float = 1.0,
    turn: float = 1.0,
) -> list[dict]:
    return market_rows(
        code,
        [10.0] * 60,
        volumes=[volume] * 60,
        turns=[turn] * 60,
        pe_ttms=[pe] * 60,
        pb_mrqs=[pb] * 60,
        pcf_ncf_ttms=[pcf] * 60,
    )


def test_window_frame_returns_last_n_dates_for_all_codes(local_settings):
    rows = market_rows("sh.600000", [10, 11, 12, 13], back_factor=2.0)
    rows += market_rows("sz.000001", [20, 21, 22, 23])
    write_market(local_settings, rows)

    store = ParquetStore(local_settings.parquet_dir)
    latest = store.latest_date()
    frame = store.window_frame(latest, 2)

    assert latest == last_dates(rows, 1)[0]
    assert set(frame["date"]) == set(last_dates(rows, 2))
    assert set(frame["code"]) == {"sh.600000", "sz.000001"}
    assert len(frame) == 4
    assert frame.loc[frame["code"] == "sh.600000", "adjClose"].iloc[-1] == 26.0


def test_trend_preset_applies_hard_filters_and_ranking(local_settings):
    screening.clear_cache()
    breakout = [10.0] * 60 + [12.0]
    breakout_volume = [1000.0] * 60 + [2000.0]
    rows = market_rows("sh.600000", breakout, volumes=breakout_volume, amounts=[100_000_000.0] * 61)
    rows += market_rows("sz.000001", breakout, volumes=breakout_volume, amounts=[200_000_000.0] * 61)
    rows += market_rows("sz.000002", [10.0] * 61, volumes=breakout_volume)
    rows += market_rows("sz.000003", breakout, volumes=[1000.0] * 60 + [900.0])
    rows += market_rows("sz.000004", breakout, volumes=breakout_volume, is_st=1)
    rows += market_rows("sz.000005", breakout, volumes=breakout_volume, tradestatus=0)
    rows += market_rows("sz.000006", breakout, volumes=breakout_volume, amounts=[10_000_000.0] * 61)
    rows += market_rows("sz.000007", [1.5] * 61)
    write_market(local_settings, rows)

    result = screening.run_preset(
        local_settings, "trend", {"n": 60}, names={"sh.600000": "浦发银行"}
    )

    assert result["tradeDate"] == last_dates(rows, 1)[0]
    assert result["preset"] == {"id": "trend", "label": "趋势突破"}
    assert result["params"] == {"n": 60}
    assert result["ranking"] == {
        "metric": "breakoutPct",
        "direction": "asc",
        "label": "突破幅度",
    }
    assert result["universeCount"] == 4  # 突破两只 + 未突破 + 量比不足
    assert result["total"] == 2
    assert result["returned"] == 2
    assert result["truncated"] is False
    assert [item["code"] for item in result["items"]] == ["sz.000001", "sh.600000"]
    first = result["items"][0]
    assert first["name"] == ""
    assert first["close"] == 12.0
    assert first["evidence"] == "60 日新高 +20.0%，量比 2.0"


def test_trend_n_changes_the_lookback_window(local_settings):
    screening.clear_cache()
    prices = [20.0] * 40 + [10.0] * 20 + [12.0]
    volumes = [1000.0] * 60 + [2000.0]
    write_market(local_settings, market_rows("sh.600000", prices, volumes=volumes))

    twenty = screening.run_preset(local_settings, "trend", {"n": 20})
    sixty = screening.run_preset(local_settings, "trend", {"n": 60})

    assert twenty["total"] == 1
    assert sixty["total"] == 0


def test_trend_volume_ratio_boundary_at_1(local_settings):
    screening.clear_cache()
    breakout = [10.0] * 60 + [12.0]
    rows = market_rows("sh.600000", breakout, volumes=[1000.0] * 60 + [999.0])
    rows += market_rows("sz.000001", breakout, volumes=[1000.0] * 60 + [1000.0])
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "trend", {"n": 60})

    assert result["universeCount"] == 2
    assert result["total"] == 1
    assert result["items"][0]["code"] == "sz.000001"


def test_sixty_bars_is_universe_but_not_trend(local_settings):
    screening.clear_cache()
    prices = [10.0] * 59 + [12.0]
    write_market(
        local_settings,
        market_rows("sh.600000", prices, volumes=[1000.0] * 59 + [2000.0]),
    )

    result = screening.run_preset(local_settings, "trend", {"n": 60})

    assert result["universeCount"] == 1
    assert result["total"] == 0


def test_cache_recomputes_when_trade_date_changes(local_settings, monkeypatch):
    screening.clear_cache()
    dates = iter(["2026-06-15", "2026-06-16"])
    calls: list[str] = []
    monkeypatch.setattr(ParquetStore, "latest_date", lambda self: next(dates))

    def fake_run(store, trade_date, n):
        calls.append(trade_date)
        return {"items": []}

    monkeypatch.setattr(screening, "_run_trend", fake_run)

    screening.run_preset(local_settings, "trend", {"n": 60})
    screening.run_preset(local_settings, "trend", {"n": 60})

    assert calls == ["2026-06-15", "2026-06-16"]


def test_errors_are_not_cached(local_settings, monkeypatch):
    screening.clear_cache()
    calls: list[int] = []
    monkeypatch.setattr(ParquetStore, "latest_date", lambda self: "2026-06-15")

    def boom(store, trade_date, n):
        calls.append(1)
        raise MarketDataError("broken")

    monkeypatch.setattr(screening, "_run_trend", boom)

    for _ in range(2):
        with pytest.raises(screening.MarketDataUnavailable):
            screening.run_preset(local_settings, "trend", {"n": 60})

    assert len(calls) == 2


def test_oversold_uses_defaults_and_ranks_by_drawdown(local_settings):
    screening.clear_cache()
    base = [100.0] * 60
    rows = market_rows("sh.600000", base + [85.0], opens=base + [84.0], pct_chgs=[0.0] * 60 + [1.0])
    rows += market_rows("sz.000001", base + [84.99], opens=base + [84.0], pct_chgs=[0.0] * 60 + [1.0])
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "oversold", {})

    assert result["preset"] == {"id": "oversold", "label": "超跌反弹"}
    assert result["params"] == {"n": 20, "threshold": 15}
    assert result["ranking"] == {
        "metric": "drawdownPct",
        "direction": "desc",
        "label": "回撤幅度",
    }
    assert result["universeCount"] == 2
    assert result["total"] == 2
    assert [item["code"] for item in result["items"]] == ["sz.000001", "sh.600000"]
    assert result["items"][0]["evidence"] == "20 日回撤 15.0%，今日 +1.0%"


def test_oversold_rejects_weak_stop_fall(local_settings):
    screening.clear_cache()
    base = [100.0] * 60
    rows = market_rows(
        "sh.600000",
        base + [80.0],
        opens=base + [79.0],
        pct_chgs=[0.0] * 60 + [0.0],
    )
    rows += market_rows(
        "sz.000001",
        base + [80.0],
        opens=base + [80.0],
        pct_chgs=[0.0] * 60 + [2.0],
    )
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "oversold", {"threshold": 15})

    assert result["universeCount"] == 2
    assert result["total"] == 0


def test_oversold_threshold_boundary(local_settings):
    screening.clear_cache()
    base = [100.0] * 60
    rows = market_rows(
        "sh.600000", base + [85.01], opens=base + [84.0], pct_chgs=[0.0] * 60 + [1.0]
    )
    rows += market_rows(
        "sz.000001", base + [85.0], opens=base + [84.0], pct_chgs=[0.0] * 60 + [1.0]
    )
    rows += market_rows(
        "sz.000002", base + [84.99], opens=base + [84.0], pct_chgs=[0.0] * 60 + [1.0]
    )
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "oversold", {"n": 20, "threshold": 15})

    assert result["universeCount"] == 3
    assert result["total"] == 2
    assert {item["code"] for item in result["items"]} == {"sz.000001", "sz.000002"}


def test_oversold_tie_breaks_by_amount_then_code(local_settings):
    screening.clear_cache()
    base = [100.0] * 60
    rows = market_rows(
        "sh.600000",
        base + [85.0],
        opens=base + [84.0],
        pct_chgs=[0.0] * 60 + [1.0],
        amounts=[100_000_000.0] * 61,
    )
    rows += market_rows(
        "sz.000001",
        base + [85.0],
        opens=base + [84.0],
        pct_chgs=[0.0] * 60 + [1.0],
        amounts=[200_000_000.0] * 61,
    )
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "oversold", {})

    assert result["total"] == 2
    assert [item["code"] for item in result["items"]] == ["sz.000001", "sh.600000"]


def test_volume_preset_filters_low_position_and_rank_by_ratio(local_settings):
    screening.clear_cache()
    base = [20.0] * 60
    rows = market_rows(
        "sh.600000",
        base + [10.0],
        opens=base + [9.8],
        volumes=[1000.0] * 60 + [3000.0],
        turns=[1.0] * 60 + [3.0],
        pct_chgs=[0.0] * 60 + [2.0],
    )
    rows += market_rows(
        "sz.000001",
        base + [10.0],
        opens=base + [9.8],
        volumes=[1000.0] * 60 + [2000.0],
        turns=[1.0] * 60 + [3.0],
        pct_chgs=[0.0] * 60 + [2.0],
    )
    rows += market_rows(
        "sz.000002",
        [10.0] * 60 + [20.0],
        opens=[10.0] * 60 + [19.8],
        volumes=[1000.0] * 60 + [3000.0],
        turns=[1.0] * 60 + [3.0],
        pct_chgs=[0.0] * 60 + [2.0],
    )
    rows += market_rows(
        "sz.000003",
        base + [10.0],
        opens=base + [9.8],
        volumes=[1000.0] * 60 + [3000.0],
        turns=[1.0] * 60 + [1.99],
        pct_chgs=[0.0] * 60 + [2.0],
    )
    rows += market_rows(
        "sz.000004",
        base + [10.0],
        opens=base + [9.8],
        volumes=[1000.0] * 60 + [3000.0],
        turns=[1.0] * 60 + [3.0],
        pct_chgs=[0.0] * 60 + [10.0],
    )
    rows += market_rows(
        "sz.000005",
        base + [5.0],
        opens=base + [4.9],
        volumes=[1000.0] * 60 + [3000.0],
        turns=[1.0] * 60 + [3.0],
        pct_chgs=[0.0] * 60 + [2.0],
        back_factors=[1.0] * 60 + [2.0],
    )
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "volume", {"k": 2.5})

    assert result["preset"] == {"id": "volume", "label": "放量异动"}
    assert result["params"] == {"k": 2.5}
    assert result["ranking"] == {"metric": "volumeRatio", "direction": "desc", "label": "量比"}
    assert result["universeCount"] == 6
    assert result["total"] == 1
    assert result["items"][0]["code"] == "sh.600000"
    assert result["items"][0]["evidence"] == "量比 3.0，换手 3.0%"
    assert screening.run_preset(local_settings, "volume", {"k": 3})["total"] == 1


def test_volume_position_boundary_at_30_percent(local_settings):
    screening.clear_cache()
    prices = [20.0] * 42 + [10.0] * 18 + [13.0]
    rows = market_rows(
        "sh.600000",
        prices,
        volumes=[1000.0] * 60 + [3000.0],
        turns=[1.0] * 60 + [3.0],
        pct_chgs=[0.0] * 60 + [2.0],
    )
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "volume", {"k": 2.5})

    assert result["total"] == 1


def test_volume_keeps_10_percent_move_on_chinext(local_settings):
    screening.clear_cache()
    base = [20.0] * 60
    rows = market_rows(
        "sz.300001",
        base + [10.0],
        opens=base + [9.8],
        volumes=[1000.0] * 60 + [3000.0],
        turns=[1.0] * 60 + [3.0],
        pct_chgs=[0.0] * 60 + [10.0],
    )
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "volume", {"k": 2.5})

    assert result["total"] == 1


def test_volume_tie_breaks_by_amount(local_settings):
    screening.clear_cache()
    base = [20.0] * 60
    rows = market_rows(
        "sh.600000",
        base + [10.0],
        opens=base + [9.8],
        volumes=[1000.0] * 60 + [3000.0],
        turns=[1.0] * 60 + [3.0],
        pct_chgs=[0.0] * 60 + [2.0],
        amounts=[100_000_000.0] * 61,
    )
    rows += market_rows(
        "sz.000001",
        base + [10.0],
        opens=base + [9.8],
        volumes=[1000.0] * 60 + [3000.0],
        turns=[1.0] * 60 + [3.0],
        pct_chgs=[0.0] * 60 + [2.0],
        amounts=[200_000_000.0] * 61,
    )
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "volume", {"k": 2.5})

    assert [item["code"] for item in result["items"]] == ["sz.000001", "sh.600000"]


def test_volume_keeps_non_limit_9_9_percent_on_main_board(local_settings):
    screening.clear_cache()
    base = [20.0] * 60
    rows = market_rows(
        "sh.600000",
        base + [10.0],
        opens=base + [9.8],
        volumes=[1000.0] * 60 + [3000.0],
        turns=[1.0] * 60 + [3.0],
        pct_chgs=[0.0] * 60 + [9.9],
    )
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "volume", {"k": 2.5})

    assert result["total"] == 1


def test_volume_k_boundary(local_settings):
    screening.clear_cache()
    base = [20.0] * 60
    rows = market_rows(
        "sh.600000",
        base + [10.0],
        opens=base + [9.8],
        volumes=[1000.0] * 60 + [2000.0],
        turns=[1.0] * 60 + [3.0],
        pct_chgs=[0.0] * 60 + [2.0],
    )
    write_market(local_settings, rows)

    at_two = screening.run_preset(local_settings, "volume", {"k": 2})
    at_five = screening.run_preset(local_settings, "volume", {"k": 5})

    assert at_two["total"] == 1
    assert at_five["total"] == 0


def test_value_ranks_ep_and_excludes_smallest_caps(local_settings):
    screening.clear_cache()
    rows = []
    for index, (volume, pe) in enumerate(
        [(10000, 5), (9000, 10), (8000, 20), (7000, 25), (6000, 50),
         (5000, 100), (4000, 200), (3000, 4), (2000, 3), (1000, 4)]
    ):
        rows += value_rows(f"sh.{600000 + index:06d}", volume, pe)
    write_market(local_settings, rows)

    twenty = screening.run_preset(local_settings, "value", {"pct": 20})
    thirty = screening.run_preset(local_settings, "value", {"pct": 30})

    assert twenty["preset"] == {"id": "value", "label": "低估值"}
    assert twenty["params"] == {"pct": 20, "scope": "market"}
    assert twenty["ranking"] == {"metric": "ep", "direction": "desc", "label": "E/P"}
    assert twenty["universeCount"] == 10
    assert twenty["total"] == 2
    assert [item["code"] for item in twenty["items"]] == ["sh.600000", "sh.600001"]
    assert twenty["items"][0]["evidence"] == "E/P 20.0%，PE 5.0"
    assert thirty["total"] == 3


def test_value_filters_invalid_valuation_fields(local_settings):
    screening.clear_cache()
    rows = []
    specs = [
        ("sh.600000", 10000, 5, 1, 1, 1),
        ("sh.600001", 10000, 0, 1, 1, 1),
        ("sh.600002", 10000, 2.9, 1, 1, 1),
        ("sh.600003", 10000, 3.0, 1, 1, 1),
        ("sh.600004", 10000, 5, 0, 1, 1),
        ("sh.600005", 10000, 5, 1, 0, 1),
        ("sh.600006", 10000, 4, 1, 1, 0),
        ("sh.600007", 10000, -5, 1, 1, 1),
        ("sh.600008", 10000, 5, -1, 1, 1),
        ("sh.600009", 10000, 5, 1, -1, 1),
        ("sh.600010", 10000, 6, 1, 1, 1),
    ]
    for code, volume, pe, pb, pcf, turn in specs:
        rows += value_rows(code, volume, pe, pb=pb, pcf=pcf, turn=turn)
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "value", {"pct": 30})

    assert result["universeCount"] == 11
    assert result["total"] == 2
    codes = {item["code"] for item in result["items"]}
    assert codes == {"sh.600003", "sh.600006"}
    assert all(code not in codes for code in {"sh.600001", "sh.600002", "sh.600004", "sh.600005"})


def test_value_survives_a_stock_with_missing_valuation(local_settings):
    """peTTM 为空（不是 0）时只是这只票不进结果，不能让整个方案抛异常。

    `_number(NaN)` 会变成 None，再喂给 `np.isfinite` 就是 TypeError——一只票的字段缺失
    能把整页低估值打挂，是这条用例守的坑。
    """
    screening.clear_cache()
    rows = value_rows("sh.600000", 10000, 5)
    rows += market_rows(
        "sh.600001",
        [10.0] * 60,
        volumes=[10000.0] * 60,
        turns=[1.0] * 60,
        pe_ttms=[float("nan")] * 60,
        pb_mrqs=[1.0] * 60,
        pcf_ncf_ttms=[1.0] * 60,
    )
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "value", {"pct": 20})

    assert [item["code"] for item in result["items"]] == ["sh.600000"]
    assert result["universeCount"] == 2


def test_value_cap_cutoff_uses_full_universe(local_settings):
    screening.clear_cache()
    rows = []
    for index, volume in enumerate([10000, 9000, 8000, 7000, 6000, 5000, 4000]):
        rows += value_rows(f"sh.{600000 + index:06d}", volume, [5, 10, 20, 25, 50, 100, 3][index])
    for index, volume in enumerate([3000, 2000, 1000], start=7):
        rows += value_rows(f"sh.{600000 + index:06d}", volume, 0)
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "value", {"pct": 20})

    assert result["universeCount"] == 10
    assert result["total"] == 2
    assert "sh.600006" in {item["code"] for item in result["items"]}


def test_trend_truncates_to_100_and_reports_total(local_settings, monkeypatch):
    screening.clear_cache()
    dates = [row["date"] for row in market_rows("sh.600000", [10.0] * 60 + [12.0])]
    rows: list[dict] = []
    for index in range(101):
        code = f"sh.{600000 + index:06d}"
        for day_index, trade_date in enumerate(dates):
            close = 12.0 if day_index == 60 else 10.0
            rows.append(
                {
                    "code": code,
                    "date": trade_date,
                    "open": close,
                    "close": close,
                    "volume": 2000.0 if day_index == 60 else 1000.0,
                    "amount": 100_000_000.0,
                    "turn": 1.0,
                    "pctChg": 0.0,
                    "isST": 0,
                    "tradestatus": 1,
                    "adjClose": close,
                    "adjHigh": close,
                    "adjLow": close,
                    "back_factor": 1.0,
                    "peTTM": 10.0,
                    "pbMRQ": 1.0,
                    "pcfNcfTTM": 1.0,
                }
            )
    frame = pd.DataFrame(rows)
    trade_date = dates[-1]
    monkeypatch.setattr(ParquetStore, "latest_date", lambda self: trade_date)
    monkeypatch.setattr(ParquetStore, "window_frame", lambda self, end_date, lookback: frame)

    result = screening.run_preset(local_settings, "trend", {"n": 60})

    assert result["universeCount"] == 101
    assert result["total"] == 101
    assert result["returned"] == 100
    assert result["truncated"] is True
    assert result["items"][0]["code"] == "sh.600000"
    assert result["items"][-1]["code"] == "sh.600099"


# --- 均线到线（04 号票）：判定复用 signals.touch_type，方向按四态而非收盘侧 ---

FLAT = [(10.0, 10.0, 10.0, 10.0)] * 60


def ohlc_rows(code: str, bars: list[tuple[float, float, float, float]], **kwargs) -> list[dict]:
    """按 (开, 高, 低, 收) 造行：用来摆出「振幅盖住均线」与「跳空」两种情形。"""
    return market_rows(
        code,
        [bar[3] for bar in bars],
        opens=[bar[0] for bar in bars],
        highs=[bar[1] for bar in bars],
        lows=[bar[2] for bar in bars],
        **kwargs,
    )


FOUR_STATES = {
    "sh.600001": ((9.5, 10.5, 9.4, 10.5), "cross_up"),
    "sh.600002": ((10.5, 10.6, 9.5, 9.6), "cross_down"),
    "sh.600003": ((9.6, 10.2, 9.5, 9.9), "touch_up"),
    "sh.600004": ((10.4, 10.5, 10.0, 10.2), "touch_down"),
}


def write_four_states(settings) -> None:
    rows: list[dict] = []
    for code, (last_bar, _) in FOUR_STATES.items():
        rows += ohlc_rows(code, FLAT + [last_bar])
    write_market(settings, rows)


def test_ma_touch_ranks_close_above_first_then_amount_then_code(local_settings):
    screening.clear_cache()
    write_four_states(local_settings)

    result = screening.run_preset(local_settings, "ma_touch", {"window": 5, "side": "any"})

    assert result["preset"] == {"id": "ma_touch", "label": "均线到线"}
    assert result["params"] == {"window": 5, "side": "any"}
    assert result["ranking"] == {
        "metric": "deviationPct",
        "direction": "asc",
        "label": "贴近均线",
        "note": "收盘站上优先",
    }
    assert result["universeCount"] == 4
    assert result["total"] == 4
    # 收盘站上（10.5 与 10.2）优先，同组内成交额相同则按代码升序
    assert [item["code"] for item in result["items"]] == [
        "sh.600001",
        "sh.600004",
        "sh.600002",
        "sh.600003",
    ]
    first = result["items"][0]
    assert first["ma"] == 10.1
    assert first["deviationPct"] == 3.96
    assert first["touchType"] == "cross_up"
    assert first["evidence"] == "MA5 上穿，收盘 +4.0%"
    assert {item["code"]: item["touchType"] for item in result["items"]} == {
        code: touch for code, (_, touch) in FOUR_STATES.items()
    }


@pytest.mark.parametrize(
    ("side", "expected"),
    [
        ("up", {"sh.600001", "sh.600003"}),
        ("down", {"sh.600002", "sh.600004"}),
    ],
)
def test_ma_touch_side_filter_follows_four_states(local_settings, side, expected):
    """方向看当日与均线的关系，不看收盘落在哪一侧：下探回升（收盘在上方）不算向上。"""
    screening.clear_cache()
    write_four_states(local_settings)

    result = screening.run_preset(local_settings, "ma_touch", {"window": 5, "side": side})

    assert {item["code"] for item in result["items"]} == expected
    assert result["total"] == len(expected)


def test_ma_touch_defaults_to_ma20_and_any_side(local_settings):
    screening.clear_cache()
    write_four_states(local_settings)

    result = screening.run_preset(local_settings, "ma_touch", {})

    assert result["params"] == {"window": 20, "side": "any"}
    # MA20 = (10×19 + 10.5)/20 = 10.025 → (10.5 − 10.025)/10.025 = +4.74%
    assert result["items"][0]["evidence"] == "MA20 上穿，收盘 +4.7%"
    assert result["items"][0]["ma"] == 10.025
    assert result["items"][0]["deviationPct"] == 4.74


def test_ma_touch_catches_gap_through_the_line(local_settings):
    """整个振幅落在均线一侧时，只能靠「昨收 vs 昨日均线」认出跳空穿越。"""
    screening.clear_cache()
    rows = ohlc_rows("sh.600001", FLAT + [(10.8, 11.0, 10.6, 11.0)])  # 高低价都在 MA5=10.2 上方
    rows += ohlc_rows("sh.600002", FLAT + [(9.2, 9.4, 9.0, 9.0)])  # 高低价都在 MA5=9.8 下方
    write_market(local_settings, rows)

    result = screening.run_preset(local_settings, "ma_touch", {"window": 5})

    assert {item["code"]: item["touchType"] for item in result["items"]} == {
        "sh.600001": "cross_up",
        "sh.600002": "cross_down",
    }


def test_ma_touch_gap_up_then_dip_is_counted_down(local_settings):
    """跳空高开后当日下探均线：开盘在上方 → 下探回升，不能当上探未过。"""
    screening.clear_cache()
    write_market(local_settings, ohlc_rows("sh.600001", FLAT + [(10.9, 11.0, 10.05, 10.5)]))

    down = screening.run_preset(local_settings, "ma_touch", {"window": 5, "side": "down"})
    up = screening.run_preset(local_settings, "ma_touch", {"window": 5, "side": "up"})

    assert [item["touchType"] for item in down["items"]] == ["touch_down"]
    assert up["total"] == 0


def test_ma_touch_skips_insufficient_history(local_settings):
    """MA60 需要 61 根（当日 + 昨日）；只有 60 根的按数据不足跳过，不拿部分窗口凑。"""
    screening.clear_cache()
    grid = [row["date"] for row in market_rows("sh.600001", [10.0] * 61)]
    # 上市日期错开，让三只票的最后一根都落在同一个交易日
    rows = ohlc_rows("sh.600001", FLAT + [(9.5, 10.5, 9.4, 10.5)], start=grid[0])  # 61 根
    rows += ohlc_rows("sh.600002", FLAT[1:] + [(9.5, 10.5, 9.4, 10.5)], start=grid[1])  # 60 根
    rows += ohlc_rows("sh.600003", FLAT[31:] + [(9.5, 10.5, 9.4, 10.5)], start=grid[31])  # 30 根
    write_market(local_settings, rows)

    short = screening.run_preset(local_settings, "ma_touch", {"window": 5})
    long = screening.run_preset(local_settings, "ma_touch", {"window": 60})

    assert short["universeCount"] == 2
    assert {item["code"] for item in short["items"]} == {"sh.600001", "sh.600002"}
    assert long["universeCount"] == 2
    assert [item["code"] for item in long["items"]] == ["sh.600001"]


def test_ma_touch_truncates_to_100_and_reports_total(local_settings, monkeypatch):
    screening.clear_cache()
    dates = [row["date"] for row in market_rows("sh.600000", [10.0] * 61)]
    rows: list[dict] = []
    for index in range(101):
        code = f"sh.{600000 + index:06d}"
        for trade_date in dates:
            is_last = trade_date == dates[-1]
            close = 10.5 if is_last else 10.0
            rows.append(
                {
                    "code": code,
                    "date": trade_date,
                    "open": 9.5 if is_last else 10.0,
                    "high": close,
                    "low": 9.4 if is_last else 10.0,
                    "close": close,
                    "volume": 1000.0,
                    "amount": 100_000_000.0,
                    "turn": 1.0,
                    "pctChg": 0.0,
                    "isST": 0,
                    "tradestatus": 1,
                    "adjClose": close,
                    "adjHigh": close,
                    "adjLow": 9.4 if is_last else 10.0,
                    "back_factor": 1.0,
                    "peTTM": 10.0,
                    "pbMRQ": 1.0,
                    "pcfNcfTTM": 1.0,
                }
            )
    frame = pd.DataFrame(rows)
    monkeypatch.setattr(ParquetStore, "latest_date", lambda self: dates[-1])
    monkeypatch.setattr(ParquetStore, "window_frame", lambda self, end_date, lookback: frame)

    result = screening.run_preset(local_settings, "ma_touch", {"window": 5})

    assert result["universeCount"] == 101
    assert result["total"] == 101
    assert result["returned"] == 100
    assert result["truncated"] is True
    assert result["items"][0]["code"] == "sh.600000"
    assert result["items"][-1]["code"] == "sh.600099"


def test_ma_touch_and_snapshot_agree_on_ma_and_touch_type(local_settings):
    """跨模块断言：「盘中方向」全仓库只有一份口径，分叉必须在这里变红。

    三条均线都跑（MA5 / MA20 / MA60）：只跑短窗口会漏掉「多取一天算昨日均线」这条最容易分叉的路径。
    """
    screening.clear_cache()
    ma_position.clear_cache()
    rows = ohlc_rows("sh.600001", FLAT + [(9.5, 10.5, 9.4, 10.5)])  # cross_up
    rows += ohlc_rows("sh.600002", FLAT + [(10.5, 10.6, 9.5, 9.6)])  # cross_down
    rows += ohlc_rows("sh.600003", FLAT + [(9.6, 10.2, 9.5, 9.9)])  # touch_up
    rows += ohlc_rows("sh.600004", FLAT + [(10.4, 10.5, 10.0, 10.2)])  # touch_down
    rows += ohlc_rows("sh.600005", FLAT + [(10.8, 11.0, 10.6, 11.0)])  # 跳空上穿
    rows += ohlc_rows("sh.600006", FLAT + [(10.9, 11.0, 10.05, 10.5)])  # 跳空后下探回升
    rows += ohlc_rows("sh.600007", FLAT + [(10.0, 10.0, 10.0, 10.0)])  # 完全没碰到
    write_market(local_settings, rows)
    codes = [f"sh.60000{index}" for index in range(1, 8)]

    for window_size in (5, 20, 60):
        result = screening.run_preset(local_settings, "ma_touch", {"window": window_size})
        screened = {item["code"]: item for item in result["items"]}
        for code in codes:
            item = ma_position.snapshot(local_settings, code=code)["items"][0]
            reading = {row["window"]: row for row in item["mas"]}[window_size]
            if reading["touchType"] in (None, "none"):
                assert code not in screened, f"{code} 快照未到线，筛选却命中"
                continue
            assert screened[code]["touchType"] == reading["touchType"], code
            assert screened[code]["ma"] == reading["ma"], code
            assert screened[code]["deviationPct"] == reading["deviationPct"], code
