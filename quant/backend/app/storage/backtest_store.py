# -*- coding: utf-8 -*-
"""回测持久化（`meta.db` 的 `backtest_run` / `backtest_daily` / `backtest_order`）。

写入纪律（spec §9、§11，07 号票）：

- 提交时只插入 `status='running'` 的运行记录并立即返回；
- 工作线程把全部结果算完后，在**一个事务**里批量写入逐日净值与订单并把运行记录更新为
  `done`——失败则整个明细事务回滚，前端在 `done` 之前读不到半截数据；
- 失败时另开独立事务把运行记录更新为 `failed`，`error` 截断到 500 字、不含堆栈；
- 查询接口全部 camelCase：列表按 `id` 降序分页、订单按状态过滤分页、详情返回逐日净值；
- 启动恢复把所有残留 `running` 记录标记为 `failed`（服务重启中断，请重新运行）。

所有写事务都短小且使用 `BEGIN IMMEDIATE`，每个工作线程各自打开独立连接。
"""
from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from app.storage.meta_db import connect, now_iso

T = TypeVar("T")

# 写事务遇到 SQLite 瞬时锁错误时的重开连接重试次数与基础退避（秒）
_WRITE_RETRY_ATTEMPTS = 25
_WRITE_RETRY_BASE_DELAY = 0.02
_WRITE_RETRY_MAX_DELAY = 0.2
_TRANSIENT_SQLITE_TOKENS = ("readonly", "locked", "busy")

# 回测口径版本常量：撮合/费用/统计口径变更时递增
ENGINE_VERSION = "bt-v1"

STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
RUN_STATUSES = (STATUS_RUNNING, STATUS_DONE, STATUS_FAILED)

ORDER_STATUSES = ("filled", "partial", "rejected")
ORDER_STATUS_FILTERS = ("all", *ORDER_STATUSES)

INTERRUPTED_ERROR = "服务重启中断，请重新运行"
# failed 的 error 截断长度（不把长堆栈/长消息泄给页面）
ERROR_MAX_LENGTH = 500

# 列表项摘要保留的标量键：curve / positions / boundaries 等大对象不进列表
_SUMMARY_SCALAR_KEYS = (
    "initialCapital",
    "riskFreeRate",
    "splitRatio",
    "tradingDays",
    "full",
    "inSample",
    "outOfSample",
    "gross",
)


@dataclass(frozen=True)
class DailyRow:
    """待写入 `backtest_daily` 的一行（逐日收盘快照）。"""

    trade_date: str
    nav: float
    benchmark_nav: float | None
    gross_nav: float | None
    total_value: float
    cash: float
    position_count: int
    positions_json: str


@dataclass(frozen=True)
class OrderRow:
    """待写入 `backtest_order` 的一行（一笔主动买卖委托）。"""

    created_date: str
    executed_date: str
    code: str
    side: str
    requested_shares: float
    filled_shares: float
    price: float | None
    gross_amount: float
    commission: float
    stamp_duty: float
    transfer_fee: float
    status: str
    reason: str | None
    target_weight: float
    force_sell: int = 0


# ---------------------------------------------------------------------------
# 短写事务
# ---------------------------------------------------------------------------


def _run_write_transaction(
    meta_dir: Path | str, timezone: str, action: Callable[[sqlite3.Connection], T]
) -> T:
    """在 `BEGIN IMMEDIATE ... COMMIT` 短事务里执行写操作，返回 action 结果。

    并发工作线程各自写 `meta.db` 时，Windows + WAL 下新连接在另一写事务进行中执行
    `BEGIN IMMEDIATE` 可能拿到 `SQLITE_READONLY`（`attempt to write a readonly database`），
    不是 `SQLITE_BUSY`，`busy_timeout` 不生效，而且同一连接重试也不会恢复；
    关闭连接后重开再试即可。这里对 `readonly / locked / busy` 做有上限的退避重试，
    其余异常（约束冲突、业务异常）原样抛出并回滚。
    """
    last_error: sqlite3.OperationalError | None = None
    for attempt in range(_WRITE_RETRY_ATTEMPTS):
        conn = connect(meta_dir, timezone)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                result = action(conn)
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            conn.execute("COMMIT")
            return result
        except sqlite3.OperationalError as exc:
            if not any(token in str(exc).lower() for token in _TRANSIENT_SQLITE_TOKENS):
                raise
            last_error = exc
            time.sleep(min(_WRITE_RETRY_BASE_DELAY * (attempt + 1), _WRITE_RETRY_MAX_DELAY))
        finally:
            conn.close()
    assert last_error is not None
    raise last_error


# ---------------------------------------------------------------------------
# 写入
# ---------------------------------------------------------------------------


def insert_run(
    meta_dir: Path | str,
    *,
    strategy_version_id: int,
    start_date: str,
    end_date: str,
    benchmark: str,
    params_json: str,
    include_gross: bool = False,
    engine_version: str = ENGINE_VERSION,
    timezone: str = "Asia/Shanghai",
) -> int:
    """插入一条 `status='running'` 的回测运行记录，返回 `runId`。"""
    now = now_iso(timezone)

    def action(conn: sqlite3.Connection) -> int:
        cursor = conn.execute(
            """
            INSERT INTO backtest_run (
                strategy_version_id, start_date, end_date, benchmark, params_json,
                engine_version, include_gross, status, created_at, started_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(strategy_version_id),
                start_date,
                end_date,
                benchmark,
                params_json,
                engine_version,
                1 if include_gross else 0,
                STATUS_RUNNING,
                now,
                now,
            ),
        )
        return int(cursor.lastrowid)

    return _run_write_transaction(meta_dir, timezone, action)


def complete_run(
    meta_dir: Path | str,
    run_id: int,
    *,
    summary_json: str,
    daily_rows: Sequence[DailyRow],
    order_rows: Sequence[OrderRow],
    elapsed_ms: int,
    timezone: str = "Asia/Shanghai",
    finished_at: str | None = None,
) -> None:
    """在单个事务里写入逐日净值、订单并把运行记录更新为 `done`。

    任一语句失败则整个事务回滚（不留半截明细），异常原样抛给调用方。
    """
    finished = finished_at or now_iso(timezone)

    def action(conn: sqlite3.Connection) -> None:
        # 幂等保护：同一 run 重跑时先清掉旧明细（正常流程不会有）
        conn.execute("DELETE FROM backtest_daily WHERE run_id = ?", (int(run_id),))
        conn.execute("DELETE FROM backtest_order WHERE run_id = ?", (int(run_id),))
        if daily_rows:
            conn.executemany(
                """
                INSERT INTO backtest_daily (
                    run_id, trade_date, nav, benchmark_nav, gross_nav,
                    total_value, cash, position_count, positions_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        int(run_id),
                        row.trade_date,
                        float(row.nav),
                        None if row.benchmark_nav is None else float(row.benchmark_nav),
                        None if row.gross_nav is None else float(row.gross_nav),
                        float(row.total_value),
                        float(row.cash),
                        int(row.position_count),
                        row.positions_json,
                    )
                    for row in daily_rows
                ],
            )
        if order_rows:
            conn.executemany(
                """
                INSERT INTO backtest_order (
                    run_id, created_date, executed_date, code, side,
                    requested_shares, filled_shares, price, gross_amount,
                    commission, stamp_duty, transfer_fee, status, reason,
                    target_weight, force_sell
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        int(run_id),
                        row.created_date,
                        row.executed_date,
                        row.code,
                        row.side,
                        float(row.requested_shares),
                        float(row.filled_shares),
                        None if row.price is None else float(row.price),
                        float(row.gross_amount),
                        float(row.commission),
                        float(row.stamp_duty),
                        float(row.transfer_fee),
                        row.status,
                        row.reason,
                        float(row.target_weight),
                        1 if row.force_sell else 0,
                    )
                    for row in order_rows
                ],
            )
        cursor = conn.execute(
            """
            UPDATE backtest_run
            SET status = ?, summary_json = ?, error = NULL, elapsed_ms = ?, finished_at = ?
            WHERE id = ?
            """,
            (STATUS_DONE, summary_json, int(elapsed_ms), finished, int(run_id)),
        )
        if cursor.rowcount == 0:
            raise LookupError(f"回测记录不存在：{run_id}")

    _run_write_transaction(meta_dir, timezone, action)


def fail_run(
    meta_dir: Path | str,
    run_id: int,
    *,
    error: str,
    elapsed_ms: int,
    timezone: str = "Asia/Shanghai",
    finished_at: str | None = None,
) -> None:
    """用独立事务把运行记录更新为 `failed`（`error` 截断到 500 字）。"""
    finished = finished_at or now_iso(timezone)
    message = str(error).strip()[:ERROR_MAX_LENGTH]

    def action(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            UPDATE backtest_run
            SET status = ?, summary_json = NULL, error = ?, elapsed_ms = ?, finished_at = ?
            WHERE id = ?
            """,
            (STATUS_FAILED, message, int(elapsed_ms), finished, int(run_id)),
        )

    _run_write_transaction(meta_dir, timezone, action)


def recover_interrupted_runs(
    meta_dir: Path | str, *, timezone: str = "Asia/Shanghai"
) -> int:
    """服务启动时收尾残留的 `running` 记录，返回收尾条数（幂等）。"""

    def action(conn: sqlite3.Connection) -> int:
        cursor = conn.execute(
            "UPDATE backtest_run SET status = ?, error = ?, finished_at = ? WHERE status = ?",
            (STATUS_FAILED, INTERRUPTED_ERROR, now_iso(timezone), STATUS_RUNNING),
        )
        return int(cursor.rowcount or 0)

    return _run_write_transaction(meta_dir, timezone, action)


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------

_RUN_SELECT = """
    SELECT r.id, r.strategy_version_id, r.start_date, r.end_date, r.benchmark, r.params_json,
           r.engine_version, r.include_gross, r.status, r.summary_json, r.error, r.elapsed_ms,
           r.created_at, r.started_at, r.finished_at, s.name AS strategy_name
    FROM backtest_run r
    JOIN strategy_version v ON v.id = r.strategy_version_id
    JOIN strategy s ON s.id = v.strategy_id
"""


def get_run(
    meta_dir: Path | str, run_id: int, *, timezone: str = "Asia/Shanghai"
) -> dict[str, Any] | None:
    """读取一条运行记录（`params` / `summary` 已解析为对象）；不存在返回 None。"""
    conn = connect(meta_dir, timezone)
    try:
        row = conn.execute(f"{_RUN_SELECT} WHERE r.id = ?", (int(run_id),)).fetchone()
        return None if row is None else _run_record(row)
    finally:
        conn.close()


def list_runs(
    meta_dir: Path | str,
    *,
    page: int = 1,
    page_size: int = 20,
    timezone: str = "Asia/Shanghai",
) -> dict[str, Any]:
    """分页列出运行记录（按 `id` 降序）；done 时只带标量摘要，不含曲线与边界大对象。"""
    conn = connect(meta_dir, timezone)
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM backtest_run").fetchone()[0])
        rows = conn.execute(
            f"""
            {_RUN_SELECT}
            ORDER BY r.id DESC
            LIMIT ? OFFSET ?
            """,
            (int(page_size), int((page - 1) * page_size)),
        ).fetchall()
        items = [_list_item(row) for row in rows]
        return {
            "items": items,
            "total": total,
            "page": int(page),
            "pageSize": int(page_size),
        }
    finally:
        conn.close()


def get_nav_series(
    meta_dir: Path | str, run_id: int, *, timezone: str = "Asia/Shanghai"
) -> list[dict[str, Any]]:
    """按交易日升序返回逐日净值曲线（详情 `navSeries`）。"""
    conn = connect(meta_dir, timezone)
    try:
        rows = conn.execute(
            """
            SELECT trade_date, nav, benchmark_nav, gross_nav, total_value, cash
            FROM backtest_daily
            WHERE run_id = ?
            ORDER BY trade_date ASC, id ASC
            """,
            (int(run_id),),
        ).fetchall()
        series: list[dict[str, Any]] = []
        for row in rows:
            total_value = float(row["total_value"])
            cash = float(row["cash"])
            series.append(
                {
                    "date": row["trade_date"],
                    "nav": float(row["nav"]),
                    "benchmarkNav": None
                    if row["benchmark_nav"] is None
                    else float(row["benchmark_nav"]),
                    "grossNav": None if row["gross_nav"] is None else float(row["gross_nav"]),
                    "totalValue": total_value,
                    "cashRatio": (cash / total_value) if total_value > 0 else None,
                }
            )
        return series
    finally:
        conn.close()


def list_orders(
    meta_dir: Path | str,
    run_id: int,
    *,
    status: str = "all",
    page: int = 1,
    page_size: int = 50,
    timezone: str = "Asia/Shanghai",
) -> dict[str, Any] | None:
    """分页查询某次回测的订单，可按 `status` 过滤；run 不存在返回 None。

    `running` / `failed` 的 run 没有明细行，返回空列表（不是错误）。
    """
    conn = connect(meta_dir, timezone)
    try:
        exists = conn.execute(
            "SELECT 1 FROM backtest_run WHERE id = ?", (int(run_id),)
        ).fetchone()
        if exists is None:
            return None
        where = "run_id = ?"
        params: list[Any] = [int(run_id)]
        if status != "all":
            where += " AND status = ?"
            params.append(status)
        total = int(
            conn.execute(f"SELECT COUNT(*) FROM backtest_order WHERE {where}", params).fetchone()[0]
        )
        rows = conn.execute(
            f"""
            SELECT id, created_date, executed_date, code, side, requested_shares, filled_shares,
                   price, gross_amount, commission, stamp_duty, transfer_fee, status, reason,
                   target_weight, force_sell
            FROM backtest_order
            WHERE {where}
            ORDER BY id ASC
            LIMIT ? OFFSET ?
            """,
            [*params, int(page_size), int((page - 1) * page_size)],
        ).fetchall()
        return {
            "items": [_order_item(row) for row in rows],
            "total": total,
            "page": int(page),
            "pageSize": int(page_size),
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 行映射
# ---------------------------------------------------------------------------


def _json_or_none(text: str | None) -> Any:
    if text is None:
        return None
    return json.loads(text)


def _run_record(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "strategyVersionId": int(row["strategy_version_id"]),
        "strategyName": row["strategy_name"],
        "startDate": row["start_date"],
        "endDate": row["end_date"],
        "benchmark": row["benchmark"],
        "params": json.loads(row["params_json"]),
        "includeGross": bool(row["include_gross"]),
        "engineVersion": row["engine_version"],
        "status": row["status"],
        "summary": _json_or_none(row["summary_json"]),
        "error": row["error"],
        "elapsedMs": None if row["elapsed_ms"] is None else int(row["elapsed_ms"]),
        "createdAt": row["created_at"],
        "startedAt": row["started_at"],
        "finishedAt": row["finished_at"],
    }


def _list_item(row: sqlite3.Row) -> dict[str, Any]:
    status = row["status"]
    summary = None
    if status == STATUS_DONE and row["summary_json"]:
        parsed = json.loads(row["summary_json"])
        if isinstance(parsed, Mapping):
            summary = {key: parsed.get(key) for key in _SUMMARY_SCALAR_KEYS}
    return {
        "id": int(row["id"]),
        "strategyVersionId": int(row["strategy_version_id"]),
        "strategyName": row["strategy_name"],
        "startDate": row["start_date"],
        "endDate": row["end_date"],
        "benchmark": row["benchmark"],
        "status": status,
        "summary": summary,
        "error": row["error"],
        "elapsedMs": None if row["elapsed_ms"] is None else int(row["elapsed_ms"]),
        "createdAt": row["created_at"],
    }


def _order_item(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "createdDate": row["created_date"],
        "executedDate": row["executed_date"],
        "code": row["code"],
        "side": row["side"],
        "requestedShares": float(row["requested_shares"]),
        "filledShares": float(row["filled_shares"]),
        "price": None if row["price"] is None else float(row["price"]),
        "grossAmount": None if row["gross_amount"] is None else float(row["gross_amount"]),
        "commission": float(row["commission"]),
        "stampDuty": float(row["stamp_duty"]),
        "transferFee": float(row["transfer_fee"]),
        "status": row["status"],
        "reason": row["reason"],
        "targetWeight": None if row["target_weight"] is None else float(row["target_weight"]),
        "forceSell": bool(row["force_sell"]),
    }
