# -*- coding: utf-8 -*-
"""行业分类导入的行为契约：E1–E7 拒绝、W1–W5 警告、整表替换、审计留痕。

测试用一份极小的 xlsx（四张表、十几只股票）自己造，不依赖 5000 行的真实文件；
`min_stock_rows` 只在这类小文件里开小口子（生产固定 4000），E6 的判定逻辑本身照旧走。
写 xlsx 只用 openpyxl 的写入接口造夹具，应用代码只读取。
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook

import app.import_industry as industry_cli
from app.services import industry_import
from app.services.industry import snapshot
from app.services.industry_import import (
    SHEET_STOCKS,
    SHEET_SW1,
    SHEET_SW2,
    SHEET_SW3,
    import_industry,
)
from app.storage.meta_db import connect
from tests.factories import market_rows, write_market

HEADERS = {
    SHEET_SW1: ["sw1", "sw1_code", "sw1_index"],
    SHEET_SW2: ["sw1", "sw2", "sw2_code", "sw2_index"],
    SHEET_SW3: ["sw1", "sw2", "sw3", "sw3_code", "sw3_index", "count_2021"],
    SHEET_STOCKS: ["code", "stock_name", "sw1", "sw2", "sw3", "sw3_code", "since"],
}

L1 = [
    ("农林牧渔", "110000", "801010"),
    ("银行", "480000", "801780"),
]
L2 = [
    ("农林牧渔", "种植业", "110100", "801016"),
    ("银行", "股份制银行Ⅱ", "480100", "801782"),
]
L3 = [
    ("农林牧渔", "种植业", "种子", "110101", "850111", "8"),
    ("农林牧渔", "种植业", "粮食种植", "110102", "850112", "2"),
    ("银行", "股份制银行Ⅱ", "股份制银行Ⅲ", "480301", "850831", "10"),
]

SEED = ("农林牧渔", "种植业", "种子", "110101")
GRAIN = ("农林牧渔", "种植业", "粮食种植", "110102")
BANK = ("银行", "股份制银行Ⅱ", "股份制银行Ⅲ", "480301")


def stock_rows(count: int = 12) -> list[tuple]:
    """十几只票，分摊到三个三级行业；代码形如 sh.600000…"""
    rows = []
    for index in range(count):
        sw1, sw2, sw3, code = (SEED, GRAIN, BANK)[index % 3]
        rows.append((f"sh.6000{index:02d}", f"股票{index}", sw1, sw2, sw3, code, "2021-07-30"))
    return rows


_MISSING = object()


def build_book(
    *,
    l1=_MISSING,
    l2=_MISSING,
    l3=_MISSING,
    stocks=_MISSING,
    headers: dict[str, list[str]] | None = None,
    extra_cells: dict[str, list] | None = None,
) -> bytes:
    """按给定行造工作簿。传 None 表示整张表缺席；`headers` 可换表头（造缺列）。"""
    data = {
        SHEET_SW1: L1 if l1 is _MISSING else l1,
        SHEET_SW2: L2 if l2 is _MISSING else l2,
        SHEET_SW3: L3 if l3 is _MISSING else l3,
        SHEET_STOCKS: stock_rows() if stocks is _MISSING else stocks,
    }
    book = Workbook()
    book.remove(book.active)
    for title, rows in data.items():
        if rows is None:  # None = 整张表缺席
            continue
        sheet = book.create_sheet(title)
        head = (headers or {}).get(title) or HEADERS[title]
        sheet.append(head)
        tail = (extra_cells or {}).get(title) or []
        for row in rows:
            sheet.append(list(row) + list(tail))
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def _small_threshold(monkeypatch):
    """小样本文件绕过 E6 的 4000 行下限；E6 本身由下面那条用例把阈值调回来验。"""
    monkeypatch.setattr(industry_import, "MIN_STOCK_ROWS", 5)


@pytest.fixture
def book() -> bytes:
    return build_book()


@pytest.fixture
def meta(local_settings):
    return local_settings


def _import(meta, data: bytes, **kwargs):
    return import_industry(meta, "cli", file_bytes=data, file_name="industry.xlsx", **kwargs)


def _audits(meta) -> list[dict]:
    conn = connect(meta.meta_dir)
    try:
        return [
            dict(row)
            for row in conn.execute("SELECT * FROM industry_import ORDER BY id")
        ]
    finally:
        conn.close()


def _stock_codes(meta) -> dict[str, str]:
    conn = connect(meta.meta_dir)
    try:
        return {
            row["code"]: row["sw3_code"]
            for row in conn.execute("SELECT code, sw3_code FROM stock_industry")
        }
    finally:
        conn.close()


def test_imports_snapshot_and_answers_one_stock(meta, book):
    result = _import(meta, book)

    assert result.ok, result.errors
    preview = result.preview
    assert preview is not None
    assert preview.written_rows == 12
    assert preview.coverage == 12
    assert preview.added == 12 and preview.changed == 0 and preview.removed == 0
    assert preview.level_counts == {"sw1": 2, "sw2": 2, "sw3": 3}

    view = snapshot(meta.meta_dir)
    assert view.version > 0
    assert view.coverage == 12
    found = view.lookup("sh.600000")
    assert found is not None
    assert (found.sw1, found.sw2, found.sw3) == ("农林牧渔", "种植业", "种子")
    assert found.sw1_code == "110000"
    # 文件里没有的股票没有归属：不套用任何旧值，也不造「未分类」
    assert view.lookup("sz.000001") is None


def test_audit_records_every_successful_attempt(meta, book):
    _import(meta, book)

    (row,) = _audits(meta)
    assert row["result"] == "ok"
    assert row["source"] == "cli"
    assert row["file_name"] == "industry.xlsx"
    assert len(row["sha256"]) == 64
    assert row["file_rows"] == 12
    assert row["written_rows"] == 12
    assert row["coverage"] == 12
    assert row["warning_count"] == 0
    assert row["elapsed_ms"] >= 0


def test_importing_same_file_twice_changes_nothing(meta, book):
    _import(meta, book)
    first = snapshot(meta.meta_dir).version
    before = _stock_codes(meta)

    result = _import(meta, book)

    assert result.ok
    assert (result.preview.added, result.preview.changed, result.preview.removed) == (0, 0, 0)
    assert snapshot(meta.meta_dir).version > first
    assert _stock_codes(meta) == before


def test_importing_after_changing_one_stock_reports_the_delta(meta):
    _import(meta, build_book())
    stocks = [list(row) for row in stock_rows()]
    stocks[0][2:6] = ["银行", "股份制银行Ⅱ", "股份制银行Ⅲ", "480301"]

    result = _import(meta, build_book(stocks=stocks))

    assert result.ok
    assert (result.preview.added, result.preview.changed, result.preview.removed) == (0, 1, 0)


@pytest.mark.parametrize("missing_sheet", [SHEET_SW1, SHEET_SW2, SHEET_SW3, SHEET_STOCKS])
def test_missing_sheet_rejects_batch_and_keeps_old_snapshot(meta, missing_sheet):
    _import(meta, build_book())
    good = snapshot(meta.meta_dir)
    before = _stock_codes(meta)

    bad = build_book(**{_arg_name(missing_sheet): None})
    result = _import(meta, bad)

    assert not result.ok
    assert result.errors[0].code == "E1"
    assert missing_sheet in result.errors[0].message
    # 旧快照逐行不变
    assert _stock_codes(meta) == before
    assert snapshot(meta.meta_dir).version == good.version
    assert _audits(meta)[-1]["result"] == "failed"


def _arg_name(sheet: str) -> str:
    return {SHEET_SW1: "l1", SHEET_SW2: "l2", SHEET_SW3: "l3", SHEET_STOCKS: "stocks"}[sheet]


def test_missing_column_names_the_column(meta):
    headers = dict(HEADERS)
    headers[SHEET_STOCKS] = ["code", "sw1", "sw2", "sw3"]  # 掉 sw3_code

    result = _import(meta, build_book(headers=headers))

    assert not result.ok
    assert result.errors[0].code == "E1"
    assert "sw3_code" in result.errors[0].message


def test_bad_stock_code_is_rejected_with_position(meta):
    stocks = [list(row) for row in stock_rows()]
    stocks[3][0] = "600004"  # 裸代码：不接受

    result = _import(meta, build_book(stocks=stocks))

    assert not result.ok
    issue = result.errors[0]
    assert issue.code == "E2"
    assert issue.location == "个股归属!第 5 行"
    assert "600004" in issue.message


def test_duplicate_stock_code_is_rejected(meta):
    stocks = [list(row) for row in stock_rows()]
    stocks[1][0] = stocks[0][0]

    result = _import(meta, build_book(stocks=stocks))

    assert not result.ok
    assert result.errors[0].code == "E3"


def test_unknown_sw3_code_is_rejected(meta):
    stocks = [list(row) for row in stock_rows()]
    stocks[0][5] = "999999"

    result = _import(meta, build_book(stocks=stocks))

    assert not result.ok
    assert result.errors[0].code == "E4"
    assert "999999" in result.errors[0].message


def test_hierarchy_conflict_is_rejected(meta):
    stocks = [list(row) for row in stock_rows()]
    stocks[0][2] = "银行"  # sw3_code 仍是种子的 110101

    result = _import(meta, build_book(stocks=stocks))

    assert not result.ok
    assert result.errors[0].code == "E5"


def test_two_levels_under_two_parents_is_rejected(meta):
    l2 = L2 + [("农林牧渔", "种植业", "110100", "801016")]  # 同一二级代码两行

    result = _import(meta, build_book(l2=l2))

    assert not result.ok
    assert result.errors[0].code == "E5"


def test_too_few_valid_rows_is_rejected(meta, book, monkeypatch):
    monkeypatch.setattr(industry_import, "MIN_STOCK_ROWS", 4000)

    result = _import(meta, book)

    assert not result.ok
    assert result.errors[0].code == "E6"
    assert "4000" in result.errors[0].message
    assert _audits(meta)[-1]["file_rows"] == 12


def test_empty_industry_names_are_dropped_not_classified(meta):
    stocks = [list(row) for row in stock_rows()]
    stocks[0][2] = stocks[0][3] = stocks[0][4] = ""

    result = _import(meta, build_book(stocks=stocks))

    assert result.ok
    assert result.preview.coverage == 11
    assert any(issue.code == "W3" for issue in result.preview.warnings)
    assert "sh.600000" not in _stock_codes(meta)
    assert snapshot(meta.meta_dir).lookup("sh.600000") is None


def test_declining_coverage_warns_but_still_replaces(meta):
    _import(meta, build_book())

    result = _import(meta, build_book(stocks=stock_rows(8)))

    assert result.ok
    assert result.preview.coverage == 8
    assert result.preview.coverage_delta == -4
    assert result.preview.removed == 4
    assert any(issue.code == "W4" for issue in result.preview.warnings)
    assert len(_stock_codes(meta)) == 8


def test_undeclared_columns_are_ignored_with_warning(meta):
    headers = dict(HEADERS)
    headers[SHEET_STOCKS] = HEADERS[SHEET_STOCKS] + ["备注"]
    extra = {SHEET_STOCKS: ["留给未来的列"]}

    result = _import(meta, build_book(headers=headers, extra_cells=extra))

    assert result.ok
    assert any(issue.code == "W5" and "备注" in issue.message for issue in result.preview.warnings)


def test_quote_library_mismatch_only_warns(meta, book):
    # 行情库里有 sh.600000 / sh.600001，另有 file 里没有的 sh.600999
    write_market(
        meta,
        market_rows("sh.600000", [10.0])
        + market_rows("sh.600001", [11.0])
        + market_rows("sh.600999", [12.0]),
    )

    result = _import(meta, book)

    assert result.ok
    codes = {issue.code for issue in result.preview.warnings}
    assert {"W1", "W2"} <= codes
    # 归属照写：行情到位后直接生效
    assert "sh.600011" in _stock_codes(meta)


def test_node_table_errors_reject_batch(meta):
    """行业表自身的错也要整批拒绝，不能因为个股没引用就静默丢掉一个节点。"""
    l3 = L3 + [("农林牧渔", "种植业", "其他种植业", "1101", "850114", "1")]

    result = _import(meta, build_book(l3=l3))

    assert not result.ok
    assert result.errors[0].code == "E2"
    assert "三级行业" in (result.errors[0].location or "")


def test_duplicate_level3_name_is_rejected(meta):
    l3 = L3 + [("农林牧渔", "种植业", "种子", "110104", "850119", "1")]

    result = _import(meta, build_book(l3=l3))

    assert not result.ok
    assert result.errors[0].code == "E5"


def test_unknown_level3_parent_is_rejected(meta):
    l3 = L3 + [("农林牧渔", "林业", "林业Ⅲ", "110301", "850131", "1")]

    result = _import(meta, build_book(l3=l3))

    assert not result.ok
    assert result.errors[0].code == "E5"
    assert "林业" in result.errors[0].message


def test_dry_run_writes_nothing(meta, book):
    result = _import(meta, book, dry_run=True)

    assert result.ok
    assert result.preview is not None
    assert result.preview.added == 12
    assert result.audit is None
    assert snapshot(meta.meta_dir).version == 0
    assert _audits(meta) == []
    assert _stock_codes(meta) == {}


def test_write_failure_rolls_back_and_leaves_failed_audit(meta, book, monkeypatch):
    _import(meta, book)
    good = snapshot(meta.meta_dir)
    before = _stock_codes(meta)

    def explode(conn, plan):
        conn.execute("DELETE FROM stock_industry")  # 写到一半失败
        raise RuntimeError("磁盘写满")

    monkeypatch.setattr(industry_import, "_copy_snapshot", explode)

    with pytest.raises(RuntimeError):
        _import(meta, build_book(stocks=stock_rows(6)))

    assert _stock_codes(meta) == before
    assert snapshot(meta.meta_dir).version == good.version
    assert _audits(meta)[-1]["result"] == "failed"
    assert "磁盘写满" in _audits(meta)[-1]["detail"]


def test_missing_default_file_is_a_failed_attempt(meta):
    result = import_industry(meta, "cli")

    assert not result.ok
    assert result.errors[0].code == "E7"
    assert _audits(meta)[-1]["result"] == "failed"


def test_corrupt_workbook_is_rejected(meta):
    result = _import(meta, b"this is not a workbook")

    assert not result.ok
    assert result.errors[0].code == "E7"


def test_snapshot_children_and_levels(meta, book):
    _import(meta, book)

    view = snapshot(meta.meta_dir)
    level1 = view.level(1)
    assert [node.name for node in level1] == ["农林牧渔", "银行"]
    assert [node.name for node in view.children("110000")] == ["种植业"]
    assert level1[0].code == "110000" and level1[0].level == 1


def _write_default_book(meta, data: bytes) -> None:
    path = Path(meta.industry_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_cli_import_records_ok_attempt(meta, book, monkeypatch):
    _write_default_book(meta, book)
    monkeypatch.setattr(industry_cli, "load_settings", lambda: meta)

    assert industry_cli.main(["--yes"]) == 0

    assert _audits(meta)[-1]["result"] == "ok"
    assert snapshot(meta.meta_dir).coverage == 12


def test_cli_failure_still_writes_audit(meta, monkeypatch):
    _write_default_book(meta, build_book(l1=None))
    monkeypatch.setattr(industry_cli, "load_settings", lambda: meta)

    assert industry_cli.main(["--yes"]) == 1

    last = _audits(meta)[-1]
    assert last["result"] == "failed"
    assert "E1" in last["detail"]


REAL_BOOK = (
    Path(__file__).resolve().parents[3] / "docs" / "data" / "申万行业分类2021.xlsx"
)


@pytest.mark.skipif(not REAL_BOOK.is_file(), reason="仓库里没有真实的申万工作簿")
def test_real_workbook_yields_31_134_346_and_full_coverage(meta):
    """验收第一条：真实工作簿（5216 行）导入后 31 / 134 / 346 / 5216 都能读出来。"""
    result = import_industry(
        meta, "cli", file_bytes=REAL_BOOK.read_bytes(), file_name=REAL_BOOK.name
    )

    assert result.ok, result.errors
    assert result.preview.level_counts == {"sw1": 31, "sw2": 134, "sw3": 346}
    assert result.preview.coverage == 5216
    assert result.preview.written_rows == 5216

    view = snapshot(meta.meta_dir)
    assert view.coverage == 5216
    assert len(view.stock_sw3) == 5216
    found = view.lookup("sh.600000")
    assert found is not None and found.sw1 == "银行" and found.sw3 == "股份制银行Ⅲ"
