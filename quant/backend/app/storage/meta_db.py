# -*- coding: utf-8 -*-
"""用户记录库 meta.db：规则定义与触发态变更记录的表结构与写入契约。"""
from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TypeVar
from zoneinfo import ZoneInfo

T = TypeVar("T")

DB_FILENAME = "meta.db"

RULE_TYPES = ("breakout", "oversold", "volume_surge", "volume_shrink", "ma_cross")
# 阈值分类只在这里定义；MA 分类在信号内核（窗口语义属于纯判定）
THRESHOLD_RULE_TYPES = ("oversold", "volume_surge", "volume_shrink")
SCOPES = ("watchlist", "single")

SCHEMA = """
CREATE TABLE IF NOT EXISTS alert_rule (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    type        TEXT    NOT NULL,
    name        TEXT    NOT NULL,
    scope       TEXT    NOT NULL,
    scope_code  TEXT,
    window      INTEGER NOT NULL,
    threshold   REAL,
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT    NOT NULL
);

-- 触发态变更记录。预警就是 event='enter' 的行；触发态由最后一条事件推导，不落库。
CREATE TABLE IF NOT EXISTS rule_state_event (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    code         TEXT    NOT NULL,
    rule_id      INTEGER NOT NULL REFERENCES alert_rule(id),
    trade_date   TEXT    NOT NULL,
    event        TEXT    NOT NULL CHECK (event IN ('enter', 'exit')),
    value        REAL,
    threshold    REAL,
    price        REAL,
    reason       TEXT,
    replayed     INTEGER NOT NULL DEFAULT 0,
    pushed_at    TEXT,
    push_channel TEXT,
    read_at      TEXT,
    created_at   TEXT    NOT NULL,
    -- 人工收尾（停用、改参数）的 exit 可能与当日那条 enter 同为一天，
    -- 因此唯一键包含 event；单次求值仍只产出一条事件（ADR 0007 修订说明）
    UNIQUE (code, rule_id, trade_date, event)
);

CREATE INDEX IF NOT EXISTS idx_event_code_rule
    ON rule_state_event (code, rule_id, trade_date);
CREATE INDEX IF NOT EXISTS idx_event_alert_list
    ON rule_state_event (event, replayed, trade_date DESC);

-- 自选清单：用户数据，全库唯一一份。顺序靠 sort_order——added_at 只到秒，
-- 同一秒加入两只标的时它区分不出先后（2026-11-27 从 watchlist.json 迁入）
CREATE TABLE IF NOT EXISTS watchlist (
    code       TEXT    PRIMARY KEY,
    name       TEXT    NOT NULL DEFAULT '',
    kind       TEXT    NOT NULL DEFAULT 'stock' CHECK (kind IN ('stock', 'index')),
    added_at   TEXT    NOT NULL,
    sort_order INTEGER NOT NULL
);

-- 行业树：当前生效的一级/二级/三级。导入时整表替换，不留历史（ADR 0018）
CREATE TABLE IF NOT EXISTS industry_node (
    code        TEXT PRIMARY KEY,              -- 6 位分类代码
    level       INTEGER NOT NULL CHECK (level IN (1, 2, 3)),
    name        TEXT    NOT NULL,
    parent_code TEXT,                          -- 一级为 NULL
    index_code  TEXT                           -- 申万指数代码，可空
);
CREATE INDEX IF NOT EXISTS idx_industry_node_parent
    ON industry_node (parent_code);

-- 个股当前所属三级行业；没有行业的股票不写行（读取时为 null，不是「未分类」）
CREATE TABLE IF NOT EXISTS stock_industry (
    code     TEXT PRIMARY KEY,                 -- sh.600519
    sw3_code TEXT NOT NULL REFERENCES industry_node(code)
);
CREATE INDEX IF NOT EXISTS idx_stock_industry_sw3
    ON stock_industry (sw3_code);

-- 每次导入尝试一行（含失败），同时是快照版本的依据（MAX(id) WHERE result='ok'）
CREATE TABLE IF NOT EXISTS industry_import (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    imported_at   TEXT    NOT NULL,
    source        TEXT    NOT NULL CHECK (source IN ('cli', 'web')),
    file_name     TEXT,
    sha256        TEXT,
    file_rows     INTEGER,
    written_rows  INTEGER,
    warning_count INTEGER,
    added         INTEGER,
    changed       INTEGER,
    removed       INTEGER,
    coverage      INTEGER,
    elapsed_ms    INTEGER,
    result        TEXT    NOT NULL CHECK (result IN ('ok', 'failed')),
    detail        TEXT
);

-- 通知配置：单行（id = 1）。运行时由设置页修改，因此不放 config.toml（ADR 0009）
CREATE TABLE IF NOT EXISTS notification_config (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    ntfy_server   TEXT    NOT NULL DEFAULT 'https://ntfy.sh',
    ntfy_topic    TEXT,
    ntfy_token    TEXT,
    email_to      TEXT,
    smtp_host     TEXT,
    smtp_port     INTEGER,
    smtp_user     TEXT,
    smtp_password TEXT,
    smtp_starttls INTEGER NOT NULL DEFAULT 1,
    daily_limit   INTEGER NOT NULL DEFAULT 50,
    limit_enabled INTEGER NOT NULL DEFAULT 1,
    updated_at    TEXT    NOT NULL
);

-- 投递记录：每次尝试一行。event_id 为空表示设置页的测试通知，不占每日额度
CREATE TABLE IF NOT EXISTS notification_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id     INTEGER REFERENCES rule_state_event(id),
    trade_date   TEXT    NOT NULL,
    channel      TEXT,
    result       TEXT    NOT NULL CHECK (result IN ('ok', 'fallback', 'failed')),
    detail       TEXT,
    attempted_at TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notify_log_date
    ON notification_log (trade_date, event_id);

-- 日报：每个交易日一份快照。已投递的内容不再改写（09 票验收标准）
CREATE TABLE IF NOT EXISTS daily_report (
    trade_date   TEXT PRIMARY KEY,
    content      TEXT    NOT NULL,
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL,
    pushed_at    TEXT,
    push_channel TEXT
);

-- 收盘流水线的运行记录（10 号票）。同一天可以重跑，因此不设唯一键。
CREATE TABLE IF NOT EXISTS pipeline_run (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date   TEXT    NOT NULL,
    trigger_kind TEXT    NOT NULL CHECK (trigger_kind IN ('scheduled', 'manual', 'catchup')),
    status       TEXT    NOT NULL CHECK (status IN ('running', 'ok', 'failed', 'skipped')),
    started_at   TEXT    NOT NULL,
    finished_at  TEXT,
    error        TEXT
);
CREATE INDEX IF NOT EXISTS idx_pipeline_run_date
    ON pipeline_run (trade_date, started_at DESC);

-- 单次运行的各阶段结果：失败在哪一步、各自耗时多少
CREATE TABLE IF NOT EXISTS pipeline_stage (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     INTEGER NOT NULL REFERENCES pipeline_run(id),
    stage      TEXT    NOT NULL,
    status     TEXT    NOT NULL CHECK (status IN ('ok', 'skipped', 'failed')),
    elapsed_ms INTEGER NOT NULL,
    detail     TEXT,
    error      TEXT
);
CREATE INDEX IF NOT EXISTS idx_pipeline_stage_run
    ON pipeline_stage (run_id);

-- 增量游标：最后一个「整条流水线成功」的交易日。缺口由它与今天之间的日期推出。
CREATE TABLE IF NOT EXISTS pipeline_cursor (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    last_success_date TEXT,
    updated_at        TEXT    NOT NULL
);

-- 换码代码映射：同一公司换码后的平行历史代码归并到主代码（回测数据底座）。
-- alias_code 与 master_code 不允许相同；source 区分人工清单与自动识别。
CREATE TABLE IF NOT EXISTS code_alias (
    alias_code  TEXT PRIMARY KEY,
    master_code TEXT NOT NULL,
    source      TEXT NOT NULL CHECK (source IN ('manual', 'auto')),
    updated_at  TEXT NOT NULL,
    CHECK (alias_code <> master_code)
);

-- 策略：S1 只有内置基准策略；enabled / notify_enabled 预留给 S4，本期恒为 0。
CREATE TABLE IF NOT EXISTS strategy (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT    NOT NULL,
    builtin           INTEGER NOT NULL DEFAULT 0,
    status            TEXT    NOT NULL DEFAULT 'draft',
    active_version_id INTEGER,
    enabled           INTEGER NOT NULL DEFAULT 0,
    notify_enabled    INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL
);

-- 策略版本：配置快照不可变，历史版本不提供更新/删除接口。
CREATE TABLE IF NOT EXISTS strategy_version (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id INTEGER NOT NULL REFERENCES strategy(id),
    version_no  INTEGER NOT NULL,
    config_json TEXT    NOT NULL,
    note        TEXT,
    created_at  TEXT    NOT NULL,
    UNIQUE (strategy_id, version_no)
);
CREATE INDEX IF NOT EXISTS idx_strategy_version_strategy
    ON strategy_version (strategy_id);

-- 回测运行记录（07 号票）：一次回测一行。params_json 保存补齐默认值后的实际运行参数快照，
-- summary_json 在 done 时写入完整统计与 boundaries；status 只允许 running/done/failed。
CREATE TABLE IF NOT EXISTS backtest_run (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_version_id INTEGER NOT NULL REFERENCES strategy_version(id),
    start_date          TEXT    NOT NULL,
    end_date            TEXT    NOT NULL,
    benchmark           TEXT    NOT NULL,
    params_json         TEXT    NOT NULL,
    engine_version      TEXT    NOT NULL,
    include_gross       INTEGER NOT NULL DEFAULT 0,
    status              TEXT    NOT NULL CHECK (status IN ('running', 'done', 'failed')),
    summary_json        TEXT,
    error               TEXT,
    elapsed_ms          INTEGER,
    created_at          TEXT    NOT NULL,
    started_at          TEXT,
    finished_at         TEXT
);
CREATE INDEX IF NOT EXISTS idx_backtest_run_status
    ON backtest_run (status);

-- 逐日净值快照：与 backtest_run 的 done 状态在同一事务里批量写入，done 之前读不到半截数据。
CREATE TABLE IF NOT EXISTS backtest_daily (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER NOT NULL REFERENCES backtest_run(id),
    trade_date      TEXT    NOT NULL,
    nav             REAL    NOT NULL,
    benchmark_nav   REAL,
    gross_nav       REAL,
    total_value     REAL    NOT NULL,
    cash            REAL    NOT NULL,
    position_count  INTEGER NOT NULL,
    positions_json  TEXT    NOT NULL,
    UNIQUE (run_id, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_backtest_daily_run
    ON backtest_daily (run_id);

-- 回测订单明细：每个「信号日 × 执行日 × 标的 × 方向」的主动委托一行。
CREATE TABLE IF NOT EXISTS backtest_order (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id           INTEGER NOT NULL REFERENCES backtest_run(id),
    created_date     TEXT    NOT NULL,
    executed_date    TEXT    NOT NULL,
    code             TEXT    NOT NULL,
    side             TEXT    NOT NULL CHECK (side IN ('buy', 'sell')),
    requested_shares REAL    NOT NULL,
    filled_shares    REAL    NOT NULL,
    price            REAL,
    gross_amount     REAL,
    commission       REAL    NOT NULL DEFAULT 0,
    stamp_duty       REAL    NOT NULL DEFAULT 0,
    transfer_fee     REAL    NOT NULL DEFAULT 0,
    status           TEXT    NOT NULL CHECK (status IN ('filled', 'partial', 'rejected')),
    reason           TEXT,
    target_weight    REAL,
    force_sell       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_backtest_order_run
    ON backtest_order (run_id);
CREATE INDEX IF NOT EXISTS idx_backtest_order_run_status
    ON backtest_order (run_id, status);
"""


# 建表与切 WAL 的一次性初始化：按库路径缓存，进程内只做一次
_INIT_LOCK = threading.Lock()
_INITIALIZED: set[str] = set()


class RuleValidationError(ValueError):
    """规则参数不合格，消息面向用户，可直接展示。"""


def db_path(meta_dir: Path | str) -> Path:
    return Path(meta_dir) / DB_FILENAME


def connect(meta_dir: Path | str, timezone: str = "Asia/Shanghai") -> sqlite3.Connection:
    """打开 meta.db。只做连接级设置；切 WAL 与建表每个库只在首次打开时做一次。

    这里刻意不再逐次执行 `PRAGMA journal_mode=WAL` 与 `executescript(SCHEMA)`：
    两者都要拿写锁，而预警列表这类接口是纯读的。新建库（新机器首次启动）时尤其致命——
    第一个把库切到 WAL 的连接要独占锁，同时进来的连接直接拿到 SQLITE_BUSY，
    走不到 busy 重试（实测 6 并发首波约 2/10 次失败），于是首个打开的页面偶发 500。
    """
    path = db_path(meta_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 文件不存在或为空 = 新库，必须建表；否则交给进程内缓存判断
    fresh = not path.exists() or path.stat().st_size == 0
    conn = sqlite3.connect(path, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    _ensure_schema(path, force=fresh)
    return conn


def _ensure_schema(path: Path, *, force: bool = False) -> None:
    """建表并切换到 WAL：同一路径在进程内只做一次，重试扛住并发首波。"""
    key = str(path.resolve())
    if not force and key in _INITIALIZED:
        return
    with _INIT_LOCK:
        if not force and key in _INITIALIZED:
            return
        conn = sqlite3.connect(path, timeout=30.0, isolation_level=None)
        try:
            _retry_locked(lambda: conn.execute("PRAGMA journal_mode=WAL"))
            _retry_locked(lambda: conn.executescript(SCHEMA))
        finally:
            conn.close()
        _INITIALIZED.add(key)


def _retry_locked(action, attempts: int = 5, delay: float = 0.2):
    """`database is locked` 时退避重试。切换 WAL 与 DDL 拿锁失败不会自动等，只能自己重试。"""
    for attempt in range(attempts):
        try:
            return action()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == attempts - 1:
                raise
            time.sleep(delay * (attempt + 1))
    return None


def now_iso(timezone: str = "Asia/Shanghai") -> str:
    return datetime.now(ZoneInfo(timezone)).isoformat(timespec="seconds")


# 写事务 / 短写操作遇到 SQLite 瞬时锁错误时的重开连接重试参数
# （Windows + WAL 下与另一写事务并发时新连接可能瞬时拿到 readonly / locked / busy，
#   `busy_timeout` 对 SQLITE_READONLY 不生效，关闭连接重开重试即可恢复）
TRANSIENT_SQLITE_TOKENS = ("readonly", "locked", "busy")
WRITE_RETRY_ATTEMPTS = 25
WRITE_RETRY_BASE_DELAY = 0.02
WRITE_RETRY_MAX_DELAY = 0.2


def is_transient_sqlite_error(exc: sqlite3.OperationalError) -> bool:
    """判断是否为 SQLite 瞬时锁/只读类错误（readonly / locked / busy）。"""
    message = str(exc).lower()
    return any(token in message for token in TRANSIENT_SQLITE_TOKENS)


def retry_transient_sqlite(
    action: Callable[[], T],
    *,
    attempts: int = WRITE_RETRY_ATTEMPTS,
    base_delay: float = WRITE_RETRY_BASE_DELAY,
    max_delay: float = WRITE_RETRY_MAX_DELAY,
) -> T:
    """执行 action；遇到 SQLite 瞬时锁错误时有上限退避重试，其余异常原样抛出。"""
    last_error: sqlite3.OperationalError | None = None
    for attempt in range(attempts):
        try:
            return action()
        except sqlite3.OperationalError as exc:
            if not is_transient_sqlite_error(exc):
                raise
            last_error = exc
            time.sleep(min(base_delay * (attempt + 1), max_delay))
    assert last_error is not None
    raise last_error


def run_write_transaction(
    meta_dir: Path | str, timezone: str, action: Callable[[sqlite3.Connection], T]
) -> T:
    """在 `BEGIN IMMEDIATE ... COMMIT` 短事务里执行写操作，返回 action 结果。

    并发工作线程各自写 `meta.db` 时，`BEGIN IMMEDIATE` 可能瞬时拿到 `SQLITE_READONLY`
    （`attempt to write a readonly database`）或 busy/locked；同一连接重试不恢复，关闭连接
    重开再试即可。这里对 `readonly / locked / busy` 做有上限的退避重试，
    其余异常（约束冲突、业务异常）原样抛出并回滚。
    """

    def attempt() -> T:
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
        finally:
            conn.close()

    return retry_transient_sqlite(attempt)


@dataclass(frozen=True)
class Rule:
    id: int
    type: str
    name: str
    scope: str
    scope_code: str | None
    window: int
    threshold: float | None
    enabled: bool
    created_at: str

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "name": self.name,
            "scope": self.scope,
            "scopeCode": self.scope_code,
            "window": self.window,
            "threshold": self.threshold,
            "enabled": self.enabled,
            "createdAt": self.created_at,
        }


def _row_to_rule(row: sqlite3.Row) -> Rule:
    return Rule(
        id=int(row["id"]),
        type=row["type"],
        name=row["name"],
        scope=row["scope"],
        scope_code=row["scope_code"],
        window=int(row["window"]),
        threshold=None if row["threshold"] is None else float(row["threshold"]),
        enabled=bool(row["enabled"]),
        created_at=row["created_at"],
    )
