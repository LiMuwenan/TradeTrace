# -*- coding: utf-8 -*-
"""日报的行业异动区块（07 号票）：前十、样本不足不补位、四种不可用原因、失败不拖垮日报。"""
from __future__ import annotations

from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import factory
from app.services import industry_heat, notify
from app.services.industry_import import import_industry
from tests.factories import market_rows, write_market

BARS = 65
AMOUNT = 100_000_000.0

# 12 个一级行业，每个 5 只股票；涨幅按序号递增，好断言「前十」与排序
SW1 = [(f"{110000 + index * 1000:06d}", f"行业{index:02d}") for index in range(12)]


def _sheet(book, title: str, header: list[str], rows: list[tuple]) -> None:
    sheet = book.create_sheet(title)
    sheet.append(header)
    for row in rows:
        sheet.append(list(row))


def book_bytes(stocks: list[tuple]) -> bytes:
    """12 个一级 × 各一个二级 × 各一个三级；`stocks` 是 (code, sw1名, sw2名, sw3名, sw3_code)。"""
    book = Workbook()
    book.remove(book.active)
    _sheet(
        book,
        "一级行业",
        ["sw1", "sw1_code", "sw1_index"],
        [(name, code, None) for code, name in SW1],
    )
    _sheet(
        book,
        "二级行业",
        ["sw1", "sw2", "sw2_code"],
        [(name, f"{name}Ⅱ", f"{code[:3]}100") for code, name in SW1],
    )
    _sheet(
        book,
        "三级行业",
        ["sw1", "sw2", "sw3", "sw3_code"],
        [(name, f"{name}Ⅱ", f"{name}Ⅲ", f"{code[:3]}101") for code, name in SW1],
    )
    _sheet(book, "个股归属", ["code", "sw1", "sw2", "sw3", "sw3_code"], stocks)
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def industry_stock(index: int, gain: float) -> tuple[list[dict], tuple]:
    """第 index 个行业的一只票：65 根里最后一天涨 gain%，其余平盘。"""
    code = f"sh.{600000 + index:06d}"
    name = SW1[index][1]
    prices = [100.0] * (BARS - 1) + [100.0 * (1 + gain / 100)]
    rows = market_rows(code, prices)
    return rows, (code, name, f"{name}Ⅱ", f"{name}Ⅲ", f"{SW1[index][0][:3]}101")


def seed(settings, *, industries: int = 12, per_industry: int = 5) -> str:
    """每个行业 `per_industry` 只票，涨幅从 +0.5% 递增；返回交易日。"""
    rows: list[dict] = []
    stocks: list[tuple] = []
    for index in range(industries):
        for offset in range(per_industry):
            code = f"sh.{600000 + index * 10 + offset:06d}"
            gain = (index + 1) * 0.5 + offset * 0.1
            prices = [100.0] * (BARS - 1) + [100.0 * (1 + gain / 100)]
            rows += market_rows(code, prices)
            name = SW1[index][1]
            stocks.append((code, name, f"{name}Ⅱ", f"{name}Ⅲ", f"{SW1[index][0][:3]}101"))
    write_market(settings, rows)
    import_industry(settings, "cli", file_bytes=book_bytes(stocks), file_name="industry.xlsx")
    return rows[-1]["date"]


@pytest.fixture(autouse=True)
def _small_threshold(monkeypatch):
    from app.services import industry_import

    monkeypatch.setattr(industry_import, "MIN_STOCK_ROWS", 1)


def _report(settings, trade_date: str) -> dict:
    response = TestClient(factory.create_app(settings)).post(
        "/api/v1/reports/generate", json={"date": trade_date}
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["report"]


def test_moves_lists_at_most_ten_industries_sorted_by_daily_gain(local_settings):
    trade_date = seed(local_settings)

    block = _report(local_settings, trade_date)["industryMoves"]

    assert block["unavailable"] is False
    assert block["reason"] is None
    assert block["tradeDate"] == trade_date
    assert len(block["items"]) == 10
    pcts = [item["pct"] for item in block["items"]]
    assert pcts == sorted(pcts, reverse=True)
    # 涨幅最高的是最后一个行业（+6.0% 起）
    assert block["items"][0]["name"] == SW1[11][1]
    first = block["items"][0]
    assert set(first) == {"code", "name", "pct", "upCount", "sampleCount", "amountShare"}
    assert first["upCount"] == 5
    assert first["sampleCount"] == 5
    assert first["amountShare"] is not None


def test_insufficient_industries_are_not_ranked_and_do_not_fill_the_top_ten(local_settings):
    """样本不足的行业即使涨幅最高也不进榜，也不拿第 11 名补位。"""
    rows: list[dict] = []
    stocks: list[tuple] = []
    # 行业 0：只有 4 只票，涨幅 +50% —— 必须被排除
    for offset in range(4):
        code = f"sh.{600000 + offset:06d}"
        rows += market_rows(code, [100.0] * (BARS - 1) + [150.0])
        stocks.append((code, SW1[0][1], f"{SW1[0][1]}Ⅱ", f"{SW1[0][1]}Ⅲ", "110101"))
    # 行业 1..3：各 5 只，涨幅 +1% / +2% / +3%
    for index in range(1, 4):
        for offset in range(5):
            code = f"sh.{600100 + index * 10 + offset:06d}"
            rows += market_rows(code, [100.0] * (BARS - 1) + [100.0 * (1 + index / 100)])
            name = SW1[index][1]
            stocks.append((code, name, f"{name}Ⅱ", f"{name}Ⅲ", f"{SW1[index][0][:3]}101"))
    write_market(local_settings, rows)
    import_industry(local_settings, "cli", file_bytes=book_bytes(stocks), file_name="industry.xlsx")

    block = _report(local_settings, rows[-1]["date"])["industryMoves"]

    assert [item["name"] for item in block["items"]] == [SW1[3][1], SW1[2][1], SW1[1][1]]
    assert all(item["pct"] < 50 for item in block["items"])


def test_without_classification_the_reason_is_its_own(local_settings):
    trade_date = seed(local_settings, industries=3)
    # 清掉分类：模拟「还没导入」
    from app.storage.meta_db import connect

    conn = connect(local_settings.meta_dir)
    try:
        conn.execute("DELETE FROM stock_industry")
        conn.execute("DELETE FROM industry_node")
        conn.execute("DELETE FROM industry_import")
    finally:
        conn.close()
    industry_heat.industry.clear_cache()

    block = _report(local_settings, trade_date)["industryMoves"]

    assert block["unavailable"] is True
    assert block["reason"] == "no-classification"
    assert block["items"] == []


def test_without_quotes_the_reason_is_its_own(local_settings):
    import_industry(
        local_settings,
        "cli",
        file_bytes=book_bytes([("sh.600000", SW1[0][1], "行业00Ⅱ", "行业00Ⅲ", "110101")]),
        file_name="industry.xlsx",
    )

    block = _report(local_settings, "2026-12-04")["industryMoves"]

    assert block["unavailable"] is True
    assert block["reason"] == "no-quotes"
    assert block["tradeDate"] == "2026-12-04"


def test_when_no_industry_has_enough_samples_the_reason_is_no_sample(local_settings):
    trade_date = seed(local_settings, industries=2, per_industry=4)

    block = _report(local_settings, trade_date)["industryMoves"]

    assert block["unavailable"] is True
    assert block["reason"] == "no-sample"
    assert block["items"] == []


def test_the_three_reasons_are_distinct():
    """三种「没有行业信息」必须能分开说，否则手机上都长成「今日无行业异动」。"""
    from app.services import report

    reasons = {
        report.REASON_NO_CLASSIFICATION,
        report.REASON_NO_QUOTES,
        report.REASON_NO_SAMPLE,
        report.REASON_ERROR,
    }
    assert len(reasons) == 4


def test_moves_match_the_temperature_page(local_settings):
    """同一行业同一天：日报的涨幅与上涨家数必须与温度页逐字相等（同一份聚合）。"""
    trade_date = seed(local_settings)
    block = _report(local_settings, trade_date)["industryMoves"]

    response = TestClient(factory.create_app(local_settings)).get("/api/v1/industries")
    assert response.status_code == 200
    panorama = {item["code"]: item for item in response.json()["data"]["items"]}

    for item in block["items"]:
        page = panorama[item["code"]]
        assert item["pct"] == page["pct"]["d1"]
        assert item["upCount"] == page["upCount"]
        assert item["sampleCount"] == page["sampleCount"]
        assert item["amountShare"] == page["amountShare"]


def test_a_broken_industry_block_does_not_break_the_report(local_settings, monkeypatch):
    trade_date = seed(local_settings, industries=3)

    def explode(*_args, **_kwargs):
        raise RuntimeError("聚合炸了")

    monkeypatch.setattr(industry_heat, "snapshot", explode)

    content = _report(local_settings, trade_date)

    block = content["industryMoves"]
    assert block["unavailable"] is True
    assert block["reason"] == "error"
    assert block["items"] == []
    # 其余段落照常生成
    assert content["tradeDate"] == trade_date
    assert content["watchlistSummary"]["total"] == 0
    assert "maPositions" in content and "triggers" in content


def test_the_ten_industries_ride_their_own_market_message(local_settings):
    """行业异动单独一条：十行、不占行动条与观察条、数值与页面逐条相等、在预算内。"""
    trade_date = seed(local_settings)

    content = _report(local_settings, trade_date)
    messages = notify.report_messages(content)

    market = next(message for message in messages if message["name"] == "市场条")
    lines = [line for line in market["text"].splitlines() if line.startswith("- ")]
    expected = [
        f"- {item['name']} {item['pct']:+.2f}%，上涨 {item['upCount']}/{item['sampleCount']}"
        for item in content["industryMoves"]["items"]
    ]
    assert "行业异动（10 个）" in market["text"]
    assert lines == expected
    assert market["text"].splitlines()[0].startswith(f"数据日期：{trade_date}")
    assert len(market["text"].encode("utf-8")) <= notify.MESSAGE_MAX_BYTES
    # 其余两条不含行业名，分组不重叠
    others = "".join(
        message["text"] for message in messages if message["name"] != "市场条"
    )
    assert "行业异动" not in others
