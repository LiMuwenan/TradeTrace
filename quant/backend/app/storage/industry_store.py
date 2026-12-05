# -*- coding: utf-8 -*-
"""`meta.db` 里行业快照的读取：SQL 只在这一层，服务层拿行、拼领域对象。

三张表（`industry_node` / `stock_industry` / `industry_import`）的读法只有这一份，
温度页、二级下钻、筛选的行业内范围、日报行业段都经由 `services.industry` 走到这里。

**版本键是导入记录的 id**：`MAX(id) WHERE result='ok'`，不用文件 mtime——`meta.db` 随整库
同步，恢复旧库时 mtime 会骗人，id 不会。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from app.storage.meta_db import connect


def read_version(meta_dir: Path | str) -> int:
    """当前生效快照的版本号；没导入过为 0。"""
    conn = connect(meta_dir)
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(id), 0) AS version FROM industry_import WHERE result = 'ok'"
        ).fetchone()
    finally:
        conn.close()
    return int(row["version"])


def read_snapshot(
    meta_dir: Path | str,
) -> tuple[list[sqlite3.Row], list[sqlite3.Row], sqlite3.Row | None]:
    """行业树、股票归属、最近一次成功导入的审计行。

    三张表在同一条连接里读完：写入是单事务整表替换，读到的不可能是「半份新快照」。
    """
    conn = connect(meta_dir)
    try:
        nodes = list(
            conn.execute(
                "SELECT code, level, name, parent_code, index_code FROM industry_node"
            )
        )
        stocks = list(conn.execute("SELECT code, sw3_code FROM stock_industry"))
        last = conn.execute(
            "SELECT imported_at, coverage FROM industry_import WHERE result = 'ok'"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    return nodes, stocks, last


def last_success_sha256(meta_dir: Path | str) -> str | None:
    """最近一次成功导入的文件哈希；没导过或读不出为 None。

    用它判断「这份文件是不是已经在库里」：比时间窗可靠，也不用猜用户是不是双击了。
    读不出（`meta.db` 不可读）时按「没导过」处理——宁可多写一次，也不能把该导的挡掉。
    """
    try:
        conn = connect(meta_dir)
    except sqlite3.Error:
        return None
    try:
        row = conn.execute(
            "SELECT sha256 FROM industry_import WHERE result = 'ok' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return None if row is None else row["sha256"]
