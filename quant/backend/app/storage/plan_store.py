# -*- coding: utf-8 -*-
"""交易计划与计划事件在 `meta.db` 中的读写。

SQL 只留在这一层；状态机与业务口径在 `app.services.plans`。

- 写操作统一走 `write_tx`（`BEGIN IMMEDIATE`）：同一标的同时只能有一张未结束计划，
  检查、状态迁移与事件写入在同一个事务里完成，任一步失败整批回滚；
- `plan_event` 的唯一键 `(plan_id, trade_date, event_type)` 保证同一交易日重跑幂等，
  插入一律 `INSERT OR IGNORE`，返回是否真的新增；
- 读取用只读连接取行并转成普通字典，JSON 字段在这一层解开。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from app.storage.meta_db import connect, now_iso

_PLAN_COLUMNS = (
    "id, code, template, params, status, status_reason, created_date, entry_date, "
    "entry_source, entry_edge_state, was_held, plan_capital, grid, "
    "created_at, updated_at, ended_at"
)


@contextmanager
def write_tx(meta_dir: Path | str, timezone: str = "Asia/Shanghai"):
    """写事务：拿写锁后再读当前状态，提交或回滚后关闭连接。"""
    conn = connect(meta_dir, timezone)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except Exception:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")
    finally:
        conn.close()


def get_plan(conn: sqlite3.Connection, plan_id: int) -> dict | None:
    row = conn.execute(
        f"SELECT {_PLAN_COLUMNS} FROM trade_plan WHERE id = ?", (plan_id,)
    ).fetchone()
    return None if row is None else _row_to_plan(row)


def find_active_plan(conn: sqlite3.Connection, code: str) -> dict | None:
    row = conn.execute(
        f"""
        SELECT {_PLAN_COLUMNS} FROM trade_plan
        WHERE code = ? AND status IN ('pending', 'holding')
        LIMIT 1
        """,
        (code,),
    ).fetchone()
    return None if row is None else _row_to_plan(row)


def list_plans(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[dict]:
    sql = f"SELECT {_PLAN_COLUMNS} FROM trade_plan"
    params: list[object] = []
    if status is not None:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY id DESC"
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params += [limit, offset]
    return [_row_to_plan(row) for row in conn.execute(sql, params)]


def count_plans(conn: sqlite3.Connection, status: str | None = None) -> int:
    sql = "SELECT COUNT(*) AS count FROM trade_plan"
    params: list[object] = []
    if status is not None:
        sql += " WHERE status = ?"
        params.append(status)
    return int(conn.execute(sql, params).fetchone()["count"])


def insert_plan(
    conn: sqlite3.Connection,
    *,
    code: str,
    template: str,
    params: dict,
    created_date: str,
    created_at: str,
    was_held: int | None = None,
    plan_capital: float | None = None,
    grid: dict | None = None,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO trade_plan (
            code, template, params, status, created_date, created_at, updated_at,
            was_held, plan_capital, grid
        )
        VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)
        """,
        (
            code,
            template,
            json.dumps(params, ensure_ascii=False),
            created_date,
            created_at,
            created_at,
            was_held,
            plan_capital,
            None if grid is None else json.dumps(grid, ensure_ascii=False),
        ),
    )
    return int(cursor.lastrowid)


def transition_plan(
    conn: sqlite3.Connection,
    plan_id: int,
    *,
    from_status: str,
    to_status: str,
    status_reason: str,
    updated_at: str,
    ended_at: str | None = None,
    ended: bool = False,
    entry_date: str | None = None,
    entry_source: str | None = None,
) -> bool:
    """按「当前状态必须等于 from_status」做条件更新，状态单调不回退。返回是否命中。"""
    sql = "UPDATE trade_plan SET status = ?, status_reason = ?, updated_at = ?"
    params: list[object] = [to_status, status_reason, updated_at]
    if entry_date is not None:
        sql += ", entry_date = ?"
        params.append(entry_date)
    if entry_source is not None:
        sql += ", entry_source = ?"
        params.append(entry_source)
    if ended:
        sql += ", ended_at = ?"
        params.append(ended_at)
    sql += " WHERE id = ? AND status = ?"
    params += [plan_id, from_status]
    return conn.execute(sql, params).rowcount == 1


def insert_event(
    conn: sqlite3.Connection,
    *,
    plan_id: int,
    trade_date: str,
    event_type: str,
    created_at: str,
    payload: dict | None = None,
) -> bool:
    """写一条计划事件；唯一键冲突时忽略，返回是否真的插入（幂等）。"""
    cursor = conn.execute(
        """
        INSERT OR IGNORE INTO plan_event (plan_id, trade_date, event_type, payload, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            plan_id,
            trade_date,
            event_type,
            json.dumps(payload or {}, ensure_ascii=False),
            created_at,
        ),
    )
    return cursor.rowcount == 1


def list_events(conn: sqlite3.Connection, plan_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, plan_id, trade_date, event_type, payload, pushed_at, push_channel, created_at
        FROM plan_event
        WHERE plan_id = ?
        ORDER BY trade_date, id
        """,
        (plan_id,),
    ).fetchall()
    return [_row_to_event(row) for row in rows]


def list_active_plans(conn: sqlite3.Connection) -> list[dict]:
    """全部未结束计划（待入场 / 持有中），供每日求值使用。"""
    rows = conn.execute(
        f"""
        SELECT {_PLAN_COLUMNS} FROM trade_plan
        WHERE status IN ('pending', 'holding')
        ORDER BY id
        """
    ).fetchall()
    return [_row_to_plan(row) for row in rows]


def set_entry_edge_state(
    conn: sqlite3.Connection, plan_id: int, state: str, updated_at: str
) -> None:
    """只更新入场边沿态（armed / triggered）与更新时间，不改状态机。"""
    conn.execute(
        "UPDATE trade_plan SET entry_edge_state = ?, updated_at = ? WHERE id = ?",
        (state, updated_at, plan_id),
    )


def update_grid(
    conn: sqlite3.Connection, plan_id: int, grid: dict, updated_at: str
) -> None:
    """写回网格档位与格位台账（JSON）；不改状态机。"""
    conn.execute(
        "UPDATE trade_plan SET grid = ?, updated_at = ? WHERE id = ?",
        (json.dumps(grid, ensure_ascii=False), updated_at, plan_id),
    )


def latest_event(
    conn: sqlite3.Connection, plan_id: int, event_type: str
) -> dict | None:
    row = conn.execute(
        """
        SELECT id, plan_id, trade_date, event_type, payload, pushed_at, push_channel, created_at
        FROM plan_event
        WHERE plan_id = ? AND event_type = ?
        ORDER BY trade_date DESC, id DESC
        LIMIT 1
        """,
        (plan_id, event_type),
    ).fetchone()
    return None if row is None else _row_to_event(row)


def pending_plan_alerts(conn: sqlite3.Connection, trade_date: str) -> list[dict]:
    """某交易日尚未推送的计划提醒事件（入场 / 离场），带计划基础字段。"""
    rows = conn.execute(
        """
        SELECT e.id, e.plan_id, e.trade_date, e.event_type, e.payload, e.created_at,
               p.code, p.template
        FROM plan_event e
        JOIN trade_plan p ON p.id = e.plan_id
        WHERE e.trade_date = ?
          AND e.event_type IN ('entry_alert', 'exit_alert')
          AND e.pushed_at IS NULL
        ORDER BY e.trade_date, e.id
        """,
        (trade_date,),
    ).fetchall()
    return [
        {
            "id": int(row["id"]),
            "plan_id": int(row["plan_id"]),
            "trade_date": row["trade_date"],
            "event_type": row["event_type"],
            "payload": _json_object(row["payload"]),
            "created_at": row["created_at"],
            "code": row["code"],
            "template": row["template"],
        }
        for row in rows
    ]


def mark_event_pushed(
    conn: sqlite3.Connection,
    event_id: int,
    *,
    channel: str,
    timezone: str = "Asia/Shanghai",
) -> None:
    conn.execute(
        "UPDATE plan_event SET pushed_at = ?, push_channel = ? WHERE id = ?",
        (now_iso(timezone), channel, event_id),
    )


def _row_to_plan(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "code": row["code"],
        "template": row["template"],
        "params": _json_object(row["params"]),
        "status": row["status"],
        "status_reason": row["status_reason"],
        "created_date": row["created_date"],
        "entry_date": row["entry_date"],
        "entry_source": row["entry_source"],
        "entry_edge_state": row["entry_edge_state"],
        "was_held": None if row["was_held"] is None else int(row["was_held"]),
        "plan_capital": None if row["plan_capital"] is None else float(row["plan_capital"]),
        "grid": None if row["grid"] is None else _json_object(row["grid"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "ended_at": row["ended_at"],
    }


def _row_to_event(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "plan_id": int(row["plan_id"]),
        "trade_date": row["trade_date"],
        "event_type": row["event_type"],
        "payload": _json_object(row["payload"]),
        "pushed_at": row["pushed_at"],
        "push_channel": row["push_channel"],
        "created_at": row["created_at"],
    }


def _json_object(text: object) -> dict:
    try:
        value = json.loads(str(text))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}
