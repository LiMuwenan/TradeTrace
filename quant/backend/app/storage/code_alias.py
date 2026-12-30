# -*- coding: utf-8 -*-
"""换码代码映射（`meta.db` 的 `code_alias` 表）：把同一公司换码后的平行历史代码归并到主代码。

- 内置 4 对 `manual` 映射优先级最高，自动识别不得覆盖或绕过；
- 自动识别按 `ParquetStore.identical_history_pairs` 找出的代码对做连通分量归簇，
  主代码取簇内 `max(date)` 最晚者、并列取字典序更大者，写为 `source='auto'`；
- 刷新可重复执行：auto 行按最新识别结果增删改，manual 行保持不变；
- 输出映射前做一次成环检查，任何情况下都不产生 `A→B→A` 这类环。
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.storage.meta_db import connect, now_iso
from app.storage.parquet_store import ParquetStore
from app.storage.schema import normalize_code

logger = logging.getLogger(__name__)

# 自动识别的最少重叠交易日数
MIN_OVERLAP_DAYS = 250

# 内置已知换码映射（被归并代码, 主代码）；内部统一 sh.600000 / sz.000001 格式
MANUAL_ALIASES: tuple[tuple[str, str], ...] = (
    ("sz.300114", "sz.302132"),
    ("sz.000043", "sz.001914"),
    ("sz.000022", "sz.001872"),
    ("sh.600849", "sh.601607"),
)

SOURCE_MANUAL = "manual"
SOURCE_AUTO = "auto"


@dataclass(frozen=True)
class CodeAlias:
    alias_code: str
    master_code: str
    source: str
    updated_at: str

    def as_dict(self) -> dict:
        return {
            "aliasCode": self.alias_code,
            "masterCode": self.master_code,
            "source": self.source,
            "updatedAt": self.updated_at,
        }


@dataclass(frozen=True)
class AliasRefreshResult:
    """一次映射刷新后的结果统计（表中 manual / auto 行数与自动识别出的簇数）。"""

    manual_rows: int
    auto_rows: int
    clusters: int


def seed_manual_aliases(conn: sqlite3.Connection, *, timezone: str = "Asia/Shanghai") -> int:
    """写入内置 manual 映射，返回新增或改写的行数；重复调用幂等。

    已有同别名且主代码与来源均未变化时不改写行（`updated_at` 也保持不变）。
    """
    return _seed_manual(conn, now_iso(timezone))


def list_aliases(conn: sqlite3.Connection) -> list[CodeAlias]:
    """按 `alias_code` 升序返回全部映射行。"""
    rows = conn.execute(
        "SELECT alias_code, master_code, source, updated_at FROM code_alias ORDER BY alias_code"
    ).fetchall()
    return [
        CodeAlias(
            alias_code=row["alias_code"],
            master_code=row["master_code"],
            source=row["source"],
            updated_at=row["updated_at"],
        )
        for row in rows
    ]


def read_alias_map(conn: sqlite3.Connection) -> dict[str, str]:
    """返回可直接用于合并读取的 `别名 → 主代码` 映射（已消解链并剔除成环项）。"""
    raw = {
        row.alias_code: row.master_code
        for row in list_aliases(conn)
        if row.alias_code != row.master_code
    }
    return _resolve_mapping(raw)


def load_alias_map(meta_dir: Path | str, *, timezone: str = "Asia/Shanghai") -> dict[str, str]:
    """打开 `meta.db` 读取合并用的 `别名 → 主代码` 映射。"""
    conn = connect(meta_dir, timezone)
    try:
        return read_alias_map(conn)
    finally:
        conn.close()


def refresh_code_aliases(
    meta_dir: Path | str,
    parquet_dir: Path | str,
    *,
    timezone: str = "Asia/Shanghai",
    min_overlap: int = MIN_OVERLAP_DAYS,
) -> AliasRefreshResult:
    """构建/刷新代码映射：写入内置 manual 映射并重新自动识别全部 auto 簇。

    扫描 Parquet 与写库分开：先算完识别结果再进写事务，不在扫描期间占写锁。
    """
    conn = connect(meta_dir, timezone)
    try:
        return _refresh(conn, parquet_dir, timezone, min_overlap=min_overlap)
    finally:
        conn.close()


def ensure_code_aliases(
    meta_dir: Path | str,
    parquet_dir: Path | str,
    *,
    timezone: str = "Asia/Shanghai",
) -> bool:
    """`code_alias` 表为空时构建一次映射并返回 True，非空不重复全库扫描返回 False。"""
    conn = connect(meta_dir, timezone)
    try:
        exists = conn.execute("SELECT 1 FROM code_alias LIMIT 1").fetchone() is not None
        if exists:
            return False
        _refresh(conn, parquet_dir, timezone, min_overlap=MIN_OVERLAP_DAYS)
        return True
    finally:
        conn.close()


def _refresh(
    conn: sqlite3.Connection,
    parquet_dir: Path | str,
    timezone: str,
    *,
    min_overlap: int,
) -> AliasRefreshResult:
    store = ParquetStore(parquet_dir)
    pairs = store.identical_history_pairs(min_overlap=min_overlap)
    latest = store.latest_dates() if pairs else {}

    existing_manual = {
        normalize_code(row.alias_code): normalize_code(row.master_code)
        for row in list_aliases(conn)
        if row.source == SOURCE_MANUAL and row.alias_code != row.master_code
    }
    manual_map = _resolve_mapping(existing_manual)
    manual_map.update(
        {normalize_code(alias): normalize_code(master) for alias, master in MANUAL_ALIASES}
    )

    accepted_auto, clusters = _plan_auto_mapping(pairs, latest, manual_map)

    stamp = now_iso(timezone)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _seed_manual(conn, stamp)
        existing_auto = {
            row.alias_code: row.master_code
            for row in list_aliases(conn)
            if row.source == SOURCE_AUTO
        }
        removed = sorted(alias for alias in existing_auto if alias not in accepted_auto)
        changed = sorted(
            (alias, master)
            for alias, master in accepted_auto.items()
            if existing_auto.get(alias) != master
        )
        for alias in removed:
            conn.execute(
                "DELETE FROM code_alias WHERE alias_code = ? AND source = ?",
                (alias, SOURCE_AUTO),
            )
        for alias, master in changed:
            conn.execute(
                """
                INSERT INTO code_alias (alias_code, master_code, source, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(alias_code) DO UPDATE SET
                    master_code = excluded.master_code,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                WHERE code_alias.source = excluded.source
                """,
                (alias, master, SOURCE_AUTO, stamp),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    rows = list_aliases(conn)
    result = AliasRefreshResult(
        manual_rows=sum(1 for row in rows if row.source == SOURCE_MANUAL),
        auto_rows=sum(1 for row in rows if row.source == SOURCE_AUTO),
        clusters=clusters,
    )
    if changed or removed:
        logger.info(
            "代码映射刷新：新增/改写 auto 映射 %d 条、移除 %d 条（auto 共 %d 条，簇 %d 个）",
            len(changed),
            len(removed),
            result.auto_rows,
            clusters,
        )
    return result


def _seed_manual(conn: sqlite3.Connection, stamp: str) -> int:
    changed = 0
    for alias, master in MANUAL_ALIASES:
        alias_code, master_code = normalize_code(alias), normalize_code(master)
        cursor = conn.execute(
            """
            INSERT INTO code_alias (alias_code, master_code, source, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(alias_code) DO UPDATE SET
                master_code = excluded.master_code,
                source = excluded.source,
                updated_at = excluded.updated_at
            WHERE code_alias.master_code IS NOT excluded.master_code
               OR code_alias.source IS NOT excluded.source
            """,
            (alias_code, master_code, SOURCE_MANUAL, stamp),
        )
        if cursor.rowcount and cursor.rowcount > 0:
            changed += cursor.rowcount
    return changed


def _plan_auto_mapping(
    pairs: list[tuple[str, str]],
    latest: dict[str, str],
    manual_map: dict[str, str],
) -> tuple[dict[str, str], int]:
    """由平行代码对推出 `别名 → 主代码` 的 auto 映射与簇数。"""
    components = _components(pairs)
    manual_masters = set(manual_map.values())
    proposed = dict(manual_map)
    accepted: dict[str, str] = {}
    clusters = 0

    for members in components:
        clusters += 1
        referenced = {manual_map[code] for code in members if code in manual_map}
        present_masters = {code for code in members if code in manual_masters}
        pool = referenced | present_masters
        candidates = pool or set(members)
        master = max(candidates, key=lambda code: (latest.get(code, ""), code))

        for code in sorted(members):
            if code == master:
                continue
            if code in manual_map or code in manual_masters:
                continue  # manual 别名与其主代码都不被 auto 改写
            if _creates_cycle(proposed, code, master):
                logger.warning("跳过会形成映射环的识别结果：%s → %s", code, master)
                continue
            proposed[code] = master
            accepted[code] = master

    return accepted, clusters


def _components(pairs: list[tuple[str, str]]) -> list[set[str]]:
    """把代码对合并成连通分量（并查集），按最小代码排序返回。"""
    parent: dict[str, str] = {}

    def find(node: str) -> str:
        root = node
        while parent.get(root, root) != root:
            root = parent[root]
        while parent.get(node, node) != node:
            parent[node], node = root, parent[node]
        return root

    for first, second in pairs:
        parent.setdefault(first, first)
        parent.setdefault(second, second)
        root_a, root_b = find(first), find(second)
        if root_a != root_b:
            parent[max(root_a, root_b)] = min(root_a, root_b)

    groups: dict[str, set[str]] = {}
    for code in parent:
        groups.setdefault(find(code), set()).add(code)
    return [groups[root] for root in sorted(groups, key=lambda r: min(groups[r]))]


def _resolve_mapping(raw: dict[str, str]) -> dict[str, str]:
    """消解多跳链并剔除成环项，返回无环的 `别名 → 最终主代码` 映射。"""
    resolved: dict[str, str] = {}
    for alias in sorted(raw):
        master = raw[alias]
        seen = {alias}
        while master in raw:
            if master in seen:
                master = None
                break
            seen.add(master)
            master = raw[master]
        if master is not None and master != alias:
            resolved[alias] = master
    return resolved


def _creates_cycle(mapping: dict[str, str], alias: str, master: str) -> bool:
    """在无环映射 `mapping` 上新增 `alias → master` 是否形成环。"""
    current = master
    steps = 0
    while True:
        if current == alias:
            return True
        if current not in mapping:
            return False
        current = mapping[current]
        steps += 1
        if steps > len(mapping):
            return True
