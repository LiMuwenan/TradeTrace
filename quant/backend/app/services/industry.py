# -*- coding: utf-8 -*-
"""行业快照的读取：当前行业树 + 「这只票属于哪个一级行业」。

三条纪律来自 ADR 0018 与决策票 `.scratch/industry/02-storage-snapshot.md`：

- **只保当前快照**：读不出历史归属，任何回溯都按当前分类执行；
- **版本键是导入记录的 id**：`MAX(id) WHERE result='ok'`，不用文件 mtime——
  `meta.db` 随整库同步，恢复旧库时 mtime 会骗人，id 不会；
- **进程内缓存按版本失效**：导入后下一个请求自动换新，不需要重启，也不会读到半份数据
  （写入是单事务，读到的要么是旧快照要么是新快照）。

读取直接查库：5216 行归属 + 500 个行业节点，相对于一次页面请求可以忽略。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from app.storage.meta_db import connect

LEVEL_LABELS = {1: "一级", 2: "二级", 3: "三级"}


@dataclass(frozen=True)
class IndustryNode:
    """行业树上的一个节点。一级的 `parent_code` 为 None。"""

    code: str
    level: int
    name: str
    parent_code: str | None = None
    index_code: str | None = None

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "level": self.level,
            "name": self.name,
            "parentCode": self.parent_code,
            "indexCode": self.index_code,
        }


@dataclass(frozen=True)
class StockIndustry:
    """一只票的完整归属。没有行业的股票不产出这个对象，调用方拿到 None。"""

    code: str
    sw3_code: str
    sw3: str
    sw2_code: str
    sw2: str
    sw1_code: str
    sw1: str

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "sw1": self.sw1,
            "sw1Code": self.sw1_code,
            "sw2": self.sw2,
            "sw2Code": self.sw2_code,
            "sw3": self.sw3,
            "sw3Code": self.sw3_code,
        }


@dataclass(frozen=True)
class IndustrySnapshot:
    """某一版分类的只读视图。导入之后旧实例不再变。"""

    version: int
    nodes: Mapping[str, IndustryNode]
    stock_sw3: Mapping[str, str]
    imported_at: str | None
    coverage: int

    @property
    def is_empty(self) -> bool:
        return not self.nodes

    def node(self, code: str) -> IndustryNode | None:
        return self.nodes.get(code)

    def level(self, level: int) -> list[IndustryNode]:
        """某一层的全部节点，按代码升序（与工作簿里的顺序一致）。"""
        return sorted(
            (node for node in self.nodes.values() if node.level == level),
            key=lambda node: node.code,
        )

    def children(self, parent_code: str) -> list[IndustryNode]:
        """某个行业的直接下级，按代码升序。"""
        return sorted(
            (node for node in self.nodes.values() if node.parent_code == parent_code),
            key=lambda node: node.code,
        )

    def lookup(self, code: str) -> StockIndustry | None:
        """股票代码 → 一/二/三级归属。无归属或分类残缺时返回 None，不猜。"""
        sw3_code = self.stock_sw3.get(code)
        if not sw3_code:
            return None
        sw3 = self.nodes.get(sw3_code)
        if sw3 is None:
            return None
        sw2 = self.nodes.get(sw3.parent_code or "")
        if sw2 is None:
            return None
        sw1 = self.nodes.get(sw2.parent_code or "")
        if sw1 is None:
            return None
        return StockIndustry(
            code=code,
            sw3_code=sw3.code,
            sw3=sw3.name,
            sw2_code=sw2.code,
            sw2=sw2.name,
            sw1_code=sw1.code,
            sw1=sw1.name,
        )


# 快照缓存：行业树 + 5216 行归属每次请求重查没必要，版本不变就复用
_CACHE: dict[str, tuple[int, IndustrySnapshot]] = {}
_CACHE_LOCK = threading.Lock()


def snapshot(meta_dir: Path | str) -> IndustrySnapshot:
    """读取当前生效的行业快照。没有导入过时返回空快照（version=0）。"""
    key = str(Path(meta_dir).resolve())
    conn = connect(meta_dir)
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(id), 0) AS version FROM industry_import WHERE result = 'ok'"
        ).fetchone()
        version = int(row["version"])
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
        if cached is not None and cached[0] == version:
            return cached[1]
        loaded = _load(conn, version)
        with _CACHE_LOCK:
            _CACHE[key] = (version, loaded)
        return loaded
    finally:
        conn.close()


def lookup(meta_dir: Path | str, code: str) -> StockIndustry | None:
    """便捷入口：只要一只票的归属。"""
    return snapshot(meta_dir).lookup(code)


def clear_cache() -> None:
    """清空进程内缓存。测试用；生产靠版本号失效。"""
    with _CACHE_LOCK:
        _CACHE.clear()


def _load(conn, version: int) -> IndustrySnapshot:
    nodes = {
        row["code"]: IndustryNode(
            code=row["code"],
            level=int(row["level"]),
            name=row["name"],
            parent_code=row["parent_code"],
            index_code=row["index_code"],
        )
        for row in conn.execute("SELECT code, level, name, parent_code, index_code FROM industry_node")
    }
    stock_sw3 = {
        row["code"]: row["sw3_code"]
        for row in conn.execute("SELECT code, sw3_code FROM stock_industry")
    }
    last = conn.execute(
        "SELECT imported_at, coverage FROM industry_import WHERE result = 'ok'"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return IndustrySnapshot(
        version=version,
        nodes=nodes,
        stock_sw3=stock_sw3,
        imported_at=None if last is None else last["imported_at"],
        coverage=0 if last is None else int(last["coverage"] or 0),
    )
