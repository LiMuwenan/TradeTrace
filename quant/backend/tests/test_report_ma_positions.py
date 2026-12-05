# -*- coding: utf-8 -*-
"""日报「均线到线」区块（03 号票）：产物只收当日到线的自选股票，随现有日报投递一次。

两件事一起验：

1. 产物 `maPositions` 只列 `touchType != none` 的自选股票，同一只票的多条均线收在同一条目里；
2. 推送不新增路径——真实 `AlertNotifier` 上只发生一次投递、`event_id` 为空（不占每日 50 条额度）。
"""
from __future__ import annotations

from app.services import ma_position, notify, report
from app.services.notify import AlertNotifier
from app.storage import meta_db, notify_store
from app.storage.watchlist_store import WatchlistEntry, save_watchlist
from factories import market_rows, write_market

TOUCHED = "sh.600001"
QUIET = "sh.600002"

# 两只票必须覆盖同一批交易日：日报当天没行情会被当成停牌，直接不出现在结果里
FLAT = [10.0] * 64


def touched_rows(code: str) -> list[dict]:
    """开在上方、收盘跌破、振幅盖住 MA5/MA20/MA60：三条线都记 `cross_down`。"""
    return market_rows(
        code,
        FLAT + [9.6],
        opens=FLAT + [10.5],
        highs=FLAT + [10.6],
        lows=FLAT + [9.5],
    )


def quiet_rows(code: str) -> list[dict]:
    """一路在均线上方，当日振幅也没碰到均线：三条线都是 `none`。"""
    return market_rows(code, [10.0] * 60 + [11.0, 11.5, 12.0, 12.5, 13.0])


def last_date(rows: list[dict]) -> str:
    return max(row["date"] for row in rows)


def watch_text(report: dict) -> str:
    """观察条正文（均线到线 + 自选涨跌）。推送成品只有 `report_messages` 一个出口。"""
    return next(
        message["text"]
        for message in notify.report_messages(report)
        if message["name"] == "观察条"
    )


def add_watchlist(settings, codes: list[str]) -> None:
    save_watchlist(
        settings.meta_dir,
        [
            WatchlistEntry(code=code, name="", added_at="2026-01-01T00:00:00+08:00")
            for code in codes
        ],
    )


def enable_ntfy(settings) -> None:
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        notify_store.save_config(
            conn, {"ntfy_topic": "long-random-topic"}, timezone=settings.timezone
        )
    finally:
        conn.close()


def log_event_ids(settings) -> list:
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        return [
            row["event_id"]
            for row in conn.execute("SELECT event_id FROM notification_log ORDER BY id").fetchall()
        ]
    finally:
        conn.close()


def test_report_lists_only_stocks_that_touched_a_moving_average(local_settings):
    ma_position.clear_cache()
    rows = touched_rows(TOUCHED) + quiet_rows(QUIET)
    write_market(local_settings, rows)
    add_watchlist(local_settings, [QUIET, TOUCHED])

    content = report.build_content(local_settings, last_date(rows))

    items = content["maPositions"]["items"]
    assert [item["code"] for item in items] == [TOUCHED]
    assert [touch["touchType"] for touch in items[0]["touches"]] == ["cross_down"] * 3


def test_report_keeps_one_line_per_stock_across_moving_averages(local_settings):
    ma_position.clear_cache()
    rows = touched_rows(TOUCHED)
    write_market(local_settings, rows)
    add_watchlist(local_settings, [TOUCHED])

    content = report.build_content(local_settings, last_date(rows))

    item = content["maPositions"]["items"][0]
    assert [touch["window"] for touch in item["touches"]] == [5, 20, 60]
    text = watch_text(content)
    line = next(line for line in text.splitlines() if TOUCHED in line)
    assert "MA5、MA20、MA60 下穿" in line
    assert text.count(TOUCHED) == 1


def test_report_ma_line_carries_the_stock_name(local_settings):
    """名称缺失时退回自选里用户看到的名字，行首与「触发」两段同形。"""
    ma_position.clear_cache()
    rows = touched_rows(TOUCHED)
    write_market(local_settings, rows)
    save_watchlist(
        local_settings.meta_dir,
        [WatchlistEntry(code=TOUCHED, name="浦发银行", added_at="2026-01-01T00:00:00+08:00")],
    )

    text = watch_text(report.build_content(local_settings, last_date(rows)))

    assert any(line.startswith(f"- {TOUCHED} 浦发银行 · ") for line in text.splitlines())


def test_report_says_no_touch_when_nothing_reaches_a_line(local_settings):
    ma_position.clear_cache()
    rows = quiet_rows(QUIET)
    write_market(local_settings, rows)
    add_watchlist(local_settings, [QUIET])

    content = report.build_content(local_settings, last_date(rows))

    assert content["maPositions"]["items"] == []
    assert "今日无到线" in watch_text(content)


def test_touches_ride_the_existing_report_push_once(local_settings):
    """不新增推送路径：日报那一条里带上到线，且不占预警额度。"""
    ma_position.clear_cache()
    rows = touched_rows(TOUCHED)
    write_market(local_settings, rows)
    add_watchlist(local_settings, [TOUCHED])
    enable_ntfy(local_settings)
    trade_date = last_date(rows)
    pushes: list[dict] = []
    mails: list[dict] = []
    notifier = AlertNotifier(
        local_settings,
        ntfy_sender=lambda config, payload: pushes.append(payload),
        email_sender=lambda config, payload: mails.append(payload),
    )

    result = report.generate(local_settings, trade_date, notifier=notifier)

    assert result["delivered"] is True
    # 只有日报那一条，没有为均线快照另发第二条
    assert len(pushes) == 1 and mails == []
    assert "MA5、MA20、MA60 下穿" in pushes[0]["text"]
    # event_id 为空：按 ADR 0009 不计入每日 50 条预警额度
    assert log_event_ids(local_settings) == [None]
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        assert notify_store.attempted_ids(conn, trade_date) == set()
    finally:
        conn.close()


def test_detail_page_reads_the_same_ma_positions_as_the_push(local_settings):
    """Web 详情页与推送正文同源：都取自这一份 `maPositions`。"""
    ma_position.clear_cache()
    rows = touched_rows(TOUCHED)
    write_market(local_settings, rows)
    add_watchlist(local_settings, [TOUCHED])
    trade_date = last_date(rows)

    content = report.generate(local_settings, trade_date, deliver=False)["report"]
    detail = report.report_detail(local_settings, trade_date)

    assert detail["report"]["maPositions"] == content["maPositions"]
    assert "MA5、MA20、MA60 下穿" in watch_text(detail["report"])


def test_report_marks_ma_block_unavailable_when_snapshot_fails(local_settings):
    """快照不可用 ≠ 今日无到线。

    两者都必须让日报照常生成与投递（不能因为这一段让整份日报失败），但正文必须能区分：
    「今日无到线」是陈述事实，「数据不可用」是承认算不出来；把后者写成前者等于对用户撒谎。
    """
    ma_position.clear_cache()

    content = report.build_content(local_settings, "2026-06-15")

    block = content["maPositions"]
    assert block["items"] == []
    assert block.get("unavailable") is True
    text = watch_text(content)
    assert "均线数据不可用" in text
    assert "今日无到线" not in text


def test_report_does_not_mark_block_unavailable_on_a_normal_day(local_settings):
    """正常有一份快照（哪怕一条都没到线）时不能打上 unavailable，否则「无到线」永远不可达。"""
    ma_position.clear_cache()
    rows = quiet_rows(QUIET)
    write_market(local_settings, rows)
    add_watchlist(local_settings, [QUIET])

    content = report.build_content(local_settings, last_date(rows))

    assert content["maPositions"]["items"] == []
    assert not content["maPositions"].get("unavailable")
    assert "今日无到线" in watch_text(content)
