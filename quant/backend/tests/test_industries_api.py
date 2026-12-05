# -*- coding: utf-8 -*-
"""行业温度接口（02 号票）：等权口径、有效样本过滤、样本不足、两种空态。"""
from __future__ import annotations

from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import factory
from app.services import industry_import
from app.services.industry_import import import_industry
from tests.factories import market_rows, write_market

START = "2026-01-05"
BARS = 65
AMOUNT = 100_000_000.0

# 65 根 K 线里只改四个位置：t−20 / t−5 / t−1 / t（其余全是 100，收益好手算）
IDX_T20, IDX_T5, IDX_T1, IDX_T = 44, 59, 63, 64

BANK = ("银行", "股份制银行Ⅱ", "股份制银行Ⅲ", "480301")
SEED = ("农林牧渔", "种植业", "种子", "110101")


def prices(close_t: float, *, close_t20: float = 100.0) -> list[float]:
    values = [100.0] * BARS
    values[IDX_T20] = close_t20
    values[IDX_T] = close_t
    return values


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
        [
            ("农林牧渔", "种植业", "110100"),
            ("银行", "股份制银行Ⅱ", "480100"),
            # 第二个二级一行股票都没有：二级清单要照常列出并标样本不足
            ("银行", "国有大型银行Ⅱ", "480200"),
        ],
    )
    _sheet(
        book,
        "三级行业",
        ["sw1", "sw2", "sw3", "sw3_code"],
        [
            ("农林牧渔", "种植业", "种子", "110101"),
            ("银行", "股份制银行Ⅱ", "股份制银行Ⅲ", "480301"),
            ("银行", "国有大型银行Ⅱ", "国有大型银行Ⅲ", "480201"),
        ],
    )
    _sheet(
        book,
        "个股归属",
        ["code", "sw1", "sw2", "sw3", "sw3_code"],
        stocks,
    )
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def bank_stocks() -> list[tuple]:
    """6 只有效 + 4 只必须被过滤掉的（ST / 停牌 / 成交额 0 / K 线不足 60）。"""
    rows = [(f"sh.60000{index}", *BANK) for index in range(6)]
    rows += [(f"sh.60000{index}", *BANK) for index in range(6, 10)]
    return rows + [(f"sh.60001{index}", *SEED) for index in range(4)]


def seed(settings, *, missing_industry: bool = False) -> str:
    rows: list[dict] = []
    for index in range(5):
        rows += market_rows(f"sh.60000{index}", prices(110.0, close_t20=90.0))
    # 第 6 只：当日 −10%、20 日也是 −10%，用来验证等权平均
    rows += market_rows("sh.600005", prices(90.0))
    # 必须被剔除的四只：ST / 当日停牌 / 成交额 0 / 库内只有 30 根 K 线
    rows += market_rows("sh.600006", prices(150.0), is_st=1)
    rows += market_rows("sh.600007", prices(150.0), tradestatus=[1] * (BARS - 1) + [0])
    rows += market_rows("sh.600008", prices(150.0), amounts=[AMOUNT] * (BARS - 1) + [0.0])
    rows += market_rows("sh.600009", prices(150.0), tradestatus=[0] * 35 + [1] * 30)
    # 二级：样本只有 4 只 → 样本不足
    for index in range(4):
        rows += market_rows(f"sh.60001{index}", prices(110.0))
    write_market(settings, rows)

    if not missing_industry:
        import_industry(
            settings, "cli", file_bytes=book_bytes(bank_stocks()), file_name="industry.xlsx"
        )
    return rows[-1]["date"]


@pytest.fixture(autouse=True)
def _small_threshold(monkeypatch):
    monkeypatch.setattr(industry_import, "MIN_STOCK_ROWS", 1)


def _client(settings) -> TestClient:
    return TestClient(factory.create_app(settings))


def _items(settings) -> dict[str, dict]:
    response = _client(settings).get("/api/v1/industries")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0
    return {item["code"]: item for item in body["data"]["items"]}


def test_returns_equal_weight_average_for_three_windows(local_settings):
    trade_date = seed(local_settings)

    response = _client(local_settings).get("/api/v1/industries")

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["tradeDate"] == trade_date
    assert data["classification"]["coverage"] == 14
    bank = {item["code"]: item for item in data["items"]}["480000"]
    # 5 只 +10%、1 只 −10% → 等权 6.67%；20 日：+10% 的五只用 90 作基准（+22.22%），−10% 那只基准 100
    assert bank["pct"]["d1"] == pytest.approx(6.6667, abs=1e-3)
    assert bank["pct"]["d5"] == pytest.approx(6.6667, abs=1e-3)
    assert bank["pct"]["d20"] == pytest.approx((5 * (110 / 90 - 1) * 100 + (-10)) / 6, abs=1e-3)
    assert bank["sampleCount"] == 6
    assert bank["upCount"] == 5
    assert bank["upRatio"] == pytest.approx(5 / 6)
    assert bank["insufficient"] is False


def test_filters_st_suspended_zero_amount_and_short_history(local_settings):
    trade_date = seed(local_settings)
    response = _client(local_settings).get("/api/v1/industries")

    assert response.status_code == 200
    bank = {item["code"]: item for item in response.json()["data"]["items"]}["480000"]
    # 四只异常股都带 +50%，只要有一只漏进样本，均值就会明显偏离 6.67
    assert bank["sampleCount"] == 6
    assert bank["pct"]["d1"] == pytest.approx(6.6667, abs=1e-3)
    assert trade_date  # 数据日期由行情决定，接口回显同一个


def test_amount_share_uses_market_wide_denominator(local_settings):
    seed(local_settings)
    items = _items(local_settings)

    assert items["480000"]["amountShare"] == pytest.approx(6 / 10 * 100, abs=1e-6)
    assert items["110000"]["amountShare"] == pytest.approx(4 / 10 * 100, abs=1e-6)
    assert items["480000"]["amountShare"] + items["110000"]["amountShare"] == pytest.approx(100)


def test_industry_with_fewer_than_five_samples_is_insufficient(local_settings):
    seed(local_settings)
    items = _items(local_settings)

    seed_industry = items["110000"]
    assert seed_industry["insufficient"] is True
    assert seed_industry["sampleCount"] == 4
    assert seed_industry["pct"] == {"d1": None, "d5": None, "d20": None}


def test_window_with_too_few_endpoints_returns_null_only_for_that_window(local_settings):
    # 6 只里让 2 只在 t−5 停牌：当日仍有 6 只样本，5 日只剩 4 只 → 只有 d5 为 null
    rows: list[dict] = []
    for index in range(6):
        status = [1] * BARS
        if index < 2:
            status[IDX_T5] = 0
        rows += market_rows(f"sh.60000{index}", prices(110.0), tradestatus=status)
    write_market(local_settings, rows)
    import_industry(
        local_settings,
        "cli",
        file_bytes=book_bytes([(f"sh.60000{index}", *BANK) for index in range(6)]),
        file_name="industry.xlsx",
    )

    bank = _items(local_settings)["480000"]

    assert bank["sampleCount"] == 6
    assert bank["pct"]["d1"] == pytest.approx(10.0, abs=1e-6)
    assert bank["pct"]["d5"] is None
    assert bank["insufficient"] is False


def test_returns_are_computed_on_back_adjusted_prices(local_settings):
    """除权日：原始价腰斩、后复权因子 ×2，收益必须为 0（用原始价会算出假跌 50%）。"""
    rows: list[dict] = []
    for index in range(6):
        rows += market_rows(
            f"sh.60000{index}",
            [100.0] * (BARS - 1) + [50.0],
            back_factors=[1.0] * (BARS - 1) + [2.0],
        )
    write_market(local_settings, rows)
    import_industry(
        local_settings,
        "cli",
        file_bytes=book_bytes([(f"sh.60000{index}", *BANK) for index in range(6)]),
        file_name="industry.xlsx",
    )

    bank = _items(local_settings)["480000"]

    assert bank["pct"]["d1"] == pytest.approx(0.0, abs=1e-9)
    assert bank["pct"]["d5"] == pytest.approx(0.0, abs=1e-9)


def test_without_market_data_returns_404(local_settings):
    import_industry(
        local_settings,
        "cli",
        file_bytes=book_bytes(bank_stocks()),
        file_name="industry.xlsx",
    )

    response = _client(local_settings).get("/api/v1/industries")

    assert response.status_code == 404
    assert response.json()["message"] == "当日行情尚未入库"


def test_without_classification_returns_empty_items_not_404(local_settings):
    seed(local_settings, missing_industry=True)

    response = _client(local_settings).get("/api/v1/industries")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["items"] == []
    assert data["classification"] is None
    assert data["tradeDate"]


def test_only_level_one_industries_are_returned(local_settings):
    seed(local_settings)
    items = _items(local_settings)

    assert set(items) == {"110000", "480000"}
    assert items["480000"]["name"] == "银行"


# ------------------------------------------------------------ 二级下钻（03 号票）


def _detail(settings, code: str) -> dict:
    response = _client(settings).get(f"/api/v1/industries/{code}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0
    return body["data"]


def test_detail_lists_every_child_of_the_industry(local_settings):
    seed(local_settings)

    data = _detail(local_settings, "480000")

    assert [item["code"] for item in data["items"]] == ["480100", "480200"]
    assert data["items"][0]["name"] == "股份制银行Ⅱ"
    assert data["tradeDate"] == _detail(local_settings, "480000")["tradeDate"]


def test_detail_parent_row_equals_panorama_row(local_settings):
    """点进去看到的「银行」必须与全景里那一行逐字相等——同一份聚合，不另算一次。"""
    seed(local_settings)
    panorama = _items(local_settings)["480000"]

    data = _detail(local_settings, "480000")

    assert data["industry"] == panorama
    # 二级样本加总等于一级样本：同一批股票只是换了分组键
    assert sum(item["sampleCount"] for item in data["items"]) == panorama["sampleCount"]


def test_detail_keeps_child_without_samples_and_marks_it_insufficient(local_settings):
    seed(local_settings)

    children = {item["code"]: item for item in _detail(local_settings, "480000")["items"]}

    empty = children["480200"]
    assert empty["sampleCount"] == 0
    assert empty["insufficient"] is True
    assert empty["pct"] == {"d1": None, "d5": None, "d20": None}
    # 没有样本就没有成交额，占比是 0 而不是 null（null 表示「算不出来」）
    assert empty["amountShare"] == 0
    assert empty["upRatio"] is None
    assert children["480100"]["insufficient"] is False


def test_detail_second_level_uses_the_same_sample_rules(local_settings):
    """二级也走有效样本口径：4 只的行业不出数字，与一级页同一套判定。"""
    seed(local_settings)

    data = _detail(local_settings, "110000")

    assert [item["code"] for item in data["items"]] == ["110100"]
    child = data["items"][0]
    assert child["sampleCount"] == 4
    assert child["insufficient"] is True
    assert data["industry"]["insufficient"] is True


def test_detail_rejects_level_two_and_unknown_codes(local_settings):
    seed(local_settings)
    client = _client(local_settings)

    for code in ("480100", "480301", "999999", "bank"):
        response = client.get(f"/api/v1/industries/{code}")
        assert response.status_code == 404, f"{code} 应为 404：{response.text}"
        assert response.json()["code"] == 404


def test_detail_without_classification_returns_empty_not_404(local_settings):
    seed(local_settings, missing_industry=True)

    response = _client(local_settings).get("/api/v1/industries/480000")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["items"] == []
    assert data["industry"] is None
    assert data["classification"] is None


def test_detail_without_market_data_returns_404(local_settings):
    import_industry(
        local_settings, "cli", file_bytes=book_bytes(bank_stocks()), file_name="industry.xlsx"
    )

    response = _client(local_settings).get("/api/v1/industries/480000")

    assert response.status_code == 404
    assert response.json()["message"] == "当日行情尚未入库"
