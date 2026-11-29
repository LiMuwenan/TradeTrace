# -*- coding: utf-8 -*-
"""股票筛选：横截面窗口读取、趋势/超跌/放量方案与缓存。"""
from __future__ import annotations

import pandas as pd
import pytest

from app.services import screening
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
    assert twenty["params"] == {"pct": 20}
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
