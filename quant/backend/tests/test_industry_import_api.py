# -*- coding: utf-8 -*-
"""Web 上传行业分类（04 号票）：预览不写库、结构错误逐条返回、确认幂等、两条入口同结果。"""
from __future__ import annotations

from dataclasses import replace
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import factory
from app.services import industry, industry_import
from app.services.industry_import import import_industry
from app.storage.meta_db import connect
from tests.factories import market_rows, write_market

SW1 = ("农林牧渔", "110000")
SW2 = ("农林牧渔", "种植业", "110100")
SW3 = ("农林牧渔", "种植业", "种子", "110101")


def _sheet(book, title: str, header: list[str], rows: list[tuple]) -> None:
    sheet = book.create_sheet(title)
    sheet.append(header)
    for row in rows:
        sheet.append(list(row))


def book_bytes(stocks: list[tuple] | None = None, *, drop: str | None = None) -> bytes:
    """四张表的最小工作簿；`drop` 指定要删掉的那张表，用来造 E1。"""
    stocks = stocks if stocks is not None else [(f"sh.6000{index:02d}", *SW3) for index in range(6)]
    book = Workbook()
    book.remove(book.active)
    _sheet(book, "一级行业", ["sw1", "sw1_code", "sw1_index"], [(*SW1, "801010")])
    _sheet(book, "二级行业", ["sw1", "sw2", "sw2_code"], [(*SW2, "110100")])
    _sheet(book, "三级行业", ["sw1", "sw2", "sw3", "sw3_code"], [(*SW3, "110101")])
    _sheet(book, "个股归属", ["code", "sw1", "sw2", "sw3", "sw3_code"], stocks)
    if drop is not None:
        del book[drop]
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _client(settings) -> TestClient:
    return TestClient(factory.create_app(settings))


def _post(settings, path: str, data: bytes, name: str = "industry.xlsx"):
    return _client(settings).post(
        f"/api/v1{path}",
        files={"file": (name, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )


def _audit_rows(settings) -> list[dict]:
    conn = connect(settings.meta_dir)
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM industry_import ORDER BY id")]
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _small_threshold(monkeypatch):
    monkeypatch.setattr(industry_import, "MIN_STOCK_ROWS", 1)


def test_preview_reports_the_diff_without_writing(local_settings):
    industry.clear_cache()
    first = book_bytes()
    _post(local_settings, "/industries/import", first)

    # 第二份：多一只、少一只、改一只归属
    stocks = [(f"sh.6000{index:02d}", *SW3) for index in range(5)]
    stocks.append(("sh.600099", *SW3))
    second = book_bytes(stocks)

    response = _post(local_settings, "/industries/import/preview", second)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["result"] == "ok"
    assert data["dryRun"] is True
    preview = data["preview"]
    assert preview["added"] == 1
    assert preview["removed"] == 1
    assert preview["changed"] == 0
    assert preview["coverage"] == 6
    assert preview["previousCoverage"] == 6
    assert preview["coverageDelta"] == 0
    # 预览不是一次导入尝试：快照与审计都没动
    assert len(_audit_rows(local_settings)) == 1
    assert industry.snapshot(local_settings.meta_dir).coverage == 6


def test_preview_returns_structural_errors_instead_of_a_preview(local_settings):
    industry.clear_cache()
    response = _post(local_settings, "/industries/import/preview", book_bytes(drop="三级行业"))

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["result"] == "failed"
    assert data["preview"] is None
    assert data["errors"][0]["code"] == "E1"
    assert "三级行业" in data["errors"][0]["message"]
    assert _audit_rows(local_settings) == []


def test_commit_writes_snapshot_and_audit_then_status_reflects_it(local_settings):
    industry.clear_cache()

    response = _post(local_settings, "/industries/import", book_bytes())

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["result"] == "ok"
    assert data["duplicate"] is False
    assert data["preview"]["writtenRows"] == 6
    assert data["audit"]["source"] == "web"
    assert data["audit"]["file_name"] == "industry.xlsx"

    rows = _audit_rows(local_settings)
    assert len(rows) == 1
    assert rows[0]["result"] == "ok"

    status = _client(local_settings).get("/api/v1/data/status").json()["data"]
    assert status["industry"]["coverage"] == 6
    assert status["industry"]["importedAt"]


def test_confirming_the_same_file_twice_writes_once(local_settings):
    industry.clear_cache()
    payload = book_bytes()
    _post(local_settings, "/industries/import", payload)

    again = _post(local_settings, "/industries/import", payload)

    assert again.status_code == 200
    data = again.json()["data"]
    assert data["duplicate"] is True
    assert data["result"] == "ok"
    assert len(_audit_rows(local_settings)) == 1


def test_non_xlsx_is_rejected_with_actionable_message(local_settings):
    response = _post(local_settings, "/industries/import/preview", b"whatever", name="industry.xls")

    assert response.status_code == 400
    assert ".xlsx" in response.json()["message"]
    assert "另存为" in response.json()["message"]


def test_empty_file_is_rejected(local_settings):
    response = _post(local_settings, "/industries/import/preview", b"")

    assert response.status_code == 400
    assert "空" in response.json()["message"]


def test_oversized_file_is_rejected_before_parsing(local_settings, monkeypatch):
    monkeypatch.setattr(industry_import, "MAX_FILE_BYTES", 128)

    response = _post(local_settings, "/industries/import/preview", book_bytes())

    assert response.status_code == 413
    assert "MB" in response.json()["message"]


def test_corrupt_workbook_is_reported_as_e7(local_settings):
    response = _post(local_settings, "/industries/import/preview", b"not a workbook")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["result"] == "failed"
    assert data["errors"][0]["code"] == "E7"


def test_web_and_cli_imports_produce_identical_snapshots(local_settings, tmp_path):
    """两条入口同一份文件：快照逐行相同（校验只有一份，结果不会两边不一样）。"""
    industry.clear_cache()
    payload = book_bytes()

    cli_settings = replace(
        local_settings,
        raw_dir=tmp_path / "cli-raw",
        parquet_dir=tmp_path / "cli-parquet",
        meta_dir=tmp_path / "cli-meta",
    )
    import_industry(cli_settings, "cli", file_bytes=payload, file_name="industry.xlsx")
    _post(local_settings, "/industries/import", payload)

    def dump(settings):
        conn = connect(settings.meta_dir)
        try:
            nodes = [
                tuple(row)
                for row in conn.execute(
                    "SELECT code, level, name, parent_code, index_code FROM industry_node ORDER BY code"
                )
            ]
            stocks = [
                tuple(row)
                for row in conn.execute("SELECT code, sw3_code FROM stock_industry ORDER BY code")
            ]
        finally:
            conn.close()
        return nodes, stocks

    assert dump(cli_settings) == dump(local_settings)


def test_import_keeps_old_snapshot_when_the_new_file_is_rejected(local_settings):
    industry.clear_cache()
    _post(local_settings, "/industries/import", book_bytes())

    response = _post(local_settings, "/industries/import", book_bytes(drop="个股归属"))

    assert response.status_code == 200
    assert response.json()["data"]["result"] == "failed"
    # 旧快照仍然可读：一次按错不会把现有归属清空
    view = industry.snapshot(local_settings.meta_dir)
    assert view.coverage == 6
    assert view.lookup("sh.600000") is not None
