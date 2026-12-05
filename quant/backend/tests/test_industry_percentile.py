# -*- coding: utf-8 -*-
"""行业内估值百分位（05 号票）：百分位口径、样本门槛、亏损股、比较范围两态。

两条测试面：
- `industry_valuation.rank()` 的纯口径（0–100 跨度、样本门槛、PE/PB 各自的分母）；
- 走 HTTP 的两态行为（命中集合、排序、字段、`why` 与结果数值一致、非法 scope 回落）。
"""
from __future__ import annotations

from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import factory
from app.services import industry, industry_valuation, screening
from app.services.industry import IndustryNode, IndustrySnapshot
from app.services.industry_import import import_industry
from tests.factories import market_rows, write_market

BANK = ("银行", "股份制银行Ⅱ", "股份制银行Ⅲ", "480301")
SEED = ("农林牧渔", "种植业", "种子", "110101")


# ------------------------------------------------------------------ 纯口径


def _view(mapping: dict[str, str]) -> IndustrySnapshot:
    """一个只有一级「银行」的最小快照，`mapping` 是 股票 → 一级代码。"""
    nodes = {"480000": IndustryNode(code="480000", level=1, name="银行")}
    return IndustrySnapshot(
        version=1,
        nodes=nodes,
        stock_sw3={},
        imported_at="2026-12-05T09:00:00+08:00",
        coverage=len(mapping),
    )


class _FakeView(IndustrySnapshot):
    """`lookup` 只按一级归属返回，省得为了纯口径测试造三层行业树。"""

    def lookup(self, code: str):  # type: ignore[override]
        from app.services.industry import StockIndustry

        sw1 = self.stock_sw3.get(code)
        if sw1 is None:
            return None
        return StockIndustry(
            code=code, sw3_code="480301", sw3="股份制银行Ⅲ",
            sw2_code="480100", sw2="股份制银行Ⅱ", sw1_code=sw1, sw1="银行",
        )


def fake_view(mapping: dict[str, str]) -> _FakeView:
    return _FakeView(
        version=1,
        nodes={"480000": IndustryNode(code="480000", level=1, name="银行")},
        stock_sw3=mapping,
        imported_at="2026-12-05T09:00:00+08:00",
        coverage=len(mapping),
    )


def test_pe_percentile_spans_zero_to_hundred():
    codes = [f"sh.{600000 + index:06d}" for index in range(24)]
    view = fake_view({code: "480000" for code in codes})
    rows = [(code, 5.0 + index, 1.0) for index, code in enumerate(codes)]

    result = industry_valuation.rank(rows, view)

    percentiles = [result[code].pe_percentile for code in codes]
    assert percentiles[0] == 0
    assert percentiles[-1] == 100
    assert percentiles == sorted(percentiles)
    # 中间值按「位次 / (n−1)」取整：第 2 名 4.35 → 4，第 7 名 26.09 → 26
    assert percentiles[1] == 4
    assert percentiles[6] == 26


def test_sample_below_twenty_returns_no_percentile():
    codes = [f"sh.{600000 + index:06d}" for index in range(19)]
    view = fake_view({code: "480000" for code in codes})
    rows = [(code, 5.0 + index, 1.0) for index, code in enumerate(codes)]

    result = industry_valuation.rank(rows, view)

    assert {item.pe_percentile for item in result.values()} == {None}
    assert result[codes[0]].sample_size == 19


def test_loss_maker_has_no_pe_percentile_but_keeps_pb():
    codes = [f"sh.{600000 + index:06d}" for index in range(20)]
    view = fake_view({code: "480000" for code in codes})
    rows = [(code, 10.0 + index, 1.0 + index * 0.1) for index, code in enumerate(codes)]
    # 亏损股：PE 为负、PB 最便宜
    rows.append(("sh.600099", -3.0, 0.5))
    view.stock_sw3["sh.600099"] = "480000"

    result = industry_valuation.rank(rows, view)

    loss = result["sh.600099"]
    assert loss.pe == -3.0
    assert loss.pe_percentile is None
    assert loss.pb_percentile == 0
    # 亏损股不进 PE 分母：分母仍是 20 只盈利股
    assert loss.sample_size == 20


def test_stock_without_industry_has_no_reading():
    view = fake_view({"sh.600000": "480000"})
    rows = [("sh.600000", 10.0, 1.0), ("sh.600001", 10.0, 1.0)]

    result = industry_valuation.rank(rows, view)

    assert set(result) == {"sh.600000"}


# ------------------------------------------------------------------ 两态行为


def _sheet(book, title: str, header: list[str], rows: list[tuple]) -> None:
    sheet = book.create_sheet(title)
    sheet.append(header)
    for row in rows:
        sheet.append(list(row))


def book_bytes(stocks: list[tuple]) -> bytes:
    book = Workbook()
    book.remove(book.active)
    _sheet(book, "一级行业", ["sw1", "sw1_code", "sw1_index"], [("农林牧渔", "110000"), ("银行", "480000")])
    _sheet(
        book,
        "二级行业",
        ["sw1", "sw2", "sw2_code"],
        [("农林牧渔", "种植业", "110100"), ("银行", "股份制银行Ⅱ", "480100")],
    )
    _sheet(
        book,
        "三级行业",
        ["sw1", "sw2", "sw3", "sw3_code"],
        [("农林牧渔", "种植业", "种子", "110101"), ("银行", "股份制银行Ⅱ", "股份制银行Ⅲ", "480301")],
    )
    _sheet(book, "个股归属", ["code", "sw1", "sw2", "sw3", "sw3_code"], stocks)
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _stock(code: str, pe: float, pb: float, *, volume: float = 1000.0) -> list[dict]:
    return market_rows(
        code,
        [10.0] * 60,
        volumes=[volume] * 60,
        turns=[1.0] * 60,
        pe_ttms=[pe] * 60,
        pb_mrqs=[pb] * 60,
        pcf_ncf_ttms=[1.0] * 60,
    )


def seed(settings, *, extra=None, seed_count: int = 3) -> None:
    """24 只银行（PE 5..28、PB 1.0..3.3）+ N 只农林牧渔（样本不足）。"""
    screening.clear_cache()
    rows: list[dict] = []
    stocks: list[tuple] = []
    for index in range(24):
        code = f"sh.{600000 + index:06d}"
        rows += _stock(code, 5.0 + index, 1.0 + index * 0.1)
        stocks.append((code, *BANK))
    for index in range(seed_count):
        code = f"sz.{1 + index:06d}"
        rows += _stock(code, 5.0 + index, 1.0)
        stocks.append((code, *SEED))
    if extra:
        rows += extra[0]
        stocks += extra[1]
    write_market(settings, rows)
    import_industry(settings, "cli", file_bytes=book_bytes(stocks), file_name="industry.xlsx")


def _client(settings) -> TestClient:
    return TestClient(factory.create_app(settings))


def run(settings, **params) -> dict:
    response = _client(settings).get("/api/v1/screenings/value", params=params)
    assert response.status_code == 200, response.text
    return response.json()["data"]


@pytest.fixture(autouse=True)
def _small_threshold(monkeypatch):
    from app.services import industry_import

    monkeypatch.setattr(industry_import, "MIN_STOCK_ROWS", 1)


def test_industry_scope_keeps_only_the_cheapest_peers(local_settings):
    seed(local_settings)

    data = run(local_settings, pct=20, scope="industry")

    assert data["params"] == {"pct": 20, "scope": "industry"}
    assert data["ranking"] == {
        "metric": "pePercentile",
        "direction": "asc",
        "label": "行业 PE 百分位",
    }
    percentiles = [item["pePercentile"] for item in data["items"]]
    assert percentiles == sorted(percentiles)
    assert percentiles and max(percentiles) <= 20
    assert data["total"] == len(data["items"])


def test_industry_scope_carries_industry_and_valuation_fields(local_settings):
    seed(local_settings)

    item = run(local_settings, pct=20, scope="industry")["items"][0]

    assert item["industry"] == {"code": "480000", "name": "银行"}
    assert item["pe"] == pytest.approx(5.0)
    assert item["pb"] == pytest.approx(1.0)
    assert item["pePercentile"] == 0
    assert item["pbPercentile"] == 0


def test_industry_scope_ignores_industries_with_fewer_than_twenty_samples(local_settings):
    seed(local_settings)

    data = run(local_settings, pct=30, scope="industry")

    codes = {item["code"] for item in data["items"]}
    assert not any(code.startswith("sz.") for code in codes)
    assert all(item["industry"]["code"] == "480000" for item in data["items"])


def test_loss_maker_enters_by_pb_percentile_and_stays_last(local_settings):
    # 亏损股：PE 为负、PB 最便宜（0.5，比所有盈利股都低）
    loss_rows = _stock("sh.600099", -5.0, 0.5)
    seed(local_settings, extra=(loss_rows, [("sh.600099", *BANK)]))

    data = run(local_settings, pct=20, scope="industry")

    codes = [item["code"] for item in data["items"]]
    assert "sh.600099" in codes
    assert codes[-1] == "sh.600099"
    loss = data["items"][-1]
    assert loss["pe"] == pytest.approx(-5.0)
    assert loss["pePercentile"] is None
    assert loss["pbPercentile"] == 0
    assert "亏损" in loss["evidence"]


def test_industry_scope_disables_the_market_cap_cutoff(local_settings):
    """小市值但便宜：全市场模式被尾部剔除，行业内模式必须还在。"""
    small = _stock("sh.600098", 5.5, 1.05, volume=10.0)
    seed(local_settings, extra=(small, [("sh.600098", *BANK)]))

    market = run(local_settings, pct=20, scope="market")
    industry_result = run(local_settings, pct=20, scope="industry")

    assert "sh.600098" not in {item["code"] for item in market["items"]}
    assert "sh.600098" in {item["code"] for item in industry_result["items"]}


def test_industry_scope_excludes_untradeable_stocks(local_settings):
    halted = market_rows(
        "sh.600097",
        [10.0] * 60,
        pe_ttms=[5.0] * 60,
        pb_mrqs=[1.0] * 60,
        tradestatus=[1] * 59 + [0],
    )
    seed(local_settings, extra=(halted, [("sh.600097", *BANK)]))

    data = run(local_settings, pct=20, scope="industry")

    assert "sh.600097" not in {item["code"] for item in data["items"]}


def test_invalid_scope_falls_back_to_market(local_settings):
    seed(local_settings)

    fallback = run(local_settings, pct=20, scope="bogus")
    market = run(local_settings, pct=20, scope="market")

    assert fallback["params"] == {"pct": 20, "scope": "market"}
    assert [item["code"] for item in fallback["items"]] == [item["code"] for item in market["items"]]


def test_market_scope_keeps_ranking_by_ep(local_settings):
    seed(local_settings)

    data = run(local_settings, pct=20, scope="market")

    assert data["ranking"] == {"metric": "ep", "direction": "desc", "label": "E/P"}
    # 全市场模式仍按 E/P 降序：PE 最小（E/P 最大）的排最前
    assert data["items"][0]["pe"] == pytest.approx(5.0)


def test_percentile_in_the_item_matches_the_why_detail(local_settings):
    seed(local_settings)

    item = run(local_settings, pct=20, scope="industry")["items"][0]
    row = next(entry for entry in item["why"] if entry["label"] == "行业 PE 百分位")

    assert row["actual"] == str(item["pePercentile"])
    assert row["expected"] == "≤ 20"
    assert row["passed"] is True
    pb_row = next(entry for entry in item["why"] if entry["label"] == "行业 PB 百分位")
    assert pb_row["actual"] == str(item["pbPercentile"])


def test_market_scope_also_reports_percentiles_as_reference(local_settings):
    seed(local_settings)

    item = run(local_settings, pct=20, scope="market")["items"][0]
    row = next(entry for entry in item["why"] if entry["label"] == "行业 PE 百分位")

    assert row["expected"] == "参考"
    assert row["passed"] is None
    assert item["pePercentile"] is not None
