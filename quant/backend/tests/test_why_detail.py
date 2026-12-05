# -*- coding: utf-8 -*-
"""结果行「为什么命中」（06 号票）：条数与标签顺序、passed 与命中一致、两侧同值。

明细是 `{label, actual, expected, passed}` 的结构化摊开，形如契约；`actual` / `expected`
必须是可直接展示的字符串（单位与小数位在服务端定死），这里连格式一起钉住。
"""
from __future__ import annotations

import pytest

from app.services import ma_position, screening
from factories import market_rows, write_market

CODE = "sh.600000"

HARD_LABELS = ("成交额", "换手率", "涨跌停", "除权日")

EXPECTED_LABELS = {
    "trend": ("后复权收盘 vs 前 60 日最高", "突破幅度", "量比"),
    "oversold": ("回撤幅度", "当日涨跌幅", "开 / 收"),
    "volume": ("量比", "当日涨跌幅", "近 20 日价格位置"),
    # 百分位在行业归属未导入时只有一行「无行业归属」，见下方断言
    "value": ("PE(TTM)", "PB(MRQ)", "PCF(TTM)", "E/P", "总市值（估算）", "行业 PE 百分位"),
    "ma_touch": ("MA5 均线值", "当日最高 / 最低", "触及方向", "方向依据"),
}


def labels(item: dict) -> list[str]:
    return [row["label"] for row in item["why"]]


def items_of(settings, preset: str, params: dict | None = None) -> list[dict]:
    return screening.run_preset(settings, preset, params or {})["items"]


def test_trend_detail_matches_evidence_numbers(local_settings):
    screening.clear_cache()
    write_market(
        local_settings,
        market_rows(CODE, [10.0] * 60 + [12.0], volumes=[1000.0] * 60 + [2000.0]),
    )

    item = items_of(local_settings, "trend", {"n": 60})[0]

    assert labels(item) == list(EXPECTED_LABELS["trend"]) + list(HARD_LABELS)
    assert len(item["why"]) == len(EXPECTED_LABELS["trend"]) + len(HARD_LABELS)
    # 判定的四项都为真；本方案不使用的过滤项 `passed` 为 None，不打对勾
    assert [row["passed"] for row in item["why"]] == [True, True, True, True, None, None, None]
    assert item["why"][0] == {
        "label": "后复权收盘 vs 前 60 日最高",
        "actual": "12.00",
        "expected": "> 10.00",
        "passed": True,
        "tone": None,
    }
    assert item["why"][1] == {
        "label": "突破幅度",
        "actual": "+20.0%",
        "expected": "> 0.0%",
        "passed": True,
        "tone": "up",
    }
    assert item["why"][2]["actual"] == "2.00"
    assert item["why"][2]["expected"] == "≥ 1.00"
    # 硬过滤四项照实写：成交额带门槛，其余三项给出实际值
    assert item["why"][3]["label"] == "成交额"
    assert item["why"][3]["expected"] == "≥ 5000 万"
    assert item["why"][3]["actual"] == "1.00 亿"
    assert item["why"][4]["expected"] == "本方案不设门槛"
    assert item["why"][5]["expected"] == "本方案不剔除"
    assert item["why"][6]["actual"] == "否"


def test_oversold_detail_shows_threshold_and_open_close(local_settings):
    screening.clear_cache()
    base = [100.0] * 60
    write_market(
        local_settings,
        market_rows(
            CODE,
            base + [85.0],
            opens=base + [84.0],
            pct_chgs=[0.0] * 60 + [1.0],
        ),
    )

    item = items_of(local_settings, "oversold", {"n": 20, "threshold": 15})[0]

    assert labels(item) == list(EXPECTED_LABELS["oversold"]) + list(HARD_LABELS)
    assert [row["passed"] for row in item["why"]] == [True, True, True, True, None, None, None]
    assert item["why"][0]["actual"] == "15.0%"
    assert item["why"][0]["expected"] == "≥ 15.0%"
    assert item["why"][1]["actual"] == "+1.0%"
    assert item["why"][1]["tone"] == "up"
    assert item["why"][2]["actual"] == "开 84.00 / 收 85.00"
    assert item["why"][2]["expected"] == "收盘 > 开盘"


def test_volume_detail_shows_position_and_turn_gate(local_settings):
    screening.clear_cache()
    base = [20.0] * 60
    write_market(
        local_settings,
        market_rows(
            CODE,
            base + [10.0],
            opens=base + [9.8],
            volumes=[1000.0] * 60 + [3000.0],
            turns=[1.0] * 60 + [3.0],
            pct_chgs=[0.0] * 60 + [2.0],
        ),
    )

    item = items_of(local_settings, "volume", {"k": 2.5})[0]

    assert labels(item) == list(EXPECTED_LABELS["volume"]) + list(HARD_LABELS)
    assert all(row["passed"] for row in item["why"])
    assert item["why"][0]["actual"] == "3.00"
    assert item["why"][0]["expected"] == "≥ 2.50"
    assert item["why"][2]["expected"] == "≤ 30.0%"
    # 换手率在放量方案里是真门槛，不再是「不设门槛」
    turn_row = item["why"][4]
    assert turn_row["label"] == "换手率"
    assert turn_row["expected"] == "≥ 2.0%"
    assert turn_row["actual"] == "3.0%"
    assert item["why"][5]["expected"] == "非涨跌停"
    assert item["why"][6]["expected"] == "非除权日"


def test_value_detail_lists_three_valuations_and_cap(local_settings):
    screening.clear_cache()
    rows = []
    for index, (volume, pe) in enumerate([(10000, 5), (9000, 10), (8000, 20), (7000, 25)]):
        code = f"sh.{600000 + index:06d}"
        rows += market_rows(
            code,
            [10.0] * 60,
            volumes=[volume] * 60,
            turns=[1.0] * 60,
            pe_ttms=[pe] * 60,
            pb_mrqs=[1.0] * 60,
            pcf_ncf_ttms=[1.0] * 60,
        )
    write_market(local_settings, rows)

    item = items_of(local_settings, "value", {"pct": 20})[0]

    assert labels(item) == list(EXPECTED_LABELS["value"]) + list(HARD_LABELS)
    assert [row["passed"] for row in item["why"]] == [True] * 5 + [None] + [True, None, None, None]
    assert item["why"][0]["actual"] == "5.00"
    assert item["why"][0]["expected"] == "> 0 且 ≥ 3"
    assert item["why"][3]["actual"] == "20.0%"
    assert item["why"][3]["expected"] == "降序取前 20%"
    assert "剔除最小 30%" in item["why"][4]["expected"]
    # 没有行业归属时百分位不给数，也不打叉（不是「被拒」，是「无从比较」）
    assert item["why"][5]["actual"] == "无行业归属"
    assert item["pePercentile"] is None and item["industry"] is None


@pytest.mark.parametrize("preset", ["trend", "oversold", "volume", "value"])
def test_every_hit_row_has_a_passed_detail(preset, local_settings):
    """命中行里不应出现 `passed=False` 的项：那说明明细与判定已经分叉。

    均线到线不在此列：跳空穿越时「振幅盖住均线」这一项本来就是否定，但行仍然命中，
    由下一条测试单独钉住那个形状。
    """
    screening.clear_cache()
    write_market(
        local_settings,
        market_rows(
            "sh.600001",
            [10.0] * 60 + [10.5],
            opens=[10.0] * 60 + [9.5],
            lows=[10.0] * 60 + [9.4],
            volumes=[1000.0] * 60 + [3000.0],
            turns=[1.0] * 60 + [3.0],
            pct_chgs=[0.0] * 60 + [2.0],
        ),
    )
    write_market(
        local_settings,
        market_rows(
            "sh.600002",
            [100.0] * 60 + [85.0],
            opens=[100.0] * 60 + [84.0],
            pct_chgs=[0.0] * 60 + [1.0],
        ),
    )

    for item in items_of(local_settings, preset):
        assert item["why"], f"{preset} 的命中行没有明细"
        assert all(row["passed"] is not False for row in item["why"]), f"{preset} 的明细出现未通过项"
        # 参考项（本方案不使用的过滤）不得冒充「满足」
        assert any(row["passed"] is None for row in item["why"][-3:]), preset


def test_ma_touch_gap_row_is_a_hit_even_though_amplitude_misses_the_line(local_settings):
    """跳空穿越：振幅整段在均线一侧（覆盖项为假），方向项为真，行仍然命中。"""
    screening.clear_cache()
    write_market(
        local_settings,
        market_rows(
            CODE,
            [100.0] * 60 + [85.0],
            opens=[100.0] * 60 + [84.0],
            pct_chgs=[0.0] * 60 + [1.0],
        ),
    )

    item = items_of(local_settings, "ma_touch", {"window": 5})[0]

    assert [row["passed"] for row in item["why"][:3]] == [None, False, True]
    assert item["why"][2]["actual"] == "下穿"
    assert item["why"][3]["actual"].startswith("跳空：")


def test_ma_touch_detail_is_identical_to_snapshot(local_settings):
    """同一只票同一天、同一条均线：筛选与均线位置的明细必须逐字相同。"""
    screening.clear_cache()
    ma_position.clear_cache()
    write_market(
        local_settings,
        market_rows(
            CODE,
            [10.0] * 60 + [10.5],
            opens=[10.0] * 60 + [9.5],
            lows=[10.0] * 60 + [9.4],
            volumes=[1000.0] * 60 + [2000.0],
        ),
    )

    screened = items_of(local_settings, "ma_touch", {"window": 5})[0]
    reading = {row["window"]: row for row in ma_position.snapshot(local_settings, code=CODE)["items"][0]["mas"]}[5]

    assert labels(screened) == list(EXPECTED_LABELS["ma_touch"]) + list(HARD_LABELS)
    assert reading["why"] == screened["why"][: len(EXPECTED_LABELS["ma_touch"])]
    assert screened["why"][0]["actual"] == "10.10"
    assert screened["why"][1]["actual"] == "10.50 / 9.40"
    assert screened["why"][2]["actual"] == "上穿"
    assert screened["why"][3]["actual"].startswith("振幅盖住均线：开盘 9.50 ≤ 均线")


def test_snapshot_details_exist_for_every_available_ma(local_settings):
    """数据不足的均线不带明细（空数组），页面据此显示「暂无明细」而不是空白面板。"""
    ma_position.clear_cache()
    write_market(local_settings, market_rows(CODE, [10.0] * 30 + [11.0]))

    item = ma_position.snapshot(local_settings, code=CODE)["items"][0]
    reading = {row["window"]: row for row in item["mas"]}

    assert reading[5]["why"] and reading[5]["why"][2]["label"] == "触及方向"
    assert reading[60]["ma"] is None
    assert reading[60]["why"] == []


def test_snapshot_none_touch_says_no_crossing(local_settings):
    """整段在均线一侧且昨收今收同侧：如实写「未发生穿越」，不硬套跳空句式。"""
    ma_position.clear_cache()
    write_market(local_settings, market_rows(CODE, [10.0] * 60 + [20.0] * 10))

    item = ma_position.snapshot(local_settings, code=CODE)["items"][0]
    reading = {row["window"]: row for row in item["mas"]}[60]

    assert reading["touchType"] == "none"
    assert reading["why"][2] == {
        "label": "触及方向",
        "actual": "未到线",
        "expected": "四态之一",
        "passed": False,
        "tone": None,
    }
    assert reading["why"][3]["actual"] == "振幅整段在均线上方，昨收与今收同侧，未发生穿越"
