# -*- coding: utf-8 -*-
"""策略/策略版本存储与内置基准种子（04 号票）。

覆盖：表结构与默认值、内置种子配置与幂等（重启不覆盖已有版本）、
只读查询 `list_strategies` / `get_strategy_version`、旧 meta.db 兼容升级。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

import pytest

from app.backtest.strategy_config import validate_strategy_config
from app.storage import strategy_store
from app.storage.meta_db import connect, now_iso

BUILTIN_NAME = "内置基准：反转动量价值"


def _meta_dir(tmp_path):
    return tmp_path / "meta"


def _rows(meta_dir, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    conn = connect(meta_dir)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 表结构与默认值
# ---------------------------------------------------------------------------


def test_strategy_tables_exist_with_expected_columns_and_constraints(tmp_path):
    meta_dir = _meta_dir(tmp_path)
    conn = connect(meta_dir)
    try:
        strategy_columns = {row["name"] for row in conn.execute("PRAGMA table_info(strategy)")}
        assert {
            "id",
            "name",
            "builtin",
            "status",
            "active_version_id",
            "enabled",
            "notify_enabled",
            "created_at",
            "updated_at",
        } <= strategy_columns

        version_info = {row["name"]: row for row in conn.execute("PRAGMA table_info(strategy_version)")}
        assert {
            "id",
            "strategy_id",
            "version_no",
            "config_json",
            "note",
            "created_at",
        } <= set(version_info)

        indexes = conn.execute("PRAGMA index_list(strategy_version)").fetchall()
        indexed_columns = []
        for index in indexes:
            info = conn.execute(f"PRAGMA index_info('{index['name']}')").fetchall()
            indexed_columns.append([column["name"] for column in info])
        assert ["strategy_id"] in indexed_columns

        # 默认值：builtin=0 / status='draft' / active_version_id 为空 / enabled=0 / notify_enabled=0
        now = now_iso()
        cursor = conn.execute(
            "INSERT INTO strategy (name, created_at, updated_at) VALUES (?, ?, ?)",
            ("默认值检查", now, now),
        )
        row = conn.execute("SELECT * FROM strategy WHERE id = ?", (cursor.lastrowid,)).fetchone()
        assert row["builtin"] == 0
        assert row["status"] == "draft"
        assert row["active_version_id"] is None
        assert row["enabled"] == 0
        assert row["notify_enabled"] == 0

        # UNIQUE(strategy_id, version_no)
        conn.execute(
            "INSERT INTO strategy_version (strategy_id, version_no, config_json, created_at) VALUES (?, 1, '{}', ?)",
            (row["id"], now),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO strategy_version (strategy_id, version_no, config_json, created_at) VALUES (?, 1, '{}', ?)",
                (row["id"], now),
            )
        # 外键引用 strategy.id
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO strategy_version (strategy_id, version_no, config_json, created_at) VALUES (99999, 1, '{}', ?)",
                (now,),
            )
    finally:
        conn.close()


def test_new_tables_do_not_break_existing_meta_db_initialization(tmp_path):
    meta_dir = _meta_dir(tmp_path)
    meta_dir.mkdir(parents=True)
    db_file = meta_dir / "meta.db"
    legacy = sqlite3.connect(db_file)
    legacy.execute("CREATE TABLE watchlist (code TEXT PRIMARY KEY, name TEXT, kind TEXT, added_at TEXT, sort_order INTEGER)")
    legacy.execute("INSERT INTO watchlist VALUES ('sh.600000', '浦发银行', 'stock', '2026-01-01T00:00:00+08:00', 1)")
    legacy.commit()
    legacy.close()

    conn = connect(meta_dir)
    try:
        tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"strategy", "strategy_version", "alert_rule", "watchlist"} <= tables
        preserved = conn.execute("SELECT name FROM watchlist WHERE code = 'sh.600000'").fetchone()
        assert preserved["name"] == "浦发银行"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 内置基准种子
# ---------------------------------------------------------------------------


def test_ensure_builtin_strategy_inserts_seed_rows(tmp_path):
    meta_dir = _meta_dir(tmp_path)

    strategy_id = strategy_store.ensure_builtin_strategy(meta_dir)

    assert isinstance(strategy_id, int)
    strategies = _rows(meta_dir, "SELECT * FROM strategy")
    assert len(strategies) == 1
    row = strategies[0]
    assert row["id"] == strategy_id
    assert row["name"] == BUILTIN_NAME
    assert row["builtin"] == 1
    assert row["status"] == "draft"
    assert row["enabled"] == 0
    assert row["notify_enabled"] == 0
    for column in ("created_at", "updated_at"):
        parsed = datetime.fromisoformat(row[column])
        assert parsed.tzinfo is not None
    assert row["active_version_id"] is not None

    versions = _rows(meta_dir, "SELECT * FROM strategy_version")
    assert len(versions) == 1
    version = versions[0]
    assert version["id"] == row["active_version_id"]
    assert version["strategy_id"] == strategy_id
    assert version["version_no"] == 1

    config = json.loads(version["config_json"])
    assert config == {
        "schemaVersion": 1,
        "name": BUILTIN_NAME,
        "universe": {
            "type": "all",
            "hardFilter": {
                "enabled": True,
                "minAmount": 50_000_000,
                "minClose": 2,
                "minBars": 60,
                "excludeST": True,
            },
        },
        "factors": [
            {"id": "reversal_20", "weight": 1, "direction": -1, "params": {"window": 20}},
            {"id": "momentum_60", "weight": 1, "direction": 1, "params": {"window": 60}},
            {"id": "ep", "weight": 1, "direction": 1, "params": {}},
        ],
        "filters": [],
        "rebalance": {"freq": "everyNDays", "n": 20},
        "portfolio": {"topN": 20, "weightMethod": "equal", "maxWeight": None},
    }
    # 种子配置本身必须通过配置校验
    validate_strategy_config(config)


def test_ensure_builtin_strategy_is_idempotent_and_never_overwrites(tmp_path):
    meta_dir = _meta_dir(tmp_path)

    first = strategy_store.ensure_builtin_strategy(meta_dir)
    second = strategy_store.ensure_builtin_strategy(meta_dir)
    assert first == second

    # 模拟 S2 未来在内置策略后追加 v2：再次「启动」不得覆盖或新增版本
    conn = connect(meta_dir)
    try:
        original = conn.execute("SELECT config_json FROM strategy_version WHERE version_no = 1").fetchone()[
            "config_json"
        ]
        now = now_iso()
        conn.execute(
            "INSERT INTO strategy_version (strategy_id, version_no, config_json, note, created_at) VALUES (?, 2, ?, ?, ?)",
            (first, '{"schemaVersion":1,"marker":"user-v2"}', "未来版本", now),
        )
    finally:
        conn.close()

    third = strategy_store.ensure_builtin_strategy(meta_dir)
    assert third == first

    strategies = _rows(meta_dir, "SELECT * FROM strategy")
    assert len(strategies) == 1
    versions = _rows(meta_dir, "SELECT * FROM strategy_version ORDER BY version_no")
    assert [row["version_no"] for row in versions] == [1, 2]
    assert versions[0]["config_json"] == original
    assert json.loads(versions[1]["config_json"]) == {"schemaVersion": 1, "marker": "user-v2"}


# ---------------------------------------------------------------------------
# 只读查询
# ---------------------------------------------------------------------------


def test_list_strategies_returns_versions_desc_and_latest_version(tmp_path):
    meta_dir = _meta_dir(tmp_path)
    builtin_id = strategy_store.ensure_builtin_strategy(meta_dir)
    conn = connect(meta_dir)
    try:
        now = now_iso()
        v2 = conn.execute(
            "INSERT INTO strategy_version (strategy_id, version_no, config_json, created_at) VALUES (?, 2, '{}', ?)",
            (builtin_id, now),
        ).lastrowid
        other = conn.execute(
            "INSERT INTO strategy (name, builtin, status, created_at, updated_at) VALUES (?, 0, 'draft', ?, ?)",
            ("用户策略", now, now),
        ).lastrowid
        other_v1 = conn.execute(
            "INSERT INTO strategy_version (strategy_id, version_no, config_json, created_at) VALUES (?, 1, '{}', ?)",
            (other, now),
        ).lastrowid
    finally:
        conn.close()

    items = strategy_store.list_strategies(meta_dir)

    assert [item["id"] for item in items] == [builtin_id, other]
    builtin = items[0]
    assert builtin["name"] == BUILTIN_NAME
    assert builtin["builtin"] is True
    assert builtin["status"] == "draft"
    assert builtin["latestVersionId"] == v2
    assert [v["versionNo"] for v in builtin["versions"]] == [2, 1]
    assert builtin["versions"][0]["id"] == v2
    assert set(builtin["versions"][0]) == {"id", "versionNo", "createdAt"}

    user_strategy = items[1]
    assert user_strategy["builtin"] is False
    assert user_strategy["latestVersionId"] == other_v1
    assert [v["id"] for v in user_strategy["versions"]] == [other_v1]

    # 策略没有任何版本时 latestVersionId 为 null
    conn = connect(meta_dir)
    try:
        now = now_iso()
        empty_id = conn.execute(
            "INSERT INTO strategy (name, builtin, status, created_at, updated_at) VALUES (?, 0, 'draft', ?, ?)",
            ("空策略", now, now),
        ).lastrowid
    finally:
        conn.close()
    empty_item = next(item for item in strategy_store.list_strategies(meta_dir) if item["id"] == empty_id)
    assert empty_item["latestVersionId"] is None
    assert empty_item["versions"] == []


def test_get_strategy_version_returns_parsed_config_and_none_for_missing(tmp_path):
    meta_dir = _meta_dir(tmp_path)
    strategy_id = strategy_store.ensure_builtin_strategy(meta_dir)
    version_id = _rows(meta_dir, "SELECT id FROM strategy_version")[0]["id"]

    version = strategy_store.get_strategy_version(meta_dir, version_id)

    assert version is not None
    assert version["id"] == version_id
    assert version["strategyId"] == strategy_id
    assert version["versionNo"] == 1
    assert version["name"] == BUILTIN_NAME
    assert isinstance(version["config"], dict)
    assert version["config"]["schemaVersion"] == 1
    assert version["config"]["portfolio"]["topN"] == 20
    assert isinstance(version["createdAt"], str) and version["createdAt"]
    assert strategy_store.get_strategy_version(meta_dir, 99999) is None
    assert strategy_store.get_strategy_version(meta_dir, -1) is None


def test_builtin_seed_config_matches_store_constant():
    # 仓储常量本身可校验且可 JSON 序列化（种子写入使用它）
    validate_strategy_config(strategy_store.BUILTIN_CONFIG)
    assert json.loads(json.dumps(strategy_store.BUILTIN_CONFIG, ensure_ascii=False)) == strategy_store.BUILTIN_CONFIG
