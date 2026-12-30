# -*- coding: utf-8 -*-
"""策略与策略版本存储：不可变配置快照、内置基准种子与只读查询。

表结构在 `meta_db.SCHEMA`（`strategy` / `strategy_version`）。本模块只提供：

- 内置基准策略的幂等种子 `ensure_builtin_strategy`：不存在才写入，
  已存在绝不覆盖、不重复插入版本（重启两次仍只有 1 个内置策略和 v1）；
- 只读查询 `list_strategies` / `get_strategy_version`。

S1 不提供策略配置的写接口（历史版本不可变），S2 再开放新建/保存版本。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from app.backtest.strategy_config import validate_strategy_config
from app.storage.meta_db import connect, now_iso

BUILTIN_STRATEGY_NAME = "内置基准：反转动量价值"
BUILTIN_VERSION_NOTE = "系统内置基准策略（20 日反转 + 60 日动量 + EP 等权，Top 20，每 20 交易日调仓）"

# 内置基准种子配置（spec §9）：声明式配置结构，S1 与 S2 共用 schemaVersion=1
BUILTIN_CONFIG: dict[str, Any] = {
    "schemaVersion": 1,
    "name": BUILTIN_STRATEGY_NAME,
    "universe": {
        "type": "all",
        "hardFilter": {
            "enabled": True,
            "minAmount": 50000000,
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


def ensure_builtin_strategy(meta_dir: Path | str, *, timezone: str = "Asia/Shanghai") -> int:
    """幂等写入内置基准策略与 v1 版本，返回内置策略 id。

    已存在 `builtin=1` 且名为内置基准的策略时直接返回其 id，不覆盖、不新增版本。
    写入在 `BEGIN IMMEDIATE` 事务内完成，避免并发启动重复插入。
    """
    conn = connect(meta_dir, timezone)
    try:
        existing = _find_builtin(conn)
        if existing is not None:
            return existing

        # 种子配置本身必须合法，写库前校验一次（不静默写入坏配置）
        validate_strategy_config(BUILTIN_CONFIG)
        config_json = json.dumps(BUILTIN_CONFIG, ensure_ascii=False)
        now = now_iso(timezone)

        conn.execute("BEGIN IMMEDIATE")
        try:
            existing = _find_builtin(conn)
            if existing is not None:
                conn.execute("COMMIT")
                return existing
            cursor = conn.execute(
                """
                INSERT INTO strategy (name, builtin, status, created_at, updated_at)
                VALUES (?, 1, 'draft', ?, ?)
                """,
                (BUILTIN_STRATEGY_NAME, now, now),
            )
            strategy_id = int(cursor.lastrowid)
            version_cursor = conn.execute(
                """
                INSERT INTO strategy_version (strategy_id, version_no, config_json, note, created_at)
                VALUES (?, 1, ?, ?, ?)
                """,
                (strategy_id, config_json, BUILTIN_VERSION_NOTE, now),
            )
            # 种子行把 active_version_id 指向 v1 便于展示（UI 不提供「设为启用」）
            conn.execute(
                "UPDATE strategy SET active_version_id = ? WHERE id = ?",
                (int(version_cursor.lastrowid), strategy_id),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return strategy_id
    finally:
        conn.close()


def _find_builtin(conn: sqlite3.Connection) -> int | None:
    row = conn.execute(
        "SELECT id FROM strategy WHERE builtin = 1 AND name = ? ORDER BY id LIMIT 1",
        (BUILTIN_STRATEGY_NAME,),
    ).fetchone()
    return None if row is None else int(row["id"])


def list_strategies(meta_dir: Path | str, *, timezone: str = "Asia/Shanghai") -> list[dict[str, Any]]:
    """按「内置在前、其余按 id 升序」列出策略及其版本摘要（版本按 versionNo 降序）。"""
    conn = connect(meta_dir, timezone)
    try:
        strategy_rows = conn.execute(
            """
            SELECT id, name, builtin, status, active_version_id
            FROM strategy
            ORDER BY builtin DESC, id ASC
            """
        ).fetchall()
        items: list[dict[str, Any]] = []
        for row in strategy_rows:
            strategy_id = int(row["id"])
            version_rows = conn.execute(
                """
                SELECT id, version_no, created_at
                FROM strategy_version
                WHERE strategy_id = ?
                ORDER BY version_no DESC, id DESC
                """,
                (strategy_id,),
            ).fetchall()
            versions = [
                {
                    "id": int(version["id"]),
                    "versionNo": int(version["version_no"]),
                    "createdAt": version["created_at"],
                }
                for version in version_rows
            ]
            if versions:
                latest_version_id: int | None = versions[0]["id"]
            elif row["active_version_id"] is not None:
                latest_version_id = int(row["active_version_id"])
            else:
                latest_version_id = None
            items.append(
                {
                    "id": strategy_id,
                    "name": row["name"],
                    "builtin": bool(row["builtin"]),
                    "status": row["status"],
                    "latestVersionId": latest_version_id,
                    "versions": versions,
                }
            )
        return items
    finally:
        conn.close()


def get_strategy_version(
    meta_dir: Path | str, version_id: int, *, timezone: str = "Asia/Shanghai"
) -> dict[str, Any] | None:
    """按版本 id 读取策略版本，`config` 为解析后的对象；不存在返回 None。"""
    conn = connect(meta_dir, timezone)
    try:
        row = conn.execute(
            """
            SELECT v.id, v.strategy_id, v.version_no, v.config_json, v.created_at,
                   s.name AS strategy_name
            FROM strategy_version v
            JOIN strategy s ON s.id = v.strategy_id
            WHERE v.id = ?
            """,
            (int(version_id),),
        ).fetchone()
        if row is None:
            return None
        return {
            "id": int(row["id"]),
            "strategyId": int(row["strategy_id"]),
            "versionNo": int(row["version_no"]),
            "name": row["strategy_name"],
            "config": json.loads(row["config_json"]),
            "createdAt": row["created_at"],
        }
    finally:
        conn.close()
