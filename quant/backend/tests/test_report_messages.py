# -*- coding: utf-8 -*-
"""日报推送按动作拆三条（08 号实现票）。

成品是几段可逐行断言的纯文本，所以观测点有两个：

1. `notify.report_messages` 的分组、段标题、字节边界与兜底续发；
2. `AlertNotifier.send_report` 的逐条投递与逐条记录——某一条失败不影响其余。

票面「零丢失、零重复」逐条守住：三条正文的段标题并集必须等于日报原段落集合，
换行拼回去不能多出也不能少掉任何一行。
"""
from __future__ import annotations

import pytest

from app.services import notify
from app.services.notify import AlertNotifier
from app.storage import meta_db, notify_store

DATE = "2026-06-11"
TITLES = ("触发", "接近阈值", "均线到线", "自选涨跌", "行业异动")


# --- 构造产物 -------------------------------------------------------------


def trigger(index: int, *, name: str | None = None) -> dict:
    return {
        "code": f"sh.60{index:04d}",
        "name": name or f"股票{index:02d}",
        "ruleId": index,
        "ruleType": "ma_cross",
        "ruleName": f"均线 {index} 日",
        "value": 9.9,
        "threshold": None,
        "price": 10.0,
        "window": 20,
    }


def ma_item(index: int) -> dict:
    return {
        "code": f"sh.60{index:04d}",
        "name": f"股票{index:02d}",
        "close": 10.0,
        "touches": [
            {
                "window": 20,
                "touchType": "cross_up",
                "deviationPct": 0.8,
                "closeSide": "above",
                "streakDays": 3,
            }
        ],
    }


def industry(index: int) -> dict:
    return {
        "code": f"{110000 + index * 10:06d}",
        "name": f"行业{index:02d}",
        "pct": round(6.0 - index * 0.4, 2),
        "upCount": 21,
        "sampleCount": 96,
        "amountShare": 2.31,
    }


def empty_moves(reason: str | None = None) -> dict:
    return {"unavailable": True, "reason": reason, "tradeDate": DATE, "items": []}


def full_report(*, triggers: int = 20, near: int = 20, ma: int = 20, industries: int = 10,
                trigger_name: str | None = None) -> dict:
    """满量日：三段各 20 行 + 十个行业，正好压到票面说的「满量」。"""
    return {
        "tradeDate": DATE,
        "dataDate": DATE,
        "triggers": [trigger(index, name=trigger_name) for index in range(triggers)],
        "nearMisses": [trigger(index, name=trigger_name) for index in range(near)],
        "watchlistSummary": {"total": 3, "up": 1, "down": 1, "flat": 1, "suspended": 0},
        "maPositions": {"tradeDate": DATE, "items": [ma_item(index) for index in range(ma)]},
        "industryMoves": {
            "unavailable": False,
            "reason": None,
            "tradeDate": DATE,
            "items": [industry(index) for index in range(industries)],
        },
        "disclaimer": notify.DISCLAIMER,
    }


def titles_in(text: str) -> list[str]:
    """按段标题出现顺序取出，`（N 条）` 这类计数不参与比较。"""
    found = []
    for line in text.splitlines():
        for title in TITLES:
            if line.startswith(title):
                found.append(title)
                break
    return found


def lines_of(text: str, marker: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith(f"- {marker}")]


# --- 分组：满量日三条、静默日一条 -----------------------------------------


def test_full_day_sends_three_messages_in_action_order():
    messages = notify.report_messages(full_report())

    assert [message["label"] for message in messages] == ["行动条", "观察条", "市场条"]
    assert messages[0]["subject"] == f"{DATE} 收盘日报"
    assert messages[1]["subject"] == f"{DATE} 收盘日报 · 均线与自选"
    assert messages[2]["subject"] == f"{DATE} 收盘日报 · 行业异动（10 个）"


def test_every_message_starts_its_body_with_the_data_date():
    for message in notify.report_messages(full_report()):
        assert message["text"].splitlines()[0].startswith("数据日期：")
        assert DATE in message["text"].splitlines()[0]


def test_action_message_carries_triggers_and_near_misses_only():
    messages = notify.report_messages(full_report())

    text = messages[0]["text"]
    assert "触发（20 条）" in text
    assert "接近阈值（20 条）" in text
    assert "均线到线" not in text
    assert "自选涨跌" not in text
    assert "行业异动" not in text


def test_watch_message_carries_moving_averages_and_watchlist_only():
    messages = notify.report_messages(full_report())

    text = messages[1]["text"]
    assert "均线到线（20 条）" in text
    assert "自选涨跌（3 只）" in text
    assert "触发（" not in text
    assert "接近阈值" not in text
    assert "行业异动" not in text


def test_market_message_carries_the_ten_industries_only():
    messages = notify.report_messages(full_report())

    text = messages[2]["text"]
    assert "行业异动（10 个）" in text
    assert "- 行业00 +6.00%，上涨 21/96" in text
    assert "触发（" not in text and "均线到线" not in text


def test_silent_day_sends_only_the_watch_message_and_states_zero_counts():
    report = full_report(triggers=0, near=0, ma=0)
    report["industryMoves"] = empty_moves("no-classification")

    messages = notify.report_messages(report)

    assert [message["label"] for message in messages] == ["观察条"]
    assert messages[0]["text"].splitlines()[0] == f"数据日期：{DATE} · 触发 0 / 接近 0"
    assert "今日无到线" in messages[0]["text"]


def test_near_misses_alone_still_warrant_an_action_message():
    messages = notify.report_messages(full_report(triggers=0, near=4, industries=0))

    assert [message["label"] for message in messages] == ["行动条", "观察条"]
    assert "接近阈值（4 条）" in messages[0]["text"]
    assert "触发（0 条）" in messages[0]["text"]


def test_industry_never_gets_a_market_message_without_items():
    """三种「没有行业信息」与正常但零条，都只留在页面，不发市场条。"""
    for reason in ("no-classification", "no-quotes", "no-sample", "error", None):
        report = full_report()
        report["industryMoves"] = empty_moves(reason)

        labels = [message["label"] for message in notify.report_messages(report)]

        assert "市场条" not in labels
        assert "行业异动" not in "".join(
            message["text"] for message in notify.report_messages(report)
        )


def test_sections_are_partitioned_across_messages_without_loss_or_repetition():
    """零丢失、零重复：段标题并集等于日报原段落集合。"""
    messages = notify.report_messages(full_report())

    titles = [title for message in messages for title in titles_in(message["text"])]

    assert sorted(titles) == sorted(TITLES)
    assert len(titles) == len(set(titles))


# --- 字节边界与兜底续发 ---------------------------------------------------


def test_full_day_messages_stay_inside_the_push_budget():
    messages = notify.report_messages(full_report())

    assert len(messages) == 3
    for message in messages:
        assert len(message["text"].encode("utf-8")) <= notify.MESSAGE_MAX_BYTES
        assert "（续）" not in message["subject"]


def test_overlong_message_is_continued_at_section_boundaries_without_dropping_lines():
    """行文变长时按段落边界续发「（续）」，内容一行不删。"""
    long_name = "很长的股票名称" * 8
    report = full_report(trigger_name=long_name)

    messages = notify.report_messages(report)
    action = [message for message in messages if message["label"].startswith("行动条")]

    assert len(action) > 1
    assert action[0]["subject"] == f"{DATE} 收盘日报"
    assert all(message["subject"].endswith("（续）") for message in action[1:])
    for message in action:
        assert len(message["text"].encode("utf-8")) <= notify.MESSAGE_MAX_BYTES
    # 触发 20 条 + 接近阈值 20 条，拆开也要一条不少
    kept = sum(len(lines_of(message["text"], "sh.60")) for message in action)
    assert kept == 40


def test_a_single_line_longer_than_the_budget_is_cut_between_characters():
    """单段自身超长才按行切，单行超长才按字符切——绝不切出半个汉字。"""
    huge = "长" * 4000  # 3 字节/字，远超单条预算
    report = full_report(triggers=1, near=0, ma=0, industries=0)
    report["triggers"][0]["ruleName"] = huge

    messages = notify.report_messages(report)
    action = [message for message in messages if message["label"].startswith("行动条")]

    assert len(action) > 1
    for message in action:
        body = message["text"]
        assert len(body.encode("utf-8")) <= notify.MESSAGE_MAX_BYTES
        # 能原样编码回去，说明没有在多字节字符中间断开
        assert "长" * 1000 in body or body.count("长") < 1000
        body.encode("utf-8").decode("utf-8")
    joined = "".join(message["text"] for message in action)
    assert joined.count("长") >= 4000


# --- 免责任声明：推送不带、页面仍带 ---------------------------------------


def test_push_bodies_do_not_repeat_the_disclaimer():
    for message in notify.report_messages(full_report()):
        assert "不构成投资建议" not in message["text"]


def test_the_single_alert_push_still_carries_the_disclaimer():
    """只有日报的三条不再重复免责；逐条预警仍带（08 票的既有验收项）。"""
    text = notify.alert_text(
        {
            "code": "sh.600000",
            "name": "浦发银行",
            "ruleName": "突破 60 日",
            "ruleType": "breakout",
            "value": 12.1,
            "price": 12.3,
            "window": 60,
            "tradeDate": DATE,
        }
    )

    assert "不构成投资建议" in text


# --- 逐条投递与逐条记录 ---------------------------------------------------


def save_config(settings, **fields) -> None:
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        notify_store.save_config(conn, fields, timezone=settings.timezone)
    finally:
        conn.close()


def logs(settings) -> list:
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        return conn.execute("SELECT * FROM notification_log ORDER BY id").fetchall()
    finally:
        conn.close()


def test_one_row_per_message_naming_which_message_it_was(local_settings):
    save_config(local_settings, ntfy_topic="long-random-topic")
    pushed: list[dict] = []
    notifier = AlertNotifier(
        local_settings, ntfy_sender=lambda config, payload: pushed.append(payload)
    )

    outcome = notifier.send_report(full_report())

    assert outcome.ok is True
    assert len(pushed) == 3
    rows = logs(local_settings)
    assert len(rows) == 3
    assert [row["detail"] for row in rows] == ["行动条", "观察条", "市场条"]
    assert all(row["result"] == "ok" for row in rows)
    assert all(row["event_id"] is None for row in rows)


def test_many_report_messages_do_not_consume_the_daily_alert_quota(local_settings):
    save_config(local_settings, ntfy_topic="long-random-topic")
    notifier = AlertNotifier(local_settings, ntfy_sender=lambda config, payload: None)

    notifier.send_report(full_report())

    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        assert notify_store.attempted_ids(conn, DATE) == set()
    finally:
        conn.close()


def test_one_failed_message_does_not_stop_the_others(local_settings):
    save_config(local_settings, ntfy_topic="long-random-topic")
    attempted: list[str] = []

    def broken_for_action(config, payload):
        attempted.append(payload["text"])
        if "接近阈值" in payload["text"]:
            raise RuntimeError("这一条炸了")

    notifier = AlertNotifier(local_settings, ntfy_sender=broken_for_action)

    outcome = notifier.send_report(full_report())

    assert outcome.ok is False
    assert "行动条" in outcome.error
    # 其余两条仍然发出
    assert len(attempted) == 3
    # 记录里的 detail 以消息名开头，错误摘要跟在后面
    results = {row["detail"].split("：")[0]: row["result"] for row in logs(local_settings)}
    assert results["行动条"] == "failed"
    assert results["观察条"] == "ok"
    assert results["市场条"] == "ok"


def test_redelivery_resends_every_message(local_settings):
    """补投重发全部消息：宁可重一条，不要漏一段。"""
    save_config(local_settings, ntfy_topic="long-random-topic")
    pushed: list[dict] = []
    notifier = AlertNotifier(
        local_settings, ntfy_sender=lambda config, payload: pushed.append(payload)
    )

    notifier.send_report(full_report())
    notifier.send_report(full_report())

    assert len(pushed) == 6
    assert len(logs(local_settings)) == 6
