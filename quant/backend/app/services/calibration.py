# -*- coding: utf-8 -*-
"""阈值校准：通过判定、发布元数据与原因分类（13 号票）。

口径来源：spec《quant 买卖闭环》「离线回测与校准 → 通过判定与回写」与
`.scratch/trade-plan/06-results-feedback.md`：

- 同一筛选方案 / 交易计划模板三条同时满足才算通过：
  ① 有效交易 ≥ 100 笔且覆盖 ≥ 3 个自然年；
  ② 样本外（后 20%）规则退出期望 R > 0；
  ③ 组合级回测（网格为单标的模拟）年化收益高于等权全市场基准。
- 未通过原因按固定顺序归类为 `sample` / `expectancy` / `benchmark`
  （页面展示为「样本不足 / 样本外无正期望 / 跑输基准」）。
- `calibration` 是发布元数据（代码常量，不是数据库用户数据）：
  `calibrated`（通过并按报告回写默认值）/ `uncalibrated`（尚未校准）/
  `failed`（未通过，带原因）。通过后由开发者按带日期校准报告回写默认值、
  更新本模块与 spec/README，并写入校准日期；复跑不达标恢复为 `failed`。
"""
from __future__ import annotations

CALIBRATED = "calibrated"
UNCALIBRATED = "uncalibrated"
FAILED = "failed"

REASON_SAMPLE = "sample"
REASON_EXPECTANCY = "expectancy"
REASON_BENCHMARK = "benchmark"
REASON_ORDER = (REASON_SAMPLE, REASON_EXPECTANCY, REASON_BENCHMARK)
REASON_LABELS = {
    REASON_SAMPLE: "样本不足",
    REASON_EXPECTANCY: "样本外无正期望",
    REASON_BENCHMARK: "跑输基准",
}

MIN_VALID_TRADES = 100
MIN_YEARS = 3


def calibration_meta(
    status: str = UNCALIBRATED,
    *,
    calibrated_on: str | None = None,
    reason: str | None = None,
) -> dict:
    """发布元数据的统一形状：`{ status, calibratedOn, reason }`。"""
    return {"status": status, "calibratedOn": calibrated_on, "reason": reason}


def uncalibrated() -> dict:
    return calibration_meta(UNCALIBRATED)


def calibrated(calibrated_on: str) -> dict:
    return calibration_meta(CALIBRATED, calibrated_on=calibrated_on)


def failed(reason: str) -> dict:
    if reason not in REASON_LABELS:
        raise ValueError(f"未知校准原因：{reason}")
    return calibration_meta(FAILED, reason=reason)


def judge_pass(
    *,
    valid_trades: int,
    years: int,
    out_of_sample_expectancy_r: float | None,
    portfolio_annualized: float | None,
    benchmark_annualized: float | None,
) -> dict:
    """通过判定三条门槛；缺一不算通过，并给出全部未通过原因。"""
    checks = {
        "sample": {
            "passed": valid_trades >= MIN_VALID_TRADES and years >= MIN_YEARS,
            "validTrades": valid_trades,
            "years": years,
        },
        "expectancy": {
            "passed": out_of_sample_expectancy_r is not None
            and out_of_sample_expectancy_r > 0,
            "outOfSampleExpectancyR": out_of_sample_expectancy_r,
        },
        "benchmark": {
            "passed": portfolio_annualized is not None
            and benchmark_annualized is not None
            and portfolio_annualized > benchmark_annualized,
            "portfolioAnnualized": portfolio_annualized,
            "benchmarkAnnualized": benchmark_annualized,
        },
    }
    reasons: list[str] = []
    if not checks["sample"]["passed"]:
        reasons.append(REASON_SAMPLE)
    if not checks["expectancy"]["passed"]:
        reasons.append(REASON_EXPECTANCY)
    if not checks["benchmark"]["passed"]:
        reasons.append(REASON_BENCHMARK)
    return {
        "passed": not reasons,
        "checks": checks,
        "reasons": reasons,
        "reasonLabels": [REASON_LABELS[reason] for reason in reasons],
        "label": "通过验证"
        if not reasons
        else "未通过：" + "、".join(REASON_LABELS[reason] for reason in reasons),
    }


def metadata_from_verdict(verdict: dict, calibrated_on: str) -> dict:
    """把通过判定转成校准元数据：通过记校准日期，未通过按顺序取首个原因。"""
    if verdict.get("passed"):
        return calibrated(calibrated_on)
    reasons = verdict.get("reasons") or []
    reason = next((item for item in REASON_ORDER if item in reasons), None)
    if reason is None:
        reason = REASON_SAMPLE
    return failed(reason)
