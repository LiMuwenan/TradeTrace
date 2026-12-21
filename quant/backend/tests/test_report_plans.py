# -*- coding: utf-8 -*-
"""日报交易计划区块（10 号票）：`planAlerts` / `holdingPlans` 字段与来源。

覆盖：当日全部计划提醒（含超限未推送）进入 `planAlerts` 且字段完整；同标的同日规则与计划
都保留、不去重；`holdingPlans` 成本来自快照、最新收盘与距止损 / 止盈线百分比、已触发离场；
从未同步 / 陈旧快照 / 快照缺失时不编造成本；日报详情接口与推送正文同源。
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import holdings as holdings_service
from app.services import notify, plan_eval, plans as plans_service
from app.services.notify import AlertNotifier
from app.storage import meta_db, notify_store, rule_store
from app.storage.stock_names import StockNameCache
from factories import write_market

CODE = "sh.600519"
CODE_B = "sh.600000"
NAMES = {CODE: "贵州茅台", CODE_B: "浦发银行"}

TREND_PARAMS = {
    "breakoutWindow": 10,
    "volumeWindow": 2,
    "minVolumeRatio": 1.0,
    "trendMaWindow": 20,
    "maSlopeLookback": 1,
    "maSlopeFlatPct": 0.0,
    "deviationMaWindow": 5,
    "maxDeviationPct": 50.0,
    "timeStopDays": 3,
    "trailingType": "drawdown",
    "trailingDrawdownPct": 8.0,
}


class FakeProvider:
    def fetch_names(self) -> dict[str, str]:
        return dict(NAMES)


@pytest.fixture
def clock(monkeypatch):
    state = {
        "today": date(2026, 1, 5),
        "now": datetime(2026, 3, 1, 4, 0, tzinfo=timezone.utc),
    }
    monkeypatch.setattr(plans_service, "_today", lambda settings: state["today"])
    monkeypatch.setattr(plan_eval, "_utcnow", lambda: state["now"])
    monkeypatch.setattr(holdings_service, "_utcnow", lambda: state["now"])
    return state


@pytest.fixture
def client(local_settings, clock):
    cache = StockNameCache(local_settings.meta_dir, FakeProvider())
    cache.refresh()
    return TestClient(create_app(local_settings, stock_names=cache))


def business_days(count: int, start: str = "2026-01-05") -> list[str]:
    day = date.fromisoformat(start)
    days: list[str] = []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day = date.fromordinal(day.toordinal() + 1)
    return days


def market_row(
    code: str,
    trade_date: str,
    close: float,
    *,
    prev_close: float | None = None,
    volume: float = 1000.0,
) -> dict:
    preclose = close if prev_close is None else prev_close
    pct = (close - preclose) / preclose * 100 if preclose else 0.0
    return {
        "date": trade_date,
        "code": code,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "preclose": preclose,
        "volume": volume,
        "amount": 100_000_000.0,
        "adjustflag": 3,
        "turn": 1.0,
        "tradestatus": 1,
        "pctChg": pct,
        "peTTM": 10.0,
        "pbMRQ": 1.0,
        "psTTM": 1.0,
        "pcfNcfTTM": 1.0,
        "isST": 0,
        "back_factor": 1.0,
    }


def trend_rows(code: str = CODE, count: int = 30) -> list[dict]:
    """前 18 天 10.0、随后 3 天 10.1；第 22 天（idx21）放量突破 10.6，次日 10.8。"""
    days = business_days(count)
    rows: list[dict] = []
    prev: float | None = None
    for index, day in enumerate(days):
        if index < 18:
            close = 10.0
        elif index < 21:
            close = 10.1
        elif index == 21:
            close = 10.6
        elif index == 22:
            close = 10.8
        elif index == 23:
            close = 9.8
        elif index == 24:
            close = 11.0
        else:
            close = 11.0
        volume = 3000.0 if index in (21, 22, 24) else 1000.0
        rows.append(market_row(code, day, close, prev_close=prev, volume=volume))
        prev = close
    return rows


def exit_rows(code: str = CODE, count: int = 30) -> list[dict]:
    """前 21 天 10.1；idx21 入场 10.5；idx22/23 小跌；idx24 跌到 9.0。"""
    days = business_days(count)
    rows: list[dict] = []
    prev: float | None = None
    for index, day in enumerate(days):
        if index <= 20:
            close = 10.1
        elif index == 21:
            close = 10.5
        elif index == 22:
            close = 10.4
        elif index == 23:
            close = 10.3
        elif index == 24:
            close = 9.0
        else:
            close = 8.8
        rows.append(market_row(code, day, close, prev_close=prev))
        prev = close
    return rows


def create_plan(
    client: TestClient, *, code: str = CODE, template: str = "trend_breakout", params=None
) -> dict:
    response = client.post(
        "/api/v1/plans",
        json={"code": code, "template": template, "params": params or TREND_PARAMS},
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def confirm_entry(client: TestClient, plan_id: int, entry_date: str) -> None:
    response = client.post(
        f"/api/v1/plans/{plan_id}/entry/confirm",
        json={"entryDate": entry_date},
    )
    assert response.status_code == 200, response.text


def push_snapshot(
    client: TestClient,
    *,
    code: str = CODE,
    generated_at: str,
    cycle_start: str,
    shares: int = 100,
    cycle_cost: float = -1000.0,
) -> None:
    payload = {
        "schemaVersion": 1,
        "snapshotId": f"snap-{code}-{generated_at}",
        "generatedAt": generated_at,
        "dataRevision": 1,
        "holdings": [
            {
                "accountId": "acc-1",
                "accountName": "华泰证券",
                "code": code.split(".")[-1],
                "name": NAMES.get(code, "测试股票"),
                "shares": shares,
                "avgCost": abs(cycle_cost) / shares,
                "cycleCost": cycle_cost,
                "cycleStartDate": cycle_start,
            }
        ],
        "unmapped": [],
    }
    response = client.post("/api/v1/holdings/snapshot", json=payload)
    assert response.status_code == 200, response.text


def save_notify_config(settings, **fields) -> None:
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        notify_store.save_config(conn, fields, timezone=settings.timezone)
    finally:
        conn.close()


def _no_source():
    raise AssertionError("测试数据已入库，不应取数")


def run_day(settings, trade_date: str, notifier=None) -> dict:
    from app.services import pipeline

    return pipeline.run(
        settings,
        trade_date,
        source_factory=_no_source,
        notifier=notifier,
    )


def generate_report(client: TestClient, trade_date: str) -> dict:
    response = client.post("/api/v1/reports/generate", json={"date": trade_date})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def report_detail(client: TestClient, trade_date: str) -> dict:
    response = client.get(f"/api/v1/reports/{trade_date}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def watch_text(content: dict) -> str:
    return next(
        message["text"]
        for message in notify.report_messages(content)
        if message["name"] == "观察条"
    )


def action_text(content: dict) -> str:
    return next(
        message["text"]
        for message in notify.report_messages(content)
        if message["name"] == "行动条"
    )


# --- planAlerts -------------------------------------------------------------


def test_report_plan_alerts_include_pushed_and_over_limit_events(
    client, local_settings, clock
):
    days = business_days(30)
    write_market(local_settings, trend_rows(CODE) + trend_rows(CODE_B))
    clock["today"] = date.fromisoformat(days[21])
    first = create_plan(client, code=CODE)
    second = create_plan(client, code=CODE_B)
    save_notify_config(local_settings, ntfy_topic="topic", daily_limit=1)
    sent: list[dict] = []
    notifier = AlertNotifier(
        local_settings, ntfy_sender=lambda config, payload: sent.append(payload)
    )

    record = run_day(local_settings, days[21], notifier=notifier)

    assert record["status"] == "ok", record
    report = report_detail(client, days[21])["report"]
    assert report["triggers"] == []
    alerts = report["planAlerts"]
    assert len(alerts) == 2
    assert {item["code"] for item in alerts} == {CODE, CODE_B}
    # 超限未推送的那条仍在 planAlerts 中，只是 pushed=False
    assert sorted(item["pushed"] for item in alerts) == [False, True]
    by_code = {item["code"]: item for item in alerts}
    assert by_code[CODE]["planId"] == first["id"]
    assert by_code[CODE_B]["planId"] == second["id"]
    for item in alerts:
        assert item["action"] == "entry"
        assert item["template"] == "trend_breakout"
        assert item["templateLabel"] == "趋势突破"
        assert item["name"] in ("贵州茅台", "浦发银行")
        assert item["summary"]
        assert any(cond.get("key") == "breakout" for cond in item["conditions"])
        assert item["entryRef"] == 10.6
        assert item["initialStop"] == 10.1
        assert item["targetPrice"] == 11.1
        assert item["priceBasis"] == "后复权"
        assert item["holdingsAsOf"] is None
        assert item["holdingsStale"] is False
    pushed = [item for item in alerts if item["pushed"]]
    assert pushed[0]["pushedAt"] is not None
    assert pushed[0]["pushChannel"] == "ntfy"

    # 推送正文同源：行动条列出两条，观察条首行计数为「计划 2 / 触发 0 / 接近 0」
    action = action_text(report)
    assert "计划提醒（2 条）" in action
    assert CODE in action and CODE_B in action
    assert watch_text(report).splitlines()[0] == (
        f"数据日期：{days[21]} · 计划 2 / 触发 0 / 接近 0"
    )

    listing = client.get("/api/v1/reports").json()["data"]
    assert listing["items"][0]["planAlertCount"] == 2
    assert listing["items"][0]["holdingPlanCount"] == 0


def test_report_rule_and_plan_on_same_code_same_day_are_both_kept(
    client, local_settings, clock
):
    days = business_days(30)
    write_market(local_settings, trend_rows(CODE))
    clock["today"] = date.fromisoformat(days[21])
    create_plan(client, code=CODE)
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        rule_store.create_rule(
            conn,
            type="ma_cross",
            name="均线 2 日",
            scope="single",
            scope_code=CODE,
            window=2,
        )
    finally:
        conn.close()

    run_day(local_settings, days[21], notifier=None)

    report = report_detail(client, days[21])["report"]
    assert any(item["code"] == CODE for item in report["triggers"])
    assert any(item["code"] == CODE for item in report["planAlerts"])
    action = action_text(report)
    assert action.index("计划提醒（1 条）") < action.index("触发（1 条）")
    plan_line = next(
        line for line in action.splitlines() if "入场提醒" in line and CODE in line
    )
    rule_line = next(
        line for line in action.splitlines() if line.startswith(f"- {CODE}")
    )
    assert "趋势突破" in plan_line
    assert "均线 2 日" in rule_line


# --- holdingPlans -----------------------------------------------------------


def test_report_holding_plans_carry_snapshot_cost_and_stop_target_lines(
    client, local_settings, clock
):
    days = business_days(30)
    write_market(local_settings, trend_rows(CODE))
    clock["today"] = date.fromisoformat(days[0])
    clock["now"] = datetime.fromisoformat(f"{days[22]}T04:00:00+00:00")
    plan = create_plan(client, code=CODE)
    confirm_entry(client, plan["id"], days[21])
    push_snapshot(
        client, generated_at=f"{days[22]}T00:00:00Z", cycle_start=days[21]
    )

    generate_report(client, days[22])

    report = report_detail(client, days[22])["report"]
    items = report["holdingPlans"]
    assert len(items) == 1
    item = items[0]
    assert item["planId"] == plan["id"]
    assert item["code"] == CODE
    assert item["name"] == "贵州茅台"
    assert item["template"] == "trend_breakout"
    assert item["templateLabel"] == "趋势突破"
    assert item["entryDate"] == days[21]
    assert item["cost"] == 10.0
    assert item["shares"] == 100
    assert item["latestClose"] == 10.8
    assert item["priceBasis"] == "后复权"
    assert item["initialStop"] == 10.1
    assert item["trailingLine"] == 9.936
    assert item["stopLine"] == 10.1
    assert item["targetPrice"] == 11.1
    assert item["stopDistancePct"] == 6.48
    assert item["targetDistancePct"] == 2.78
    assert item["exitTriggered"] is False
    assert item["holdingsSynced"] is True
    assert item["holdingsAsOf"] == days[22]
    assert item["holdingsStale"] is False
    assert item["inSnapshot"] is True

    watch = watch_text(report)
    assert watch.splitlines()[0] == (
        f"数据日期：{days[22]} · 计划 0 / 触发 0 / 接近 0"
    )
    assert "持有中计划（1 条）" in watch
    line = next(line for line in watch.splitlines() if f"入场 {days[21]}" in line)
    for fragment in (
        f"{CODE} 贵州茅台",
        "成本 10.00",
        "最新收盘 10.80（后复权）",
        "距止损 +6.48%",
        "距止盈 +2.78%",
        "离场条件未触发",
    ):
        assert fragment in line


def test_report_holding_plans_never_synced_mark_and_empty_cost(
    client, local_settings, clock
):
    days = business_days(30)
    write_market(local_settings, trend_rows(CODE))
    clock["today"] = date.fromisoformat(days[0])
    clock["now"] = datetime.fromisoformat(f"{days[22]}T04:00:00+00:00")
    plan = create_plan(client, code=CODE)
    confirm_entry(client, plan["id"], days[21])

    generate_report(client, days[22])

    report = report_detail(client, days[22])["report"]
    item = report["holdingPlans"][0]
    assert item["holdingsSynced"] is False
    assert item["holdingsAsOf"] is None
    assert item["holdingsStale"] is False
    assert item["inSnapshot"] is False
    assert item["cost"] is None
    assert item["latestClose"] == 10.8

    watch = watch_text(report)
    line = next(line for line in watch.splitlines() if f"入场 {days[21]}" in line)
    assert "成本 —" in line
    assert "尚未同步持仓" in line
    assert "成本 0" not in watch
    assert "持仓数据截至" not in watch


def test_report_holding_plans_stale_snapshot_mark_date(
    client, local_settings, clock
):
    days = business_days(30)
    write_market(local_settings, trend_rows(CODE))
    clock["today"] = date.fromisoformat(days[0])
    clock["now"] = datetime.fromisoformat(f"{days[22]}T04:00:00+00:00")
    plan = create_plan(client, code=CODE)
    confirm_entry(client, plan["id"], days[21])
    push_snapshot(
        client, generated_at="2026-01-01T00:00:00Z", cycle_start=days[21]
    )

    generate_report(client, days[22])

    report = report_detail(client, days[22])["report"]
    item = report["holdingPlans"][0]
    assert item["holdingsSynced"] is True
    assert item["holdingsStale"] is True
    assert item["holdingsAsOf"] == "2026-01-01"
    assert item["cost"] == 10.0

    watch = watch_text(report)
    line = next(line for line in watch.splitlines() if f"入场 {days[21]}" in line)
    assert "持仓数据截至 2026-01-01（陈旧）" in line


def test_report_holding_plan_marks_exit_triggered_and_exit_alert(
    client, local_settings, clock
):
    days = business_days(30)
    write_market(local_settings, exit_rows(CODE))
    clock["today"] = date.fromisoformat(days[0])
    clock["now"] = datetime.fromisoformat(f"{days[24]}T04:00:00+00:00")
    push_snapshot(client, generated_at=f"{days[24]}T00:00:00Z", cycle_start=days[21])
    plan = create_plan(client, code=CODE)
    confirm_entry(client, plan["id"], days[21])

    run_day(local_settings, days[24], notifier=None)

    report = report_detail(client, days[24])["report"]
    alerts = report["planAlerts"]
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert["planId"] == plan["id"]
    assert alert["action"] == "exit"
    assert alert["eventType"] == "exit_alert"
    assert alert["pushed"] is False
    assert {cond.get("key") for cond in alert["conditions"]} == {
        "initial_stop",
        "trailing_drawdown",
        "time_stop",
    }
    assert alert["summary"]
    assert alert["initialStop"] == 10.1
    assert alert["targetPrice"] == 10.9
    assert alert["holdingsAsOf"] == days[24]
    assert alert["holdingsStale"] is False

    item = report["holdingPlans"][0]
    assert item["exitTriggered"] is True
    assert item["latestClose"] == 9.0
    assert item["stopLine"] == 10.1
    assert item["stopDistancePct"] == -12.22
    assert item["targetDistancePct"] == 21.11

    action = action_text(report)
    assert "离场提醒" in action
    assert CODE in action
    watch = watch_text(report)
    assert watch.splitlines()[0] == (
        f"数据日期：{days[24]} · 计划 1 / 触发 0 / 接近 0"
    )
    line = next(line for line in watch.splitlines() if f"入场 {days[21]}" in line)
    assert "已触发离场（待确认）" in line
