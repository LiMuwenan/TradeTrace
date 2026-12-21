# -*- coding: utf-8 -*-
"""波段交易计划离线回测命令：

    python -m app.backtest_swing [--start 2010-01-01] [--end YYYY-MM-DD]
                                 [--template trend_breakout ...] [--no-scan]
                                 [--slippage 0.0005] [--max-positions 5]
                                 [--report-dir DIR] [--report-date YYYY-MM-DD]
                                 [--topic swing-backtest]

只读 Parquet 行情，不落数据库表、不访问网络；每次运行生成一份新的带日期
Markdown 报告到 `quant/docs/backtest/`（不覆盖旧报告）。
"""
from __future__ import annotations

import argparse

from app.config import load_settings
from app.services.backtest import (
    BacktestError,
    DEFAULT_SLIPPAGE,
    DEFAULT_TOPIC,
    MAIN_START_DATE,
    run_swing_backtest,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="波段交易计划离线回测与报告")
    parser.add_argument("--start", default=MAIN_START_DATE, help="样本开始日，默认 2010-01-01")
    parser.add_argument("--end", default=None, help="样本结束日，默认取行情库最新交易日")
    parser.add_argument(
        "--template",
        action="append",
        dest="templates",
        help="只跑指定模板（可多次传入），默认三套波段模板全部运行",
    )
    parser.add_argument("--no-scan", action="store_true", help="不跑默认参数扫描")
    parser.add_argument(
        "--slippage",
        type=float,
        default=DEFAULT_SLIPPAGE,
        help="单边滑点小数，默认 0.0005（0.05%%）",
    )
    parser.add_argument("--max-positions", type=int, default=5, help="同时持仓上限，默认 5")
    parser.add_argument("--initial-capital", type=float, default=1_000_000.0, help="初始资金")
    parser.add_argument("--report-dir", default=None, help="报告目录，默认 quant/docs/backtest")
    parser.add_argument("--report-date", default=None, help="报告文件名日期 YYYY-MM-DD，默认今天")
    parser.add_argument("--topic", default=DEFAULT_TOPIC, help="报告主题（文件名一部分）")
    args = parser.parse_args(argv)

    settings = load_settings()
    try:
        result = run_swing_backtest(
            settings,
            templates=args.templates,
            start_date=args.start,
            end_date=args.end,
            scan={} if args.no_scan else None,
            slippage=args.slippage,
            max_positions=args.max_positions,
            initial_capital=args.initial_capital,
            report_dir=args.report_dir,
            report_date=args.report_date,
            topic=args.topic,
        )
    except BacktestError as exc:
        print(f"回测失败：{exc}")
        return 1

    print(f"数据截至日：{result['dataAsOf']}；样本区间：{result['sample']['start']} ~ {result['sample']['end']}")
    for template_id, item in result["templates"].items():
        event = item["eventStudy"]
        metrics = item["portfolio"]["metrics"]
        print(
            f"{item['label']}（{template_id}）：信号 {event['signalCount']}，"
            f"有效交易 {item['threshold']['validTrades']}（{item['threshold']['label']}），"
            f"组合年化 {metrics['annualizedReturn']}，最大回撤 {metrics['maxDrawdown']}，"
            f"结论 {item['verdict']['label']}"
        )
    print(f"报告：{result['reportPath']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
