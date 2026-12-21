# -*- coding: utf-8 -*-
"""用户记录库 meta.db：规则定义与触发态变更记录的表结构与写入契约。"""
from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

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

-- 投递记录：每次尝试一行。event_id / plan_event_id 分别指向规则事件与计划事件，
-- 二者互斥且都可为空（都为空表示设置页测试通知或日报，不占每日额度）
CREATE TABLE IF NOT EXISTS notification_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id      INTEGER REFERENCES rule_state_event(id),
    plan_event_id INTEGER REFERENCES plan_event(id),
    trade_date    TEXT    NOT NULL,
    channel       TEXT,
    result        TEXT    NOT NULL CHECK (result IN ('ok', 'fallback', 'failed')),
    detail        TEXT,
    attempted_at  TEXT    NOT NULL,
    CHECK (event_id IS NULL OR plan_event_id IS NULL)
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

-- 持仓快照（协议 v1）：只保留当前生效的一份，单事务整份替换，不留历史。
-- skipped / unmapped 存 JSON：前者供幂等与陈旧响应回放，后者只作提示、不存为持仓行。
CREATE TABLE IF NOT EXISTS holding_snapshot (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    snapshot_id    TEXT    NOT NULL,
    generated_at   TEXT    NOT NULL,
    stored_at      TEXT    NOT NULL,
    data_revision  INTEGER NOT NULL,
    row_count      INTEGER NOT NULL,
    code_count     INTEGER NOT NULL,
    account_count  INTEGER NOT NULL,
    skipped        TEXT    NOT NULL DEFAULT '[]',
    unmapped       TEXT    NOT NULL DEFAULT '[]'
);

-- 持仓明细：按 (accountId, code) 存一行；code 为归一后的 sh./sz./bj. 形式
CREATE TABLE IF NOT EXISTS holding_row (
    account_id        TEXT    NOT NULL,
    code              TEXT    NOT NULL,
    account_name      TEXT    NOT NULL,
    name              TEXT    NOT NULL,
    shares            INTEGER NOT NULL,
    avg_cost          REAL    NOT NULL,
    cycle_cost        REAL    NOT NULL,
    cycle_start_date  TEXT    NOT NULL,
    PRIMARY KEY (account_id, code)
);

-- 交易计划主表（06 / 07 / 08 / 09 号票按本表演进；独立于 alert_rule / rule_state_event）。
-- 状态单调：pending → holding → exited，pending → invalidated；exited / invalidated 为终态。
-- 同一标的同时只允许一张未结束计划，由下方部分唯一索引兜底。
CREATE TABLE IF NOT EXISTS trade_plan (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    code             TEXT    NOT NULL,
    template         TEXT    NOT NULL,
    params           TEXT    NOT NULL,
    status           TEXT    NOT NULL CHECK (status IN ('pending', 'holding', 'exited', 'invalidated')),
    status_reason    TEXT,
    created_date     TEXT    NOT NULL,
    entry_date       TEXT,
    entry_source     TEXT    CHECK (entry_source IS NULL OR entry_source IN ('snapshot', 'manual')),
    entry_edge_state TEXT    NOT NULL DEFAULT 'armed' CHECK (entry_edge_state IN ('armed', 'triggered')),
    was_held         INTEGER,
    plan_capital     REAL,
    grid             TEXT,
    created_at       TEXT    NOT NULL,
    updated_at       TEXT    NOT NULL,
    ended_at         TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_trade_plan_active_code
    ON trade_plan (code) WHERE status IN ('pending', 'holding');

-- 计划事件：入场/离场提醒（06）、确认/自动收口（04/07）、到期失效/取消、格位修正（09）。
-- 唯一键保证同一交易日重跑幂等；event_type 不设 CHECK，后续票新增事件类型不必改表。
CREATE TABLE IF NOT EXISTS plan_event (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id      INTEGER NOT NULL REFERENCES trade_plan(id),
    trade_date   TEXT    NOT NULL,
    event_type   TEXT    NOT NULL,
    payload      TEXT    NOT NULL DEFAULT '{}',
    pushed_at    TEXT,
    push_channel TEXT,
    created_at   TEXT    NOT NULL,
    UNIQUE (plan_id, trade_date, event_type)
);
CREATE INDEX IF NOT EXISTS idx_plan_event_date
    ON plan_event (trade_date);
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
            _retry_locked(lambda: _migrate_notification_log(conn))
        finally:
            conn.close()
        _INITIALIZED.add(key)


def _migrate_notification_log(conn: sqlite3.Connection) -> None:
    """旧库升级：给 `notification_log` 补 `plan_event_id`，旧行仍是规则来源。

    旧表没有新列时只做 ADD COLUMN，不改任何旧数据；新列与 `event_id` 互斥由应用层
    与（新库的）CHECK 约束共同保证，旧库无法后加表级 CHECK。
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(notification_log)")}
    if "plan_event_id" not in columns:
        conn.execute(
            "ALTER TABLE notification_log ADD COLUMN plan_event_id INTEGER REFERENCES plan_event(id)"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_notify_log_plan_date "
        "ON notification_log (trade_date, plan_event_id)"
    )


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
