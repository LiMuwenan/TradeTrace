# -*- coding: utf-8 -*-
"""均线位置快照（01 票）：指标口径、触及判定、停牌与复权、接口契约。

断言值全部按 spec 的口径手算（「指标口径」「触及判定」两节），不重算被测逻辑。
"""
from __future__ import annotations

from app.services import ma_position
from app.storage.watchlist_store import WatchlistEntry, upsert_entry
from factories import market_rows, write_market

CODE = "sh.600000"


def add_to_watchlist(settings, codes: list[str]) -> None:
    for code in codes:
        upsert_entry(
            settings.meta_dir,
            WatchlistEntry(code=code, name="", added_at="2026-01-01T00:00:00+08:00"),
        )


def last_date(rows: list[dict]) -> str:
    return max(row["date"] for row in rows)


def snapshot(settings, code: str | None = CODE, **kwargs) -> dict:
    return ma_position.snapshot(settings, code=code, names={CODE: "浦发银行"}, **kwargs)


def mas_of(item: dict) -> dict[int, dict]:
    return {row["window"]: row for row in item["mas"]}


def test_snapshot_reports_ma_values_deviation_and_close_side(local_settings):
    ma_position.clear_cache()
    rows = market_rows(CODE, [10.0] * 60 + [12.0])
    write_market(local_settings, rows)

    data = snapshot(local_settings)

    assert data["tradeDate"] == last_date(rows)
    assert len(data["items"]) == 1
    item = data["items"][0]
    assert item["code"] == CODE
    assert item["name"] == "浦发银行"
    assert item["close"] == 12.0
    mas = mas_of(item)
    assert sorted(mas) == [5, 20, 60]
    # MA5 = (10*4 + 12)/5 = 10.4；(12 - 10.4)/10.4 = +15.38%
    assert mas[5]["ma"] == 10.4
    assert mas[5]["deviationPct"] == 15.38
    assert mas[5]["closeSide"] == "above"
    # MA20 = (10*19 + 12)/20 = 10.1；(12 - 10.1)/10.1 = +18.81%
    assert mas[20]["ma"] == 10.1
    assert mas[20]["deviationPct"] == 18.81
    # MA60 = (10*59 + 12)/60 = 10.0333；(12 - 10.0333)/10.0333 = +19.60%
    assert mas[60]["ma"] == 10.0333
    assert mas[60]["deviationPct"] == 19.6
    assert item["alignment"] == "bull"


def test_new_listing_returns_null_instead_of_partial_window(local_settings):
    ma_position.clear_cache()
    write_market(local_settings, market_rows(CODE, [10.0] * 30))

    mas = mas_of(snapshot(local_settings)["items"][0])

    assert mas[5]["ma"] == 10.0
    assert mas[20]["deviationPct"] == 0.0
    # 不到 60 根：均线与偏离必须为 null，不能拿部分窗口凑一个「贴线」的 0%
    assert mas[60]["ma"] is None
    assert mas[60]["deviationPct"] is None
    assert mas[60]["closeSide"] is None
    assert mas[60]["touchType"] is None
    assert mas[60]["deltaPp"] is None
    assert mas[60]["streakDays"] is None
    # 三条线缺一条，整体排列状态就不成立
    assert snapshot(local_settings)["items"][0]["alignment"] is None


def test_close_equal_to_ma_counts_as_above(local_settings):
    ma_position.clear_cache()
    write_market(local_settings, market_rows(CODE, [10.0] * 5))

    mas = mas_of(snapshot(local_settings)["items"][0])

    assert mas[5]["ma"] == 10.0
    assert mas[5]["deviationPct"] == 0.0
    assert mas[5]["closeSide"] == "above"


def ohlc_rows(code: str, bars: list[tuple[float, float, float, float]]) -> list[dict]:
    """按 (开, 高, 低, 收) 序列造行；用来摆出「振幅盖住均线」与「跳空」两种情形。"""
    return market_rows(
        code,
        [bar[3] for bar in bars],
        opens=[bar[0] for bar in bars],
        highs=[bar[1] for bar in bars],
        lows=[bar[2] for bar in bars],
    )


FLAT = [(10.0, 10.0, 10.0, 10.0)] * 60


def test_four_touch_states_come_from_the_open_side(local_settings):
    ma_position.clear_cache()
    rows = ohlc_rows("sh.600001", FLAT + [(9.5, 10.5, 9.4, 10.5)])
    rows += ohlc_rows("sh.600002", FLAT + [(10.5, 10.6, 9.5, 9.6)])
    rows += ohlc_rows("sh.600003", FLAT + [(9.6, 10.2, 9.5, 9.9)])
    rows += ohlc_rows("sh.600004", FLAT + [(10.4, 10.5, 9.9, 10.2)])
    write_market(local_settings, rows)
    add_to_watchlist(
        local_settings, ["sh.600001", "sh.600002", "sh.600003", "sh.600004"]
    )

    data = ma_position.snapshot(local_settings, names={})
    touched = {item["code"]: mas_of(item)[5]["touchType"] for item in data["items"]}

    assert touched == {
        "sh.600001": "cross_up",
        "sh.600002": "cross_down",
        "sh.600003": "touch_up",
        "sh.600004": "touch_down",
    }
    assert data["touched"] == ["sh.600001", "sh.600002", "sh.600003", "sh.600004"]


def test_gap_through_the_line_is_not_missed(local_settings):
    ma_position.clear_cache()
    # 跳空高开：高低价都在均线上方，振幅没盖住均线，只能靠「昨收 vs 昨日均线」认出来
    rows = ohlc_rows("sh.600001", FLAT + [(10.8, 11.0, 10.6, 11.0)])
    # 跳空低开下穿
    rows += ohlc_rows("sh.600002", FLAT + [(9.2, 9.4, 9.0, 9.0)])
    write_market(local_settings, rows)
    add_to_watchlist(local_settings, ["sh.600001", "sh.600002"])

    data = ma_position.snapshot(local_settings, names={})
    types = {item["code"]: mas_of(item)[5]["touchType"] for item in data["items"]}

    assert types == {"sh.600001": "cross_up", "sh.600002": "cross_down"}


def test_gap_up_then_dip_is_not_judged_from_previous_close(local_settings):
    ma_position.clear_cache()
    # 跳空高开后当日下探均线（低点在均线上）又收回：开盘在上方 → 下探回升，
    # 若拿昨收（在下方）判方向会错记成「上探未过」
    write_market(local_settings, ohlc_rows(CODE, FLAT + [(10.9, 11.0, 10.05, 10.5)]))

    mas = mas_of(snapshot(local_settings)["items"][0])

    assert mas[5]["ma"] == 10.1
    assert mas[5]["touchType"] == "touch_down"


def test_day_that_never_reaches_the_line_is_none(local_settings):
    ma_position.clear_cache()
    below = [(9.0, 9.0, 9.0, 9.0)] * 59
    write_market(local_settings, ohlc_rows(CODE, below + [(9.4, 9.5, 9.4, 9.5), (9.6, 9.6, 9.6, 9.6)]))

    data = snapshot(local_settings)

    # MA5 = (9*3 + 9.5 + 9.6)/5 = 9.22，今日振幅 9.6 整段在均线上方，且昨收 9.5 已在昨线 9.1 上方
    assert mas_of(data["items"][0])[5]["touchType"] == "none"
    assert data["touched"] == []


def test_delta_pp_and_streak_days_are_counted_backwards(local_settings):
    ma_position.clear_cache()
    write_market(local_settings, market_rows(CODE, [10.0] * 5 + [5.0, 6.0, 7.0, 8.0, 9.0, 10.0]))

    mas = mas_of(snapshot(local_settings)["items"][0])

    # MA5 = (6+7+8+9+10)/5 = 8 → 今日偏离 +25.00%；昨日 MA5 = (5+6+7+8+9)/5 = 7 → +28.57%
    assert mas[5]["deviationPct"] == 25.0
    assert mas[5]["deltaPp"] == -3.57
    # 连续同侧：回到第 8 天（7 < 7.6）就翻侧，停在 3 天
    assert mas[5]["streakDays"] == 3
    # 昨日窗口不足 → 变化与连续天数都不给数
    assert mas[20]["ma"] is None
    assert mas[20]["deltaPp"] is None
    assert mas[20]["streakDays"] is None


def test_streak_days_skip_suspended_rows(local_settings):
    ma_position.clear_cache()
    prices = [10.0] * 5 + [5.0, 6.0, 7.0, 8.0, 1.0, 10.0]
    # 倒数第二天停牌：价格字段仍然在（真实数据就是这样），它既不能进窗口，也不能打断计数
    write_market(
        local_settings,
        market_rows(CODE, prices, tradestatus=[1] * 9 + [0, 1]),
    )

    mas = mas_of(snapshot(local_settings)["items"][0])

    assert mas[5]["ma"] == 7.2
    assert mas[5]["streakDays"] == 2


def test_suspended_today_is_not_in_the_result(local_settings):
    ma_position.clear_cache()
    rows = market_rows("sh.600001", [10.0] * 61)
    rows += market_rows("sh.600002", [10.0] * 61, tradestatus=[1] * 60 + [0])
    write_market(local_settings, rows)
    add_to_watchlist(local_settings, ["sh.600001", "sh.600002"])

    data = ma_position.snapshot(local_settings, names={})

    assert [item["code"] for item in data["items"]] == ["sh.600001"]


def test_ex_dividend_day_does_not_fake_a_breakdown(local_settings):
    ma_position.clear_cache()
    # 除权日：原始价从 12.0 掉到 11.0，同时后复权因子从 1.0 调到 1.1 → 后复权价 12.1，仍是站上
    rows = market_rows(
        CODE,
        [12.0] * 60 + [11.0],
        back_factors=[1.0] * 60 + [1.1],
    )
    write_market(local_settings, rows)

    item = snapshot(local_settings)["items"][0]
    mas = mas_of(item)

    assert item["close"] == 11.0
    # MA5 = (12*4 + 12.1)/5 = 12.02 → +0.67%（不复权口径会算成 -6.8% 的假跌破）
    assert mas[5]["ma"] == 12.02
    assert mas[5]["deviationPct"] == 0.67
    assert mas[5]["closeSide"] == "above"


def test_one_day_can_touch_two_moving_averages(local_settings):
    ma_position.clear_cache()
    write_market(local_settings, ohlc_rows(CODE, FLAT + [(9.95, 10.1, 9.9, 10.05)]))

    data = snapshot(local_settings)
    mas = mas_of(data["items"][0])

    # MA5 = 10.01、MA20 = 10.0025，振幅 9.9–10.1 同时盖住两条线
    assert mas[5]["ma"] == 10.01
    assert mas[20]["ma"] == 10.0025
    assert mas[5]["touchType"] == "cross_up"
    assert mas[20]["touchType"] == "cross_up"
    assert data["touched"] == [CODE]


def test_alignment_covers_bull_bear_and_mixed(local_settings):
    ma_position.clear_cache()
    rows = market_rows("sh.600001", [float(value) for value in range(65, 0, -1)])
    rows += market_rows("sh.600002", [10.0] * 30 + [20.0] * 30 + [5.0] * 5)
    write_market(local_settings, rows)
    add_to_watchlist(local_settings, ["sh.600001", "sh.600002"])

    data = ma_position.snapshot(local_settings, names={})
    alignment = {item["code"]: item["alignment"] for item in data["items"]}

    # 递减：MA5 3 < MA20 10.5 < MA60 30.5；先平后涨再跳水：MA5 5 < MA20 16.25，但 MA20 > MA60 13.75
    assert alignment == {"sh.600001": "bear", "sh.600002": "mixed"}


def test_streak_days_reaches_thirty_days_on_ma60(local_settings):
    """连续同侧天数要能数到「站上第三十天」，不能因窗口只够两天近似停在一两天。

    一段阴跌（每日收盘都在均线下方）之后转成每天涨 5 分的上行、走了 60 个交易日：
    MA5 / MA20 能一路数到 60 天，MA60 数到回看窗口允许的 31 天（见 `STREAK_DAYS_CAP`）。
    只取 61 根时 MA60 只有最后两天能算出均线，同样的行情会被显示成「连续 1 天」。
    """
    ma_position.clear_cache()
    decline = [round(10.0 - 0.01 * index, 2) for index in range(60)]
    rally = [round(10.0 + 0.05 * index, 2) for index in range(60)]
    write_market(local_settings, market_rows(CODE, decline + rally))

    mas = mas_of(snapshot(local_settings)["items"][0])

    assert mas[5]["streakDays"] == 60
    assert mas[20]["streakDays"] == 60
    # MA60 的每一天都要凑满 60 个样本，所以 90 根窗口最多数到 31 天
    assert mas[60]["streakDays"] == 31
    assert mas[60]["closeSide"] == "above"


def test_ma60_at_exactly_sixty_bars_is_a_boundary_case(local_settings):
    """60 根恰好够算当日 MA60，但不够算昨日 MA60。

    均线本身有值（不是数据不足），只是「较昨日变化」与跳空判定用不上；这与筛选侧
    「只有 60 根查 MA60 直接跳过」的差别由 spec 的 MIN_BARS 说明，不是两套口径。
    """
    ma_position.clear_cache()
    write_market(local_settings, market_rows(CODE, [10.0] * 60))

    mas = mas_of(snapshot(local_settings)["items"][0])

    assert mas[60]["ma"] == 10.0
    assert mas[60]["deviationPct"] == 0.0
    assert mas[60]["deltaPp"] is None
    assert mas[60]["streakDays"] == 1
