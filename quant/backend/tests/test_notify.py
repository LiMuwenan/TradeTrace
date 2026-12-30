# -*- coding: utf-8 -*-
"""通知通道：正文自足、ntfy→邮件降级、投递记录，以及无每日上限的投递幂等口径。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import notify, rule_eval
from app.services.notify import AlertNotifier, PushOutcome
from app.storage import meta_db, notify_store, rule_store

CODE = "sh.600000"

ALERT = {
    "id": 1,
    "code": CODE,
    "name": "浦发银行",
    "ruleId": 3,
    "ruleType": "breakout",
    "ruleName": "突破 60 日",
    "value": 12.10,
    "threshold": None,
    "price": 12.30,
    "window": 60,
    "tradeDate": "2026-06-11",
}


def save_config(local_settings, **fields):
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        notify_store.save_config(conn, fields, timezone=local_settings.timezone)
    finally:
        conn.close()


def logs(local_settings) -> list:
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        return conn.execute("SELECT * FROM notification_log ORDER BY id").fetchall()
    finally:
        conn.close()


@pytest.fixture
def alert(local_settings) -> dict:
    """一条真实存在的预警（notification_log 对事件行有外键）。"""
    return {**ALERT, "id": seed_pending(local_settings, 1)[0]}


def test_alert_text_is_self_contained():
    text = notify.alert_text(ALERT)

    assert CODE in text
    assert "浦发银行" in text
    assert "突破 60 日" in text
    assert "12.30" in text  # 判定价
    assert "12.10" in text  # 指标值
    assert "2026-06-11" in text
    assert "不构成投资建议" in text


@pytest.mark.parametrize(
    "rule_type, expected",
    [
        ("oversold", "回落"),
        ("volume_surge", "量比"),
        ("volume_shrink", "量比"),
        ("ma_cross", "均线"),
        ("breakout", "前 60 日最高"),
    ],
)
def test_alert_text_describes_each_rule_type(rule_type, expected):
    text = notify.alert_text({**ALERT, "ruleType": rule_type, "threshold": 20.0})

    assert expected in text


def test_ntfy_success_writes_ok_log(local_settings, alert):
    save_config(local_settings, ntfy_topic="long-random-topic")
    sent: list[dict] = []
    notifier = AlertNotifier(
        local_settings,
        ntfy_sender=lambda config, alert: sent.append(alert),
    )

    outcome = notifier.send(alert)

    assert outcome == PushOutcome(ok=True, channel="ntfy")
    assert len(sent) == 1
    rows = logs(local_settings)
    assert len(rows) == 1
    assert rows[0]["result"] == "ok"
    assert rows[0]["channel"] == "ntfy"
    assert rows[0]["event_id"] == alert["id"]


def test_post_ntfy_sends_ua_topic_and_token(monkeypatch, local_settings, alert):
    """出站请求要自带 UA：自建 ntfy 走 Cloudflare 时默认 Python-urllib UA 会被 403（1010）。

    只替换 `urlopen`，其余仍走真实实现——URL 拼接、鉴权头、降级链都要被覆盖到。
    """
    save_config(
        local_settings,
        ntfy_server="https://ntfy.example.com",
        ntfy_topic="lianghua",
        ntfy_token="tk_test",
    )
    captured: dict[str, object] = {}

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)

    outcome = AlertNotifier(local_settings).send(alert)

    assert outcome == PushOutcome(ok=True, channel="ntfy")
    request = captured["request"]
    assert request.full_url == "https://ntfy.example.com/lianghua"
    assert request.get_header("User-agent") == notify.NTFY_USER_AGENT
    assert request.get_header("Authorization") == "Bearer tk_test"
    assert captured["timeout"] == notify.NTFY_TIMEOUT


def test_ntfy_failure_falls_back_to_email(local_settings, alert):
    save_config(
        local_settings,
        ntfy_topic="long-random-topic",
        smtp_host="smtp.example.com",
        smtp_port=465,
        email_to="me@example.com",
    )

    def broken(config, alert):
        raise TimeoutError("ntfy 超时")

    mails: list[dict] = []
    notifier = AlertNotifier(
        local_settings,
        ntfy_sender=broken,
        email_sender=lambda config, alert: mails.append(alert),
    )

    outcome = notifier.send(alert)

    assert outcome.ok is True
    assert outcome.channel == "email"
    assert len(mails) == 1
    row = logs(local_settings)[0]
    assert row["result"] == "fallback"
    assert row["channel"] == "email"
    assert "ntfy 超时" in row["detail"]


def test_both_channels_failing_is_recorded_as_failed(local_settings, alert):
    save_config(
        local_settings,
        ntfy_topic="long-random-topic",
        smtp_host="smtp.example.com",
        email_to="me@example.com",
    )

    def broken(config, alert):
        raise TimeoutError("连不上")

    notifier = AlertNotifier(local_settings, ntfy_sender=broken, email_sender=broken)

    outcome = notifier.send(alert)

    assert outcome.ok is False
    assert "ntfy" in outcome.error and "邮件" in outcome.error
    row = logs(local_settings)[0]
    assert row["result"] == "failed"
    assert row["channel"] is None


def test_unconfigured_notifier_sends_nothing(local_settings, alert):
    notifier = AlertNotifier(local_settings)

    assert notifier.configured is False
    outcome = notifier.send(alert)

    assert outcome.ok is False
    assert outcome.error == "未配置任何通知通道"
    assert logs(local_settings)[0]["result"] == "failed"


def test_email_only_config_is_ready(local_settings, alert):
    save_config(local_settings, smtp_host="smtp.example.com", email_to="me@example.com")
    notifier = AlertNotifier(
        local_settings, email_sender=lambda config, alert: None
    )

    assert notifier.configured is True
    assert notifier.send(alert).channel == "email"
    assert logs(local_settings)[0]["result"] == "ok"


def test_test_notification_does_not_consume_quota(local_settings):
    save_config(local_settings, ntfy_topic="long-random-topic")
    notifier = AlertNotifier(local_settings, ntfy_sender=lambda config, alert: None)

    notifier.send_test(notify.build_test_alert(local_settings))

    assert len(logs(local_settings)) == 1
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        assert notify_store.attempted_ids(conn, "2026-06-11") == set()
    finally:
        conn.close()


# --- 推送投递与幂等（ADR 0024：无每日上限） -------------------------------


class CountingNotifier:
    configured = True

    def __init__(self) -> None:
        self.sent: list[int] = []

    def send(self, alert: dict) -> PushOutcome:
        self.sent.append(alert["id"])
        return PushOutcome(ok=True, channel="fake")


def seed_pending(local_settings, count: int, trade_date: str = "2026-06-11") -> list[int]:
    """造 count 条待推送的预警，返回它们的 id。"""
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        rule = rule_store.create_rule(conn, type="breakout", name="突破", window=60)
        ids = []
        for index in range(count):
            rule_store.record_event(
                conn,
                code=f"sh.60{index:04d}",
                rule_id=rule.id,
                trade_date=trade_date,
                event="enter",
                value=12.0,
                price=12.1,
            )
            ids.append(int(rule_store.last_event(conn, f"sh.60{index:04d}", rule.id)["id"]))
        return ids
    finally:
        conn.close()


def test_no_daily_cap_sends_all_pending_even_with_legacy_limit_row(local_settings):
    """库中遗留 daily_limit=2 / limit_enabled=1 也不再拦截推送（ADR 0024）。"""
    save_config(local_settings, ntfy_topic="topic", daily_limit=2, limit_enabled=True)
    seed_pending(local_settings, 5)
    notifier = CountingNotifier()

    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        summary = rule_eval._push_pending(conn, local_settings, "2026-06-11", notifier)
    finally:
        conn.close()

    assert len(notifier.sent) == 5
    assert summary["attempted"] == 5
    assert summary["succeeded"] == 5
    assert summary["skipped"] == 0


def test_rerun_retries_failed_without_cap_and_skips_already_pushed(local_settings):
    """失败后重跑全部重试且不受条数限制；已成功 pushed_at 的不重复推送。"""
    save_config(local_settings, ntfy_topic="topic", daily_limit=2)
    seed_pending(local_settings, 5, trade_date="2026-06-11")
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        # 两条已推送成功（有 pushed_at），两条已尝试但失败（无 pushed_at），一条未尝试
        rows = rule_store.pending_alerts(conn, "2026-06-11")
        for row in rows[:2]:
            rule_store.mark_pushed(conn, int(row["id"]), channel="ntfy", timezone=local_settings.timezone)
        for row in rows[2:4]:
            notify_store.log_attempt(
                conn,
                event_id=int(row["id"]),
                trade_date="2026-06-11",
                channel=None,
                result=notify_store.RESULT_FAILED,
                detail="上次失败",
                timezone=local_settings.timezone,
            )
        notifier = CountingNotifier()
        summary = rule_eval._push_pending(conn, local_settings, "2026-06-11", notifier)
    finally:
        conn.close()

    # 只剩 3 条未推送的会被投递，无额度截断
    assert len(notifier.sent) == 3
    assert summary["attempted"] == 3
    assert summary["skipped"] == 0


# --- 设置接口 -------------------------------------------------------------


def make_client(local_settings) -> TestClient:
    return TestClient(create_app(local_settings))


def test_read_config_masks_credentials(local_settings):
    save_config(
        local_settings,
        ntfy_topic="topic-abc",
        ntfy_token="tk-secret",
        smtp_host="smtp.example.com",
        smtp_password="pwd-secret",
        email_to="me@example.com",
    )
    client = make_client(local_settings)

    data = client.get("/api/v1/settings/notification").json()["data"]

    assert "tk-secret" not in str(data)
    assert "pwd-secret" not in str(data)
    assert data["ntfyTokenConfigured"] is True
    assert data["smtpPasswordConfigured"] is True
    assert data["ntfyTopic"] == "topic-abc"  # 主题名要给手机端订阅用，不能藏
    assert data["configured"] is True
    assert "limit" not in data["usage"]
    assert "dailyLimit" not in data and "limitEnabled" not in data


def test_update_saves_and_keeps_untouched_fields(local_settings):
    client = make_client(local_settings)
    client.put(
        "/api/v1/settings/notification",
        json={"ntfyServer": "https://ntfy.example.com", "ntfyTopic": "topic-abc", "smtpPassword": "pwd"},
    )

    data = client.put(
        "/api/v1/settings/notification", json={"smtpHost": "smtp.example.com"}
    ).json()["data"]

    assert data["smtpHost"] == "smtp.example.com"
    assert data["ntfyTopic"] == "topic-abc"
    assert data["smtpPasswordConfigured"] is True


def test_legacy_daily_limit_fields_are_ignored(local_settings):
    """旧客户端传 dailyLimit/limitEnabled 不会报错，也不会触发任何限流。"""
    client = make_client(local_settings)
    response = client.put(
        "/api/v1/settings/notification",
        json={"ntfyTopic": "topic-abc", "dailyLimit": 1, "limitEnabled": True},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert "dailyLimit" not in data and "limitEnabled" not in data
    assert "limit" not in data["usage"]


def test_update_with_empty_string_clears_field(local_settings):
    client = make_client(local_settings)
    client.put("/api/v1/settings/notification", json={"ntfyTopic": "topic-abc"})

    data = client.put("/api/v1/settings/notification", json={"ntfyTopic": ""}).json()["data"]

    assert data["ntfyTopic"] is None
    assert data["configured"] is False


@pytest.mark.parametrize(
    "payload",
    [
        {"ntfyServer": "ntfy.example.com"},
        {"emailTo": "not-an-email"},
        {"smtpPort": 0},
        {"smtpPort": 70000},
    ],
)
def test_invalid_config_is_400(local_settings, payload):
    client = make_client(local_settings)

    response = client.put("/api/v1/settings/notification", json=payload)

    assert response.status_code == 400
    assert response.json()["code"] == 400


def test_test_notification_reports_missing_channel(local_settings):
    client = make_client(local_settings)

    data = client.post("/api/v1/settings/notification/test").json()["data"]

    assert data["ok"] is False
    assert "尚未配置" in data["error"]


def test_log_endpoint_lists_attempts(local_settings, alert):
    save_config(local_settings, ntfy_topic="topic")
    AlertNotifier(local_settings, ntfy_sender=lambda c, a: None).send(alert)
    client = make_client(local_settings)

    data = client.get("/api/v1/notifications/log").json()["data"]

    assert data["total"] == 1
    item = data["items"][0]
    assert item["result"] == "ok"
    assert item["channel"] == "ntfy"
    assert item["tradeDate"] == "2026-06-11"


def test_log_endpoint_rejects_bad_paging(local_settings):
    client = make_client(local_settings)

    assert client.get("/api/v1/notifications/log", params={"page": 0}).status_code == 400
    assert client.get("/api/v1/notifications/log", params={"pageSize": 0}).status_code == 400


def test_blank_ntfy_server_falls_back_to_default(local_settings):
    """服务地址没有「清空」语义：留空即恢复默认，不能落 None 后拼 URL 报错。"""
    client = make_client(local_settings)

    data = client.put("/api/v1/settings/notification", json={"ntfyServer": ""}).json()["data"]

    assert data["ntfyServer"] == notify_store.DEFAULT_NTFY_SERVER


def test_usage_follows_latest_attempt_date(local_settings):
    """用量按交易日展示，用最近投递的交易日而不是打开设置页那天的自然日。"""
    save_config(local_settings, ntfy_topic="topic")
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        notify_store.log_attempt(
            conn,
            event_id=None,
            trade_date="2026-06-12",
            channel="ntfy",
            result=notify_store.RESULT_OK,
            timezone=local_settings.timezone,
        )
    finally:
        conn.close()

    data = make_client(local_settings).get("/api/v1/settings/notification").json()["data"]

    assert data["usage"]["date"] == "2026-06-12"


# --- 日报「均线到线」区块（03 号票，Seam 2：纯文本函数） -------------------


def watch_text(report: dict) -> str:
    """观察条正文（均线到线 + 自选涨跌）。推送成品只有 `report_messages` 一个出口。"""
    return next(
        message["text"]
        for message in notify.report_messages(report)
        if message["name"] == "观察条"
    )


def ma_touch(
    window: int,
    touch_type: str,
    *,
    deviation: float = 0.8,
    streak: int | None = 3,
    side: str = "above",
) -> dict:
    return {
        "window": window,
        "touchType": touch_type,
        "deviationPct": deviation,
        "closeSide": side,
        "streakDays": streak,
    }


def ma_item(code: str, name: str, touches: list[dict]) -> dict:
    return {"code": code, "name": name, "close": 12.3, "touches": touches}


def ma_report(items: list[dict]) -> dict:
    """一份含「均线到线」区块的日报产物（其余段落为空，隔离断言）。"""
    return {
        "tradeDate": "2026-06-11",
        "dataDate": "2026-06-11",
        "triggers": [],
        "nearMisses": [],
        "watchlistSummary": {"total": 1, "up": 1, "down": 0, "flat": 0, "suspended": 0},
        "maPositions": {"tradeDate": "2026-06-11", "items": items},
    }


@pytest.mark.parametrize(
    "touch_type, label",
    [
        ("cross_up", "上穿"),
        ("cross_down", "下穿"),
        ("touch_up", "上探未过"),
        ("touch_down", "下探回升"),
    ],
)
def test_watch_text_names_each_ma_touch_direction(touch_type, label):
    text = watch_text(ma_report([ma_item(CODE, "浦发银行", [ma_touch(20, touch_type)])]))

    assert f"MA20 {label}" in text
    # 四态各带方向，不能退化成笼统的「触及」
    assert "触及" not in text


def test_watch_text_merges_parallel_moving_averages_into_one_line():
    text = watch_text(
        ma_report([ma_item(CODE, "浦发银行", [ma_touch(20, "cross_up"), ma_touch(5, "cross_up")])])
    )

    line = next(item for item in text.splitlines() if CODE in item)
    assert "MA5、MA20 上穿" in line
    # 同一只票只占一行
    assert text.count(CODE) == 1


def test_watch_text_keeps_directions_apart_for_one_stock():
    text = watch_text(
        ma_report(
            [ma_item(CODE, "浦发银行", [ma_touch(5, "touch_down"), ma_touch(20, "cross_up")])]
        )
    )

    line = next(item for item in text.splitlines() if CODE in item)
    assert "MA5 下探回升" in line
    assert "MA20 上穿" in line


def test_watch_text_caps_ma_lines_at_twenty_and_points_to_web():
    items = [
        ma_item(f"sh.60{index:04d}", "股票", [ma_touch(20, "cross_up")]) for index in range(25)
    ]

    text = watch_text(ma_report(items))

    assert text.count("\n- sh.60") == notify.REPORT_MAX_ITEMS
    assert "另有 5 条，见 Web" in text


def test_watch_text_says_no_ma_touch_in_a_single_line():
    text = watch_text(ma_report([]))

    assert "今日无到线" in text
    # 「暂无数据」会被读成投递失败或数据缺失
    assert "暂无数据" not in text


def test_watch_text_ma_line_carries_deviation_and_streak_side():
    above = watch_text(
        ma_report([ma_item(CODE, "浦发银行", [ma_touch(20, "touch_down", streak=3)])])
    )
    below = watch_text(
        ma_report(
            [
                ma_item(
                    CODE,
                    "浦发银行",
                    [ma_touch(20, "touch_up", deviation=-0.8, streak=1, side="below")],
                )
            ]
        )
    )

    assert "收盘 +0.80%（连续 3 天在上方）" in above
    assert "收盘 -0.80%（连续 1 天在下方）" in below


def test_watch_text_ma_section_has_count_and_data_date_without_disclaimer():
    """推送不再逐条重复免责（08 号实现票）；免责的家在页面。"""
    text = watch_text(ma_report([ma_item(CODE, "浦发银行", [ma_touch(20, "cross_up")])]))

    assert "均线到线（1 条）" in text
    assert text.splitlines()[0].startswith("数据日期：2026-06-11")
    assert "不构成投资建议" not in text


@pytest.mark.parametrize("touch_type", ["cross_up", "cross_down", "touch_up", "touch_down"])
def test_ma_touch_wording_states_facts_only(touch_type):
    text = watch_text(ma_report([ma_item(CODE, "浦发银行", [ma_touch(20, touch_type)])]))

    for banned in ("支撑", "压力", "买点", "有效突破"):
        assert banned not in text


def test_watch_text_says_ma_data_unavailable_instead_of_no_touch():
    """数据不可用时不能写「今日无到线」：那是「算过了，一条都没有」的说法。"""
    report = ma_report([])
    report["maPositions"] = {"tradeDate": "2026-06-11", "items": [], "unavailable": True}

    text = watch_text(report)

    assert "均线数据不可用" in text
    assert "今日无到线" not in text
