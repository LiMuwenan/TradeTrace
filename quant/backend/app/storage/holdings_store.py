# -*- coding: utf-8 -*-
"""持仓快照在 `meta.db` 中的读写：只保留当前一份，整份原子替换。

协议：`docs/protocols/2026-12-20-持仓与成本同步协议.md`（v1）。

- 幂等与新旧判断放在同一个 `BEGIN IMMEDIATE` 事务里：同一 `snapshotId` 返回
  `duplicate`，`generatedAt` 不晚于当前快照返回 `stale`，其余 `accepted` 整份替换；
- 写入串行（进程内锁 + SQLite 写锁），任一步失败回滚，上一份元数据与明细逐行不变；
- 读取用一次读事务拿完元数据与明细，不会读到「新元数据 + 旧明细」的交叉状态。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from app.storage.meta_db import connect

OUTCOME_ACCEPTED = "accepted"
OUTCOME_DUPLICATE = "duplicate"
OUTCOME_STALE = "stale"

_WRITE_LOCK = threading.Lock()


def parse_utc(text: str) -> datetime:
    """解析 ISO 8601 时间并转成 UTC；缺少时区按非法时间处理。"""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError("时间缺少时区")
    return moment.astimezone(timezone.utc)


def read_snapshot(meta_dir: Path | str) -> dict | None:
    """读取当前生效快照（元数据 + 明细行）；从未同步过返回 None。"""
    conn = connect(meta_dir)
    try:
        conn.execute("BEGIN")
        try:
            meta = _read_meta(conn)
            if meta is None:
                return None
            rows = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT account_id, code, account_name, name, shares,
                           avg_cost, cycle_cost, cycle_start_date
                    FROM holding_row
                    ORDER BY code, account_id
                    """
                )
            ]
            return {**meta, "rows": rows}
        finally:
            conn.execute("ROLLBACK")
    finally:
        conn.close()


def apply_snapshot(
    meta_dir: Path | str, snapshot: dict, rows: list[dict]
) -> tuple[str, dict]:
    """按协议判断幂等 / 新旧并原子替换，返回 `(outcome, 当前生效快照元数据)`。"""
    with _WRITE_LOCK:
        conn = connect(meta_dir)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                outcome, effective = _apply(conn, snapshot, rows)
            except Exception:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT" if outcome == OUTCOME_ACCEPTED else "ROLLBACK")
            return outcome, effective
        finally:
            conn.close()


def _apply(
    conn: sqlite3.Connection, snapshot: dict, rows: list[dict]
) -> tuple[str, dict]:
    current = _read_meta(conn)
    if current is None:
        _replace(conn, snapshot, rows)
        return OUTCOME_ACCEPTED, snapshot

    if snapshot["snapshot_id"] == current["snapshot_id"]:
        return OUTCOME_DUPLICATE, current

    if parse_utc(snapshot["generated_at"]) > parse_utc(current["generated_at"]):
        _replace(conn, snapshot, rows)
        return OUTCOME_ACCEPTED, snapshot

    return OUTCOME_STALE, current


def _read_meta(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute("SELECT * FROM holding_snapshot WHERE id = 1").fetchone()
    if row is None:
        return None
    return {
        "snapshot_id": row["snapshot_id"],
        "generated_at": row["generated_at"],
        "stored_at": row["stored_at"],
        "data_revision": int(row["data_revision"]),
        "row_count": int(row["row_count"]),
        "code_count": int(row["code_count"]),
        "account_count": int(row["account_count"]),
        "skipped": _json_list(row["skipped"]),
        "unmapped": _json_list(row["unmapped"]),
    }


def _replace(conn: sqlite3.Connection, snapshot: dict, rows: list[dict]) -> None:
    conn.execute("DELETE FROM holding_row")
    conn.execute("DELETE FROM holding_snapshot")
    conn.execute(
        """
        INSERT INTO holding_snapshot (
            id, snapshot_id, generated_at, stored_at, data_revision,
            row_count, code_count, account_count, skipped, unmapped
        ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            snapshot["snapshot_id"],
            snapshot["generated_at"],
            snapshot["stored_at"],
            snapshot["data_revision"],
            snapshot["row_count"],
            snapshot["code_count"],
            snapshot["account_count"],
            json.dumps(snapshot["skipped"], ensure_ascii=False),
            json.dumps(snapshot["unmapped"], ensure_ascii=False),
        ),
    )
    _write_rows(conn, rows)


def _write_rows(conn: sqlite3.Connection, rows: list[dict]) -> None:
    conn.executemany(
        """
        INSERT INTO holding_row (
            account_id, code, account_name, name,
            shares, avg_cost, cycle_cost, cycle_start_date
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                row["account_id"],
                row["code"],
                row["account_name"],
                row["name"],
                row["shares"],
                row["avg_cost"],
                row["cycle_cost"],
                row["cycle_start_date"],
            )
            for row in rows
        ],
    )


def _json_list(text: object) -> list:
    try:
        value = json.loads(str(text))
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []
