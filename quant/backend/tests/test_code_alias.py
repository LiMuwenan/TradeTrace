# -*- coding: utf-8 -*-
"""换码代码映射：manual 优先级、自动识别簇、主代码选择、成环防御与刷新幂等。"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest

from app.storage import code_alias, meta_db
from app.storage.parquet_store import ParquetStore
from factories import market_rows, write_market

MANUAL = {
    "sz.300114": "sz.302132",
    "sz.000043": "sz.001914",
    "sz.000022": "sz.001872",
    "sh.600849": "sh.601607",
}


def _conn(settings) -> sqlite3.Connection:
    return meta_db.connect(settings.meta_dir, settings.timezone)


def _refresh(settings):
    return code_alias.refresh_code_aliases(settings.meta_dir, settings.parquet_dir)


def _copies(rows: list[dict], code: str, sl: slice | None = None) -> list[dict]:
    chosen = rows if sl is None else rows[sl]
    return [{**row, "code": code} for row in chosen]


def _next_weekday(day_text: str) -> str:
    day = date.fromisoformat(day_text) + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day.isoformat()


def test_schema_creates_code_alias_table_with_constraints(tmp_path):
    conn = meta_db.connect(tmp_path / "meta")
    columns = [row["name"] for row in conn.execute("PRAGMA table_info(code_alias)")]
    assert columns == ["alias_code", "master_code", "source", "updated_at"]

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO code_alias VALUES ('sz.000001', 'sz.000002', 'other', '2026-01-01')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO code_alias VALUES ('sz.000001', 'sz.000001', 'manual', '2026-01-01')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO code_alias VALUES ('sz.000001', NULL, 'manual', '2026-01-01')")


def test_refresh_seeds_four_manual_aliases_idempotently(local_settings):
    first = _refresh(local_settings)
    conn = _conn(local_settings)
    rows = code_alias.list_aliases(conn)
    conn.close()

    assert {row.alias_code: row.master_code for row in rows} == MANUAL
    assert {row.source for row in rows} == {"manual"}
    assert all(row.updated_at for row in rows)
    assert first.manual_rows == 4
    assert first.auto_rows == 0
    assert first.clusters == 0

    second = _refresh(local_settings)
    conn = _conn(local_settings)
    again = code_alias.list_aliases(conn)
    conn.close()
    assert second == first
    assert again == rows  # 重复刷新不产生重复行，也不改写时间戳


def test_auto_detects_identical_codes_with_250_overlap_days(local_settings):
    rows = market_rows("sz.000001", [10.0] * 250, start="2025-01-06", volumes=[500.0] * 250)
    rows += _copies(rows, "sz.000002")
    rows += market_rows("sz.000003", [11.0] * 250, start="2025-01-06", volumes=[600.0] * 250)
    write_market(local_settings, rows)

    result = _refresh(local_settings)
    conn = _conn(local_settings)
    mapping = code_alias.read_alias_map(conn)
    auto_rows = [row for row in code_alias.list_aliases(conn) if row.source == "auto"]
    conn.close()

    assert mapping == {**MANUAL, "sz.000001": "sz.000002"}
    assert [(row.alias_code, row.master_code) for row in auto_rows] == [
        ("sz.000001", "sz.000002")
    ]
    assert result.auto_rows == 1
    assert result.clusters == 1
    assert result.manual_rows == 4


def test_auto_does_not_detect_pairs_with_249_overlap_days(local_settings):
    rows = market_rows("sz.000001", [10.0] * 249, start="2025-01-06", volumes=[500.0] * 249)
    rows += _copies(rows, "sz.000002")
    write_market(local_settings, rows)

    result = _refresh(local_settings)
    conn = _conn(local_settings)
    mapping = code_alias.read_alias_map(conn)
    conn.close()

    assert result.auto_rows == 0
    assert mapping == MANUAL


def _identical_pair_with_tampered_row(tamper) -> list[dict]:
    rows = market_rows("sz.000001", [10.0] * 250, start="2025-01-06", volumes=[500.0] * 250)
    rows += _copies(rows, "sz.000002")
    tamper(rows)
    return rows


@pytest.mark.parametrize(
    "tamper",
    [
        lambda rows: rows[10].update({"close": 10.5}),
        lambda rows: (rows[10].update({"volume": 0.0}), rows[260].update({"volume": 0.0})),
        lambda rows: (rows[10].update({"volume": None}), rows[260].update({"volume": None})),
        lambda rows: rows[10].update({"volume": 999.0}),
    ],
    ids=["close_differs", "zero_volume", "null_volume", "volume_differs"],
)
def test_auto_rejects_pairs_that_differ_on_any_overlap_day(local_settings, tamper):
    write_market(local_settings, _identical_pair_with_tampered_row(tamper))

    result = _refresh(local_settings)

    assert result.auto_rows == 0
    conn = _conn(local_settings)
    assert code_alias.read_alias_map(conn) == MANUAL
    conn.close()


def test_master_prefers_code_with_latest_max_date(local_settings):
    base = market_rows("sz.000001", [10.0] * 260, start="2025-01-06", volumes=[500.0] * 260)
    rows = _copies(base, "sz.000009", slice(0, 250))  # 字典序更大但行情更早结束
    rows += base
    write_market(local_settings, rows)

    _refresh(local_settings)
    conn = _conn(local_settings)
    mapping = code_alias.read_alias_map(conn)
    conn.close()

    assert mapping == {**MANUAL, "sz.000009": "sz.000001"}


def test_master_tie_breaks_by_lexicographically_larger_code(local_settings):
    rows = market_rows("sz.000001", [10.0] * 250, start="2025-01-06", volumes=[500.0] * 250)
    rows += _copies(rows, "sz.000005")
    write_market(local_settings, rows)

    _refresh(local_settings)
    conn = _conn(local_settings)
    mapping = code_alias.read_alias_map(conn)
    conn.close()

    assert mapping == {**MANUAL, "sz.000001": "sz.000005"}


def test_transitive_overlaps_merge_into_one_cluster(local_settings):
    base = market_rows("sz.000002", [10.0] * 300, start="2025-01-06", volumes=[500.0] * 300)
    rows = _copies(base, "sz.000001", slice(0, 250))
    rows += base
    rows += _copies(base, "sz.000003", slice(50, 300))  # 与 sz.000001 只重叠 200 天
    write_market(local_settings, rows)

    result = _refresh(local_settings)
    conn = _conn(local_settings)
    mapping = code_alias.read_alias_map(conn)
    conn.close()

    assert mapping == {**MANUAL, "sz.000001": "sz.000003", "sz.000002": "sz.000003"}
    assert result.clusters == 1
    assert result.auto_rows == 2


def test_manual_mapping_is_not_overridden_by_auto(local_settings):
    # sz.300114 行情更晚结束，若纯按 auto 规则会被选为主代码
    base = market_rows("sz.302132", [10.0] * 300, start="2025-01-06", volumes=[500.0] * 300)
    rows = _copies(base, "sz.300114", slice(0, 300))
    rows += base
    rows += _copies(base, "sz.300115", slice(0, 300))
    write_market(local_settings, rows)

    result = _refresh(local_settings)
    conn = _conn(local_settings)
    rows_db = {row.alias_code: row for row in code_alias.list_aliases(conn)}
    conn.close()

    assert rows_db["sz.300114"].master_code == "sz.302132"
    assert rows_db["sz.300114"].source == "manual"
    assert "sz.302132" not in rows_db
    assert rows_db["sz.300115"].master_code == "sz.302132"
    assert rows_db["sz.300115"].source == "auto"
    assert result.auto_rows == 1


def test_refresh_replaces_stale_auto_mapping_without_cycles(local_settings):
    base = market_rows("sz.000001", [10.0] * 260, start="2025-01-06", volumes=[500.0] * 260)
    rows = base + _copies(base, "sz.000002", slice(0, 250))
    write_market(local_settings, rows)

    _refresh(local_settings)
    conn = _conn(local_settings)
    assert code_alias.read_alias_map(conn) == {**MANUAL, "sz.000002": "sz.000001"}
    conn.close()

    # 给 sz.000002 补出更晚的行情，主代码应翻转为 sz.000002，旧映射必须被替换
    extension = market_rows(
        "sz.000002",
        [10.0] * 20,
        start=_next_weekday(base[-1]["date"]),
        volumes=[500.0] * 20,
    )
    write_market(local_settings, extension)

    result = _refresh(local_settings)
    conn = _conn(local_settings)
    mapping = code_alias.read_alias_map(conn)
    aliases = [row for row in code_alias.list_aliases(conn) if row.source == "auto"]
    conn.close()

    assert mapping == {**MANUAL, "sz.000001": "sz.000002"}
    assert [(row.alias_code, row.master_code) for row in aliases] == [
        ("sz.000001", "sz.000002")
    ]
    assert result.auto_rows == 1


def test_cyclic_rows_in_table_are_never_resolved_into_a_cycle(local_settings):
    conn = _conn(local_settings)
    for alias, master in [("sz.000001", "sz.000002"), ("sz.000002", "sz.000001")]:
        conn.execute(
            "INSERT INTO code_alias (alias_code, master_code, source, updated_at) "
            "VALUES (?, ?, 'auto', '2026-01-01T00:00:00+08:00')",
            (alias, master),
        )
    assert code_alias.read_alias_map(conn) == {}
    conn.close()

    _refresh(local_settings)  # 空行情：旧 auto 行被清掉，只剩 manual
    conn = _conn(local_settings)
    mapping = code_alias.read_alias_map(conn)
    sources = {row.source for row in code_alias.list_aliases(conn)}
    conn.close()

    assert mapping == MANUAL
    assert sources == {"manual"}


def test_ensure_builds_aliases_only_when_table_is_empty(local_settings, monkeypatch):
    calls: list[int] = []
    original = ParquetStore.identical_history_pairs

    def spy(self, **kwargs):
        calls.append(1)
        return original(self, **kwargs)

    monkeypatch.setattr(ParquetStore, "identical_history_pairs", spy)

    assert code_alias.ensure_code_aliases(local_settings.meta_dir, local_settings.parquet_dir)
    assert len(calls) == 1
    assert not code_alias.ensure_code_aliases(local_settings.meta_dir, local_settings.parquet_dir)
    assert len(calls) == 1


def test_load_alias_map_and_merged_read_end_to_end(local_settings):
    rows = market_rows("sz.302132", [10.0, 11.0], start="2025-01-06", volumes=[100.0] * 2)
    rows += market_rows("sz.300114", [20.0, 21.0], start="2025-01-06", volumes=[200.0] * 2)
    write_market(local_settings, rows)
    _refresh(local_settings)

    aliases = code_alias.load_alias_map(local_settings.meta_dir)
    frame = ParquetStore(local_settings.parquet_dir).merged_range_frame(
        "2025-01-06", "2025-01-07", ["code", "date", "close"], aliases
    )

    assert list(frame["code"]) == ["sz.302132", "sz.302132"]
    assert list(frame["close"]) == [10.0, 11.0]
