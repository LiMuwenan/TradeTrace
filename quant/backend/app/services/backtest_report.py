# -*- coding: utf-8 -*-
"""波段离线回测 Markdown 报告渲染与落盘（11 号票）。

报告头部固定写明数据截至日、样本区间、费用 / 滑点 / 成交口径、样本数与门槛判定；
每次运行写出 `YYYY-MM-DD-<主题>.md`，同名已存在时递增后缀，永不覆盖旧报告。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from app.services import plan_templates
from app.services.backtest_engine import (
    COMMISSION_RATE,
    DEFAULT_SLIPPAGE,
    DEFAULT_MAX_POSITIONS,
    MIN_VALID_TRADES,
    PRELIMINARY_MIN_TRADES,
    SELL_FEE_RATE,
    SLIPPAGE_SENSITIVITY,
    STAMP_DUTY_RATE,
    TRADING_DAYS_PER_YEAR,
)


def _pct(value: object, digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{float(value) * 100:.{digits}f}%"


def _number(value: object, digits: int = 4) -> str:
    if value is None:
        return "—"
    return f"{float(value):.{digits}f}"


def _money(value: object) -> str:
    if value is None:
        return "—"
    return f"{float(value):,.2f}"


def _params_text(params: dict) -> str:
    parts = [f"{key}={params[key]}" for key in sorted(params)]
    return "；".join(parts)


def _slippage_label(value: float) -> str:
    return f"{value * 100:g}%"


def render_report(result: dict) -> str:
    sample = result["sample"]
    benchmark = result["benchmark"]
    assumptions = result["assumptions"]
    templates = result["templates"]
    lines: list[str] = []

    def add(text: str = "") -> None:
        lines.append(text)

    add(f"# 波段交易计划离线回测报告（{result['topic']}）")
    add()
    add(f"- 生成日期：{result['generatedOn']}")
    add(f"- 数据截至日：{result['dataAsOf']}")
    range_note = (
        f"{sample['start']} ~ {sample['end']}（{sample['tradingDays']} 个交易日；"
        f"主统计区间 {sample['mainStart']} 起，1990–2009 仅作参照、不进结论"
    )
    if sample.get("referenceExcluded"):
        range_note += "；本次传入开始日早于 2010-01-01，已按主统计区间截断"
    range_note += "）"
    add(f"- 样本区间：{range_note}")
    add(
        "- 样本外划分：前 80% 调参截至 "
        f"{sample['inSampleEnd'] or '—'}；后 20% 样本外自 "
        f"{sample['outOfSampleStart'] or '—'} 起（定稿以样本外为准）"
    )
    add(
        "- 费用口径："
        f"买入佣金 {COMMISSION_RATE * 100:.4f}%（全佣，无最低佣金、无过户费、无印花税）；"
        f"卖出佣金 {COMMISSION_RATE * 100:.4f}% + 印花税 {STAMP_DUTY_RATE * 100:.4f}%"
        f"（全佣，无最低佣金、无过户费；卖出合计 {SELL_FEE_RATE * 100:.4f}%）；"
        f"滑点默认单边 {assumptions['defaultSlippage'] * 100:g}%"
    )
    add(
        "- 滑点敏感性："
        + " / ".join(_slippage_label(value) for value in SLIPPAGE_SENSITIVITY)
    )
    add(
        "- 成交口径：T 日收盘出信号、T+1 开盘成交；涨停买不进放弃信号（不顺延、不追高）；"
        "跌停卖不出或停牌（tradestatus = 0）顺延到下一个可成交日开盘；"
        "判定用后复权序列，撮合与费用用当日不复权开盘价，持仓收益用后复权价；"
        "除权日不剔除；不模拟整手与盘中回转（金额等权、股数允许小数）"
    )
    add(
        "- 涨跌停判定：主板 10% / 创业板与科创板 20% / 北交所 30% / ST 5%，"
        f"留 {assumptions['limitTolerance']:g}pp 容差；无涨跌幅限制的新股交易日不判触板"
    )
    add(
        "- 基准：同一 Parquet 硬过滤后股票池等权，按日后复权收益链式累乘（不做沪深 300）；"
        f"样本区间收益 {_pct(benchmark['sampleReturn'])}，" f"最大回撤 {_pct(benchmark['maxDrawdown'])}，"
        f"含 ≥{benchmark['threshold'] * 100:g}% 下跌期：{'是' if benchmark['hasDrawdown'] else '否'}"
    )
    add(f"- 组合口径：等权仓位、同时持仓上限默认 {assumptions['maxPositions']} 只；"
        f"初始资金 {_money(assumptions['initialCapital'])}；满仓后新信号按"
        "「信号日成交额降序、代码升序」固定排序丢弃（不顺延、不替补）")
    threshold_parts = []
    for template_id, item in templates.items():
        threshold = item["threshold"]
        threshold_parts.append(
            f"{item['label']}（{template_id}）有效交易 {threshold['validTrades']} 笔"
            f" → {threshold['label']}"
        )
    add(
        "- 样本数与门槛判定："
        f"有效交易 ≥ {MIN_VALID_TRADES} 笔可下结论；{PRELIMINARY_MIN_TRADES}–"
        f"{MIN_VALID_TRADES - 1} 笔初步观察；< {PRELIMINARY_MIN_TRADES} 笔不展示胜率。"
        + "；".join(threshold_parts)
    )
    add(
        "- 数据边界：退市股在库，按「当时库内可交易全体」选股；停牌行不进窗口；"
        "前向窗口跨退市或停牌不全的样本按持有期缺失剔除，不补数、不前向填充；"
        f"本机行情库止于 {result['dataAsOf']}"
    )
    add("- 边界提示：本报告仅用于规则统计校准，不构成投资建议。")
    add()

    add("## 一、事件研究")
    add()
    add(
        "口径：T 日收盘按模板出信号，T+1 开盘入场；固定持有期 N 日为买入后持有至"
        "第 N 个交易日收盘（窗口内停牌/缺行/退市即缺失剔除，收益按后复权价计算）；"
        "规则退出为初始止损 + 所选移动止盈变体 + 时间止损，离场信号次日开盘成交，"
        "跌停/停牌顺延；1R = 入场参考价 − 初始止损价，费用与滑点按表头口径计入。"
    )
    add()
    for template_id, item in templates.items():
        event = item["eventStudy"]
        add(f"### {item['label']}（{template_id}）")
        add()
        add(f"- 参数：{_params_text(item['params'])}")
        abandoned = event["abandoned"]
        add(
            f"- 信号数：{event['signalCount']}；可入场：{event['entries']}；"
            f"放弃：涨停 {abandoned['limitUp']} / 停牌 {abandoned['suspended']} / "
            f"数据缺失 {abandoned['missing']}；入场风险距离无效：{event['invalidRisk']}"
        )
        add()
        add("**固定持有期前瞻收益**")
        add()
        add(
            "| 持有期 | 样本数 | 均值 | 中位数 | 胜率 | P25 | P75 | 基准均值 | "
            "超额均值 | MFE均值 | MAE均值 | 样本判定 |"
        )
        add("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for horizon_key in ("1", "3", "5", "10", "20"):
            stats = event["forward"].get(horizon_key)
            if stats is None:
                continue
            add(
                f"| {horizon_key} 日 | {stats['count']} | {_pct(stats['mean'])} | "
                f"{_pct(stats['median'])} | {_pct(stats['winRate'])} | "
                f"{_pct(stats['p25'])} | {_pct(stats['p75'])} | "
                f"{_pct(stats['benchmarkMean'])} | {_pct(stats['excessMean'])} | "
                f"{_pct(stats['mfeMean'])} | {_pct(stats['maeMean'])} | "
                f"{stats['sampleLabel']} |"
            )
        add()
        add("**规则退出（初始止损 + 移动止盈变体 + 时间止损）**")
        add()
        add(
            "| 移动止盈口径 | 样本数 | 胜率 | 盈亏比 | 期望R | 平均收益 | 中位数 | "
            "持有天数均值 | MFE均值 | MAE均值 | 样本判定 | 未平仓/不可成交 |"
        )
        add("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for variant in plan_templates.TRAILING_TYPES:
            stats = event["ruleExits"].get(variant)
            if stats is None:
                continue
            add(
                f"| {variant}（{plan_templates.TRAILING_TYPE_LABELS.get(variant, variant)}） | "
                f"{stats['count']} | {_pct(stats['winRate'])} | "
                f"{_number(stats['profitLossRatio'], 2)} | "
                f"{_number(stats['expectancyR'], 4)} | {_pct(stats['meanReturn'])} | "
                f"{_pct(stats['medianReturn'])} | {_number(stats['meanHoldingDays'], 2)} | "
                f"{_pct(stats['mfeMean'])} | {_pct(stats['maeMean'])} | "
                f"{stats['sampleLabel']} | {stats['unclosed']}/{stats['unexecutable']} |"
            )
        add()
        default_variant = item["defaultVariant"]
        default_stats = event["ruleExits"][default_variant]
        distribution = "，".join(
            f"{bucket['label']} 日：{bucket['count']}"
            for bucket in default_stats["holdingDaysDistribution"]
        )
        add(f"- 持有天数分布（{default_variant}）：{distribution}")
        add(
            f"- 80/20 划分（{default_variant}）：样本内 {default_stats['inSample']['count']} 笔"
            f"（期望R {_number(default_stats['inSample']['expectancyR'], 4)}）；"
            f"样本外 {default_stats['outOfSample']['count']} 笔"
            f"（期望R {_number(default_stats['outOfSample']['expectancyR'], 4)}）"
        )
        sensitivity_text = "；".join(
            f"滑点 {_slippage_label(row['slippage'])} → 期望R "
            f"{_number(row['expectancyR'], 4)} / 平均收益 {_pct(row['meanReturn'])}"
            for row in default_stats["slippageSensitivity"]
        )
        add(f"- 滑点敏感性（{default_variant}）：{sensitivity_text}")
        add()

    add("## 二、参数扫描")
    add()
    scan_rows: list[tuple[str, dict]] = []
    for template_id, item in templates.items():
        for row in item.get("scan") or []:
            scan_rows.append((template_id, row))
    if not scan_rows:
        add("本次未配置参数扫描。")
    else:
        add(
            "扫描方式：一次只改一个参数，其余取模板默认 / 本次覆盖值；"
            "每行只统计事件研究（规则退出取该模板默认移动止盈口径）。"
        )
        add()
        add(
            "| 模板 | 参数 | 取值 | 信号数 | 可入场 | 有效交易 | 胜率 | 期望R | "
            "平均收益 | 5日均值 | 样本判定 |"
        )
        add("|---|---|---|---|---|---|---|---|---|---|---|")
        for template_id, row in scan_rows:
            label = templates[template_id]["label"]
            add(
                f"| {label} | {row['parameter']} | {row['value']} | {row['signalCount']} | "
                f"{row['entries']} | {row['validTrades']} | {_pct(row['winRate'])} | "
                f"{_number(row['expectancyR'], 4)} | {_pct(row['meanReturn'])} | "
                f"{_pct(row['forward5Mean'])} | {row['sampleLabel']} |"
            )
    add()

    add("## 三、组合级回测")
    add()
    add(
        "口径：同一时间窗的信号进入同一份资金，等权仓位（每次开仓按当前权益 ÷ 同时持仓"
        "上限分配），同时持仓上限 "
        f"{assumptions['maxPositions']} 只；满仓后新信号按固定排序丢弃；"
        "收盘判定、次日开盘调仓；持仓收益用后复权价，撮合与费用用不复权开盘价。"
    )
    add()
    for template_id, item in templates.items():
        portfolio = item["portfolio"]
        metrics = portfolio["metrics"]
        add(f"### {item['label']}（{template_id}）")
        add()
        add("| 指标 | 数值 |")
        add("|---|---|")
        add(f"| 年化收益 | {_pct(metrics['annualizedReturn'])} |")
        add(f"| 最大回撤 | {_pct(metrics['maxDrawdown'])} |")
        add(
            f"| 最大回撤持续交易日 | {metrics['maxDrawdownDays'] if metrics['maxDrawdownDays'] is not None else '—'}"
            f"{'（已修复）' if metrics.get('maxDrawdownRecovered') else '（未修复）'} |"
        )
        add(f"| Calmar | {_number(metrics['calmar'], 2)} |")
        add(f"| 月度胜率 | {_pct(metrics['monthlyWinRate'])} |")
        add(f"| 换手率（年化，总成交额÷平均权益） | {_number(metrics['turnover'], 2)} |")
        add(f"| 空仓时间占比 | {_pct(metrics['cashRatio'])} |")
        add(f"| 总收益 | {_pct(metrics['totalReturn'])} |")
        add(f"| 初始资金 / 期末权益 | {_money(metrics['initialCapital'])} / {_money(metrics['finalEquity'])} |")
        add(f"| 成交笔数（已平仓） | {metrics['tradeCount']}；期末未平仓 {metrics.get('openPositionsEnd', 0)} |")
        discarded = portfolio["discarded"]
        portfolio_abandoned = portfolio["abandoned"]
        add(
            f"| 信号处理 | 满仓丢弃 {discarded['full']}；已持有 {discarded['alreadyHeld']}；"
            f"资金不足 {discarded['noCash']}；涨停放弃 {portfolio_abandoned['limitUp']}；"
            f"停牌放弃 {portfolio_abandoned['suspended']}；数据缺失 {portfolio_abandoned['missing']} |"
        )
        add()
        add("**同时持仓数分布**")
        add()
        add("| 同时持仓数 | 天数 | 占比 |")
        add("|---|---|---|")
        for bucket in metrics["holdingsDistribution"]:
            add(
                f"| {bucket['positions']} | {bucket['days']} | {_pct(bucket['ratio'])} |"
            )
        add()
        add("**组合级滑点敏感性**")
        add()
        add("| 滑点 | 年化收益 | 最大回撤 | Calmar | 总收益 | 成交笔数 |")
        add("|---|---|---|---|---|---|")
        for row in portfolio["slippageSensitivity"]:
            add(
                f"| {_slippage_label(row['slippage'])} | {_pct(row['annualizedReturn'])} | "
                f"{_pct(row['maxDrawdown'])} | {_number(row['calmar'], 2)} | "
                f"{_pct(row['totalReturn'])} | {row['tradeCount']} |"
            )
        add()

    add("## 四、通过判定")
    add()
    add(
        "通过验证须三条同时满足：① 有效交易 ≥ 100 笔且覆盖 ≥ 3 个自然年；"
        "② 样本外（后 20%）规则退出期望 R > 0；③ 组合级年化收益高于等权全市场基准。"
    )
    add()
    add(
        "| 模板 | 有效交易 | 覆盖自然年 | 样本外期望R | 组合年化 | 基准年化 | 结论 |"
    )
    add("|---|---|---|---|---|---|---|")
    for template_id, item in templates.items():
        verdict = item["verdict"]
        checks = verdict["checks"]
        add(
            f"| {item['label']}（{template_id}） | {checks['sample']['validTrades']} | "
            f"{checks['sample']['years']} | "
            f"{_number(checks['expectancy']['outOfSampleExpectancyR'], 4)} | "
            f"{_pct(checks['benchmark']['portfolioAnnualized'])} | "
            f"{_pct(checks['benchmark']['benchmarkAnnualized'])} | "
            f"{verdict['label']} |"
        )
    add()
    add(
        "说明：年化按 252 个交易日折算；最大回撤持续交易日为回撤峰值日到权益修复"
        "（或区间结束）的交易日数；月度胜率为月末权益环比上涨的月份占比；"
        "空仓时间占比为收盘无持仓的交易日占比。"
    )
    add()
    return "\n".join(lines) + "\n"


def render_grid_report(result: dict) -> str:
    """网格计划离线回测报告（12 号票）：沿用波段报告表头，正文为档位、破网对比与扫描。"""
    sample = result["sample"]
    benchmark = result["benchmark"]
    assumptions = result["assumptions"]
    stocks = result["stocks"]
    lines: list[str] = []

    def add(text: str = "") -> None:
        lines.append(text)

    add(f"# 网格计划离线回测报告（{result['topic']}）")
    add()
    add(f"- 生成日期：{result['generatedOn']}")
    add(f"- 数据截至日：{result['dataAsOf']}")
    range_note = (
        f"{sample['start']} ~ {sample['end']}（{sample['tradingDays']} 个交易日；"
        f"主统计区间 {sample['mainStart']} 起，1990–2009 仅作参照、不进结论；"
        "网格模拟自建仓日起算"
    )
    if sample.get("referenceExcluded"):
        range_note += "；本次传入开始日早于 2010-01-01，已按主统计区间截断"
    range_note += "）"
    add(f"- 样本区间：{range_note}")
    add(
        "- 样本外划分：前 80% 调参截至 "
        f"{sample['inSampleEnd'] or '—'}；后 20% 样本外自 "
        f"{sample['outOfSampleStart'] or '—'} 起（定稿以样本外为准）"
    )
    add(
        "- 费用口径："
        f"买入佣金 {COMMISSION_RATE * 100:.4f}%（全佣，无最低佣金、无过户费、无印花税）；"
        f"卖出佣金 {COMMISSION_RATE * 100:.4f}% + 印花税 {STAMP_DUTY_RATE * 100:.4f}%"
        f"（全佣，无最低佣金、无过户费；卖出合计 {SELL_FEE_RATE * 100:.4f}%）；"
        f"滑点默认单边 {assumptions['defaultSlippage'] * 100:g}%"
    )
    add(
        "- 滑点敏感性："
        + " / ".join(_slippage_label(value) for value in SLIPPAGE_SENSITIVITY)
    )
    add(
        "- 成交口径：T 日收盘按网格规则判定、T+1 开盘成交；涨停买不进放弃信号"
        "（不顺延、不追高）；跌停卖不出或停牌（tradestatus = 0）顺延到下一个可成交日开盘；"
        "判定用后复权序列，撮合与费用用后复权开盘价、持仓估值用后复权收盘价；"
        "除权日不剔除；不模拟盘中；每档按 100 股整手与计划资金等分口径模拟"
    )
    add(
        "- 涨跌停判定：主板 10% / 创业板与科创板 20% / 北交所 30% / ST 5%，"
        f"留 {assumptions['limitTolerance']:g}pp 容差；无涨跌幅限制的新股交易日不判触板"
    )
    add(
        "- 网格口径：上沿 / 下沿取建仓日近 "
        f"{assumptions['rangeWindow']} 交易日最高 / 最低价；格距 = "
        f"{assumptions['atrMultiplier']:g} × ATR(14)，格数限 "
        f"{assumptions['gridMinLevels']}–{assumptions['gridMaxLevels']} 格；"
        f"计划资金 {_money(assumptions['planCapital'])} 等分，每档股数向下取整到 "
        f"{assumptions['lotSize']} 股；ATR% 下限 {assumptions['minAtrPct']:g}%；"
        "空仓起步、首次触档买入、逐格配对卖出、卖出后档位回待买、满格只留卖出、"
        "收盘突破上沿清空并结束"
    )
    add(
        "- 破网变体：破下沿只停止加仓（stop_add）/ 停止加仓再跌 "
        f"{assumptions['breakoutDropPct']:g}% 清仓（stop_and_clear）/ "
        "破下沿清仓止损（clear_on_break）；三种变体在相同建仓日、相同档位与相同资金下对比"
    )
    add(
        "- 基准：同一 Parquet 硬过滤后股票池等权，按日后复权收益链式累乘（不做沪深 300）；"
        f"样本区间收益 {_pct(benchmark['sampleReturn'])}，"
        f"最大回撤 {_pct(benchmark['maxDrawdown'])}，"
        f"含 ≥{benchmark['threshold'] * 100:g}% 下跌期：{'是' if benchmark['hasDrawdown'] else '否'}"
    )
    threshold_parts = []
    for code, item in stocks.items():
        threshold = item["threshold"]
        verdict = item.get("verdict")
        verdict_text = f"；通过判定 {verdict['label']}" if verdict else ""
        threshold_parts.append(
            f"{code} 推荐变体有效交易 {threshold['validTrades']} 笔 → {threshold['label']}"
            f"{verdict_text}"
        )
    add(
        f"- 样本数与门槛判定：有效交易 ≥ {MIN_VALID_TRADES} 笔可下结论；"
        f"{PRELIMINARY_MIN_TRADES}–{MIN_VALID_TRADES - 1} 笔初步观察；"
        f"< {PRELIMINARY_MIN_TRADES} 笔不展示胜率（网格单标的变体对比为便于比较仍列出胜率，"
        "样本判定列仅作门槛标注）。"
        + ("；".join(threshold_parts) if threshold_parts else "—")
    )
    add(
        "- 数据边界：退市股在库，按「当时库内可交易全体」选股；停牌行不进窗口；"
        "前向窗口跨退市或停牌不全的样本按持有期缺失剔除，不补数、不前向填充；"
        f"本机行情库止于 {result['dataAsOf']}"
    )
    add("- 边界提示：本报告仅用于规则统计校准，不构成投资建议。")
    add()

    add("## 一、网格档位与参数")
    add()
    for code, item in stocks.items():
        add(f"### {code}")
        add()
        setup = item["setup"]
        add(f"- 状态：{item['status']}")
        if item["status"] != "ok":
            add(f"- 建仓拒绝原因：{item['rejectionReason']}")
        add(f"- 参数：{_params_text(item['params'])}")
        if setup.get("upper") is not None:
            add(
                f"- 建仓日：{setup['setupDate']}；上沿：{setup['upper']}；下沿：{setup['lower']}；"
                f"ATR(14)：{setup['atr']}（ATR%/收盘 {setup['atrPct']}%）；"
                f"格距：{setup['step']}；格数：{setup['levelCount']}；"
                f"计划资金：{_money(setup['planCapital'])}；每格预算：{_money(setup['perLevelBudget'])}"
            )
        else:
            add(f"- 建仓日：{setup['setupDate']}；计划资金：{_money(setup['planCapital'])}")
        if setup.get("firstBuyLevel") is not None:
            add(
                f"- 首个买入档：第 {setup['firstBuyLevel']} 档 "
                f"（{setup['firstBuyPrice']}）；空仓起步，首次触档次日开盘买入"
            )
        levels = setup.get("levels") or []
        if levels:
            add()
            add("| 档位 | 档位价 | 每档股数 | 配对卖出档价 |")
            add("|---|---|---|---|")
            for level in levels:
                add(
                    f"| {level['level']} | {level['price']} | {level['shares']} | "
                    f"{level['targetPrice']} |"
                )
        add()

    add("## 二、破网变体对比")
    add()
    terminal_labels = {
        "completed": "上沿清空结束",
        "breakout": "破网清仓结束",
        "open": "持有至区间末",
        "rejected": "建仓条件不满足",
    }
    for code, item in stocks.items():
        add(f"### {code}")
        add()
        comparison = item["comparison"]
        add(
            "| 破网变体 | 状态 | 总收益 | 年化收益 | 基准年化 | 最大回撤 | 最大回撤持续交易日 | "
            "胜率 | 交易次数 | 平均资金占用 | 最大资金占用 | 期末权益 | 终态 |"
        )
        add("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for row in comparison:
            add(
                f"| {row['label']}（{row['variant']}） | {row['status']} | "
                f"{_pct(row['totalReturn'])} | {_pct(row['annualizedReturn'])} | "
                f"{_pct(row['benchmarkAnnualized'])} | {_pct(row['maxDrawdown'])} | "
                f"{row['maxDrawdownDays'] if row['maxDrawdownDays'] is not None else '—'} | "
                f"{_pct(row['winRate'])} | {row['tradeCount']} | "
                f"{_pct(row['averageCapitalOccupation'])} | "
                f"{_pct(row['maxCapitalOccupation'])} | {_money(row['finalEquity'])} | "
                f"{terminal_labels.get(row['terminalReason'], row['terminalReason'])} |"
            )
        add()
        recommended = item.get("recommended")
        if recommended is None:
            add("- 推荐默认变体：未给出（建仓条件不满足）")
        else:
            add(
                f"- 推荐默认变体：{recommended['label']}（{recommended['variant']}）"
            )
            add(f"- 推荐理由：{recommended['rationale']}")
        add()

    add("## 三、网格参数扫描")
    add()
    scan_rows: list[tuple[str, dict]] = []
    for code, item in stocks.items():
        for row in item.get("scan") or []:
            scan_rows.append((code, row))
    if not scan_rows:
        add("本次未配置参数扫描。")
    else:
        add(
            "扫描方式：一次只改一个参数，其余取本次基准参数；"
            "建仓日与基准一致（自动选择建仓日时按该参数重新选最近可用建仓日）；"
            "每行使用基准推荐变体统计同口径指标。"
        )
        add()
        add(
            "| 代码 | 参数 | 取值 | 建仓日 | 格数 | ATR% | 状态 | 总收益 | 年化收益 | "
            "最大回撤 | 胜率 | 交易次数 | 平均资金占用 | 样本判定 |"
        )
        add("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for code, row in scan_rows:
            add(
                f"| {code} | {row['parameter']} | {row['value']} | {row['setupDate'] or '—'} | "
                f"{row['levelCount'] if row['levelCount'] is not None else '—'} | "
                f"{row['atrPct'] if row['atrPct'] is not None else '—'} | {row['status']} | "
                f"{_pct(row['totalReturn'])} | {_pct(row['annualizedReturn'])} | "
                f"{_pct(row['maxDrawdown'])} | {_pct(row['winRate'])} | "
                f"{row['tradeCount']} | {_pct(row['averageCapitalOccupation'])} | "
                f"{row['sampleLabel']} |"
            )
    add()

    add("## 四、滑点敏感性")
    add()
    add("按基准推荐变体重跑 0 / 0.05% / 0.1% 单边滑点，其他口径不变。")
    add()
    for code, item in stocks.items():
        add(f"### {code}")
        add()
        sensitivity = item.get("slippageSensitivity") or []
        if not sensitivity:
            add("建仓条件不满足，无滑点敏感性结果。")
            add()
            continue
        add("| 滑点 | 总收益 | 年化收益 | 最大回撤 | 胜率 | 交易次数 |")
        add("|---|---|---|---|---|---|")
        for row in sensitivity:
            add(
                f"| {_slippage_label(row['slippage'])} | {_pct(row['totalReturn'])} | "
                f"{_pct(row['annualizedReturn'])} | {_pct(row['maxDrawdown'])} | "
                f"{_pct(row['winRate'])} | {row['tradeCount']} |"
            )
        add()

    add(
        "说明：年化按 252 个交易日折算；最大回撤持续交易日为回撤峰值日到权益修复"
        "（或区间结束）的交易日数；胜率为已平配对交易中盈利笔数占比；"
        "资金占用为收盘持仓市值 ÷ 计划资金；配对卖出为 L_i 买入后到 L_{i+1} 卖出，"
        "最后一档与上沿清空持仓。"
    )
    add()
    return "\n".join(lines) + "\n"


def write_report(report_dir: str | Path, report_date: str, topic: str, content: str) -> Path:
    """写入新的报告文件；同名已存在时递增后缀，不覆盖旧报告。"""
    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    safe_topic = re.sub(r"[^\w\-]+", "-", topic, flags=re.UNICODE).strip("-") or "backtest"
    base = f"{report_date}-{safe_topic}"
    index = 1
    while True:
        name = f"{base}.md" if index == 1 else f"{base}-{index}.md"
        candidate = directory / name
        try:
            with candidate.open("x", encoding="utf-8") as handle:
                handle.write(content)
            return candidate
        except FileExistsError:
            index += 1
