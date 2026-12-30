# -*- coding: utf-8 -*-
"""行情存储层区间批量读取：日期边界、列裁剪、代码归一与换码合并。"""
from __future__ import annotations

import pandas as pd
import pytest

from app.storage.parquet_store import ParquetStore
from app.storage.schema import STORE_COLUMNS
from factories import market_rows, write_market


def test_range_frame_includes_both_boundaries_across_year_files(local_settings):
    rows = market_rows("sh.600000", [10, 11, 12, 13, 14], start="2025-12-29")
    write_market(local_settings, rows)
    assert {row["date"][:4] for row in rows} == {"2025", "2026"}

    store = ParquetStore(local_settings.parquet_dir)
    frame = store.range_frame("2025-12-30", "2026-01-01", ["date", "code", "close"])

    assert list(frame.columns) == ["date", "code", "close"]
    assert list(frame["date"]) == ["2025-12-30", "2025-12-31", "2026-01-01"]
    assert list(frame["close"]) == [11.0, 12.0, 13.0]
    assert set(frame["code"]) == {"sh.600000"}


def test_range_frame_defaults_to_all_store_columns(local_settings):
    rows = market_rows("sh.600000", [10, 11], start="2026-03-02")
    write_market(local_settings, rows)

    frame = ParquetStore(local_settings.parquet_dir).range_frame("2026-03-01", "2026-03-31")

    assert list(frame.columns) == list(STORE_COLUMNS)
    assert len(frame) == 2


def test_range_frame_returns_only_requested_columns(local_settings):
    rows = market_rows("sh.600000", [10, 11], start="2026-03-02")
    write_market(local_settings, rows)

    frame = ParquetStore(local_settings.parquet_dir).range_frame(
        "2026-03-02", "2026-03-03", ["volume", "date", "close"]
    )

    assert list(frame.columns) == ["volume", "date", "close"]


def test_range_frame_rejects_unknown_column_with_clear_error(local_settings):
    write_market(local_settings, market_rows("sh.600000", [10, 11], start="2026-03-02"))
    store = ParquetStore(local_settings.parquet_dir)

    with pytest.raises(ValueError, match="no_such_column"):
        store.range_frame("2026-03-02", "2026-03-03", ["code", "no_such_column"])


def test_range_frame_rejects_inverted_or_malformed_range(local_settings):
    store = ParquetStore(local_settings.parquet_dir)

    with pytest.raises(ValueError, match="startDate"):
        store.range_frame("2026-03-05", "2026-03-01", ["close"])
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        store.range_frame("2026/03/01", "2026-03-05", ["close"])


def test_range_frame_is_sorted_by_normalized_code_then_date(local_settings):
    rows = market_rows("000002", [20], start="2026-03-02")
    rows += market_rows("600000", [10, 11], start="2026-03-02")
    write_market(local_settings, rows)

    frame = ParquetStore(local_settings.parquet_dir).range_frame(
        "2026-03-02", "2026-03-03", ["code", "date", "close"]
    )

    assert list(frame["code"]) == ["sh.600000", "sh.600000", "sz.000002"]
    assert list(frame["date"]) == ["2026-03-02", "2026-03-03", "2026-03-02"]


def test_range_frame_empty_store_and_empty_range(local_settings, tmp_path):
    empty_store = ParquetStore(tmp_path / "no-parquet")
    empty = empty_store.range_frame("2026-01-01", "2026-01-31", ["code", "date", "close"])
    assert isinstance(empty, pd.DataFrame)
    assert empty.empty and list(empty.columns) == ["code", "date", "close"]

    write_market(local_settings, market_rows("sh.600000", [10, 11], start="2024-01-02"))
    frame = ParquetStore(local_settings.parquet_dir).range_frame(
        "2026-01-01", "2026-01-31", ["code", "date", "close"]
    )
    assert frame.empty and list(frame.columns) == ["code", "date", "close"]


def _parallel_rows() -> list[dict]:
    """主代码 sz.302132 走 5 天，别名 sz.300114 晚一天开始、走 6 天。"""
    rows = market_rows(
        "sz.302132", [10.0, 11.0, 12.0, 13.0, 14.0], start="2025-01-06", volumes=[100.0] * 5
    )
    rows += market_rows(
        "sz.300114",
        [100.0, 101.0, 102.0, 103.0, 104.0, 105.0],
        start="2025-01-07",
        volumes=[200.0] * 6,
    )
    return rows


def test_merged_range_prefers_master_row_and_keeps_alias_only_rows(local_settings):
    write_market(local_settings, _parallel_rows())
    store = ParquetStore(local_settings.parquet_dir)

    frame = store.merged_range_frame(
        "2025-01-01",
        "2025-01-31",
        ["code", "date", "close", "volume"],
        {"sz.300114": "sz.302132"},
    )

    assert list(frame.columns) == ["code", "date", "close", "volume"]
    assert len(frame) == 7
    assert set(frame["code"]) == {"sz.302132"}
    assert list(frame["date"]) == [
        "2025-01-06",
        "2025-01-07",
        "2025-01-08",
        "2025-01-09",
        "2025-01-10",
        "2025-01-13",
        "2025-01-14",
    ]
    # 重叠日保留主代码行（close 10~14，volume 100），别名独占日保留别名数值
    assert list(frame["close"]) == [10.0, 11.0, 12.0, 13.0, 14.0, 104.0, 105.0]
    assert list(frame["volume"]) == [100.0, 100.0, 100.0, 100.0, 100.0, 200.0, 200.0]
    assert not frame.duplicated(subset=["code", "date"]).any()


def test_merged_range_is_unique_when_two_aliases_hit_same_master_day(local_settings):
    rows = market_rows("sz.300114", [100.0], start="2025-01-06")
    rows += market_rows("sz.300115", [200.0], start="2025-01-06")
    write_market(local_settings, rows)
    store = ParquetStore(local_settings.parquet_dir)

    frame = store.merged_range_frame(
        "2025-01-06",
        "2025-01-06",
        ["code", "date", "close"],
        {"sz.300114": "sz.302132", "sz.300115": "sz.302132"},
    )

    assert len(frame) == 1
    assert frame.iloc[0]["code"] == "sz.302132"
    assert frame.iloc[0]["date"] == "2025-01-06"


def test_merged_range_without_aliases_matches_raw_rows(local_settings):
    write_market(local_settings, _parallel_rows())
    store = ParquetStore(local_settings.parquet_dir)
    cols = ["code", "date", "close"]

    raw = store.range_frame("2025-01-01", "2025-01-31", cols)
    merged = store.merged_range_frame("2025-01-01", "2025-01-31", cols, None)

    pd.testing.assert_frame_equal(merged, raw)
