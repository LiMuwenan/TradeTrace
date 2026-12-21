# -*- coding: utf-8 -*-
"""校准回写与校准状态呈现（13 号票）。

覆盖：通过判定三条边界与原因分类、校准元数据转写、筛选方案元数据带校准字段、
未通过模板不出现在可选列表且预览/创建被拒、未通过模板不产生计划提醒、
默认值与代码常量一致且业务阈值不在 config.toml。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import EXAMPLE_CONFIG_PATH, load_settings
from app.factory import create_app
from app.services import calibration, plan_eval, plan_templates, screening
from app.services import plans as plans_service
from app.storage import plan_store
from app.storage.meta_db import connect
from app.storage.stock_names import StockNameCache
from factories import market_rows, write_market

CODE = "sh.600519"


class FakeProvider:
    def fetch_names(self) -> dict[str, str]:
        return {CODE: "贵州茅台"}


@pytest.fixture
def client(local_settings):
    cache = StockNameCache(local_settings.meta_dir, FakeProvider())
    cache.refresh()
    return TestClient(create_app(local_settings, stock_names=cache))


# --- 通过判定三条边界与原因分类 ---------------------------------------------


def test_sample_threshold_requires_100_trades_and_3_years():
    passed = calibration.judge_pass(
        valid_trades=100,
        years=3,
        out_of_sample_expectancy_r=0.1,
        portfolio_annualized=0.12,
        benchmark_annualized=0.05,
    )
    assert passed["passed"] is True
    assert passed["reasons"] == []
    assert passed["label"] == "通过验证"

    too_few = calibration.judge_pass(
        valid_trades=99,
        years=3,
        out_of_sample_expectancy_r=0.1,
        portfolio_annualized=0.12,
        benchmark_annualized=0.05,
    )
    assert too_few["passed"] is False
    assert too_few["reasons"] == ["sample"]
    assert too_few["reasonLabels"] == ["样本不足"]

    too_short = calibration.judge_pass(
        valid_trades=100,
        years=2,
        out_of_sample_expectancy_r=0.1,
        portfolio_annualized=0.12,
        benchmark_annualized=0.05,
    )
    assert too_short["passed"] is False
    assert too_short["reasons"] == ["sample"]


def test_out_of_sample_expectancy_must_be_positive():
    positive = calibration.judge_pass(
        valid_trades=120,
        years=4,
        out_of_sample_expectancy_r=0.001,
        portfolio_annualized=0.12,
        benchmark_annualized=0.05,
    )
    assert positive["passed"] is True

    negative = calibration.judge_pass(
        valid_trades=120,
        years=4,
        out_of_sample_expectancy_r=-0.01,
        portfolio_annualized=0.12,
        benchmark_annualized=0.05,
    )
    assert negative["passed"] is False
    assert negative["reasons"] == ["expectancy"]
    assert negative["reasonLabels"] == ["样本外无正期望"]

    missing = calibration.judge_pass(
        valid_trades=120,
        years=4,
        out_of_sample_expectancy_r=None,
        portfolio_annualized=0.12,
        benchmark_annualized=0.05,
    )
    assert missing["passed"] is False
    assert missing["reasons"] == ["expectancy"]


def test_portfolio_annualized_must_beat_benchmark_and_collect_all_reasons():
    beat = calibration.judge_pass(
        valid_trades=120,
        years=4,
        out_of_sample_expectancy_r=0.05,
        portfolio_annualized=0.08,
        benchmark_annualized=0.05,
    )
    assert beat["passed"] is True

    lag = calibration.judge_pass(
        valid_trades=120,
        years=4,
        out_of_sample_expectancy_r=0.05,
        portfolio_annualized=0.05,
        benchmark_annualized=0.05,
    )
    assert lag["passed"] is False
    assert lag["reasons"] == ["benchmark"]
    assert lag["reasonLabels"] == ["跑输基准"]

    everything_wrong = calibration.judge_pass(
        valid_trades=10,
        years=1,
        out_of_sample_expectancy_r=-1.0,
        portfolio_annualized=0.01,
        benchmark_annualized=0.10,
    )
    assert everything_wrong["passed"] is False
    assert everything_wrong["reasons"] == ["sample", "expectancy", "benchmark"]
    assert everything_wrong["label"] == "未通过：样本不足、样本外无正期望、跑输基准"


def test_metadata_from_verdict_maps_pass_and_first_reason():
    passed = calibration.metadata_from_verdict({"passed": True, "reasons": []}, "2026-12-31")
    assert passed == {"status": "calibrated", "calibratedOn": "2026-12-31", "reason": None}

    failed = calibration.metadata_from_verdict(
        {"passed": False, "reasons": ["benchmark", "expectancy"]}, "2026-12-31"
    )
    assert failed == {"status": "failed", "calibratedOn": None, "reason": "expectancy"}

    with pytest.raises(ValueError):
        calibration.failed("unknown")


# --- 元数据接口 ---------------------------------------------------------------


def test_screening_metadata_returns_calibration_for_every_preset(client):
    items = client.get("/api/v1/screenings").json()["data"]["items"]
    assert len(items) == 5
    for item in items:
        assert item["calibration"] == {
            "status": "uncalibrated",
            "calibratedOn": None,
            "reason": None,
        }


def test_failed_template_is_hidden_and_rejected(client, monkeypatch):
    monkeypatch.setitem(
        plan_templates.TEMPLATES[plan_templates.GRID],
        "calibration",
        calibration.failed("sample"),
    )
    items = client.get("/api/v1/plans/templates").json()["data"]["items"]
    assert plan_templates.GRID not in {item["id"] for item in items}

    response = client.post(
        "/api/v1/plans/preview",
        json={"code": "600519", "template": plan_templates.GRID, "planCapital": 100000},
    )
    assert response.status_code == 400
    assert "未通过回测验证" in response.json()["message"]

    created = client.post(
        "/api/v1/plans",
        json={"code": "600519", "template": plan_templates.GRID, "planCapital": 100000},
    )
    assert created.status_code == 400
    assert "未通过回测验证" in created.json()["message"]


def test_failed_template_produces_no_plan_alerts(local_settings, monkeypatch):
    rows = market_rows(CODE, [10.0] * 30)
    write_market(local_settings, rows)
    days = [row["date"] for row in rows]
    params = plan_templates.resolve_params(
        plan_templates.get_template(plan_templates.TREND_BREAKOUT), {}
    )
    with plan_store.write_tx(local_settings.meta_dir, local_settings.timezone) as tx:
        plan_id = plan_store.insert_plan(
            tx,
            code=CODE,
            template=plan_templates.TREND_BREAKOUT,
            params=params,
            created_date=days[-2],
            created_at="2026-01-01T00:00:00+08:00",
        )

    monkeypatch.setitem(
        plan_templates.TEMPLATES[plan_templates.TREND_BREAKOUT],
        "calibration",
        calibration.failed("expectancy"),
    )
    summary = plan_eval.evaluate_day(local_settings, days[-1])
    assert summary["evaluated"] == 0
    assert summary["entryAlerts"] == 0

    conn = connect(local_settings.meta_dir, local_settings.timezone)
    try:
        plan = plan_store.get_plan(conn, plan_id)
        events = conn.execute("SELECT COUNT(*) FROM plan_event").fetchone()[0]
    finally:
        conn.close()
    assert plan["status"] == "pending"
    assert events == 0


# --- 默认值与代码常量 / config.toml 边界 --------------------------------------


def test_defaults_come_from_code_constants_and_not_config_toml():
    presets = screening.list_presets()["items"]
    for item in presets:
        assert item["defaults"] == {
            spec["name"]: spec["default"] for spec in item["params"]
        }
        assert item["calibration"]["status"] in {
            calibration.CALIBRATED,
            calibration.UNCALIBRATED,
            calibration.FAILED,
        }

    for template in plan_templates.public_templates():
        assert template["defaults"] == {
            spec["name"]: spec["default"] for spec in template["params"]
        }
        assert template["calibration"] == calibration.uncalibrated()

    settings = load_settings(EXAMPLE_CONFIG_PATH)
    config_text = EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8")
    threshold_names = {
        spec["name"]
        for template in plan_templates.TEMPLATES.values()
        for spec in template["params"]
    } | {
        spec["name"]
        for preset in screening.PRESETS.values()
        for spec in preset["params"]
        if len(spec["name"]) > 3
    }
    for name in threshold_names:
        assert not hasattr(settings, name)
        assert name not in config_text
