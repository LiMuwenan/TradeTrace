# -*- coding: utf-8 -*-
"""网格计划离线回测命令（12 号票）：

    python -m app.backtest_grid --code sh.600000 [--setup-date YYYY-MM-DD]
                                [--start 2010-01-01] [--end YYYY-MM-DD]
                                [--plan-capital 100000] [--slippage 0.0005]
                                [--atr-multiplier 0.25] [--min-atr-pct 1.5]
                                [--breakout-drop-pct 5.0] [--breakout-variant stop_add]
                                [--no-scan]
                                [--report-dir DIR] [--report-date YYYY-MM-DD]
                                [--topic grid-backtest]

只读 Parquet 行情，不落数据库表、不访问网络；每次运行生成一份新的带日期
Markdown 报告到 `quant/docs/backtest/`（不覆盖旧报告）。
"""
from __future__ import annotations

import argparse

from app.config import load_settings
from app.services.backtest import (
    BacktestError,
    DEFAULT_GRID_TOPIC,
    DEFAULT_PLAN_CAPITAL,
    DEFAULT_SLIPPAGE,
    MAIN_START_DATE,
    run_grid_backtest,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="网格交易计划离线回测与破网变体对比")
    parser.add_argument(
        "--code",
        action="append",
        dest="codes",
        help="标的代码（可多次传入，如 sh.600000）；默认回测行情库内全部标的",
    )
    parser.add_argument("--setup-date", default=None, help="建仓日 YYYY-MM-DD，默认自动选首个可用建仓日")
    parser.add_argument("--start", default=MAIN_START_DATE, help="样本开始日，默认 2010-01-01")
    parser.add_argument("--end", default=None, help="样本结束日，默认取行情库最新交易日")
    parser.add_argument(
        "--plan-capital",
        type=float,
        default=DEFAULT_PLAN_CAPITAL,
        help="网格计划资金（元），默认 100000",
    )
    parser.add_argument(
        "--slippage",
        type=float,
        default=DEFAULT_SLIPPAGE,
        help="单边滑点小数，默认 0.0005（0.05%%）",
    )
    parser.add_argument("--atr-multiplier", type=float, default=None, help="格距系数 k（ATR 倍数）")
    parser.add_argument("--min-atr-pct", type=float, default=None, help="ATR(14)/收盘价 下限（%%）")
    parser.add_argument(
        "--breakout-drop-pct",
        type=float,
        default=None,
        help="停止加仓后再跌 X%% 清仓的 X（默认 5）",
    )
    parser.add_argument(
        "--breakout-variant",
        default=None,
        choices=["stop_add", "stop_and_clear", "clear_on_break"],
        help="写入参数的默认破网变体（默认 stop_add，回测对比结论由推荐项给出）",
    )
    parser.add_argument("--range-window", type=int, default=None, help="上下沿统计窗口，默认 60")
    parser.add_argument("--no-scan", action="store_true", help="不跑默认参数扫描")
    parser.add_argument("--report-dir", default=None, help="报告目录，默认 quant/docs/backtest")
    parser.add_argument("--report-date", default=None, help="报告文件名日期 YYYY-MM-DD，默认今天")
    parser.add_argument("--topic", default=DEFAULT_GRID_TOPIC, help="报告主题（文件名一部分）")
    args = parser.parse_args(argv)

    params: dict = {}
    if args.atr_multiplier is not None:
        params["atrMultiplier"] = args.atr_multiplier
    if args.min_atr_pct is not None:
        params["minAtrPct"] = args.min_atr_pct
    if args.breakout_drop_pct is not None:
        params["breakoutDropPct"] = args.breakout_drop_pct
    if args.breakout_variant is not None:
        params["breakoutVariant"] = args.breakout_variant
    if args.range_window is not None:
        params["rangeWindow"] = args.range_window

    settings = load_settings()
    try:
        result = run_grid_backtest(
            settings,
            codes=args.codes,
            setup_date=args.setup_date,
            start_date=args.start,
            end_date=args.end,
            params=params or None,
            plan_capital=args.plan_capital,
            scan={} if args.no_scan else None,
            slippage=args.slippage,
            report_dir=args.report_dir,
            report_date=args.report_date,
            topic=args.topic,
        )
    except BacktestError as exc:
        print(f"回测失败：{exc}")
        return 1

    print(f"数据截至日：{result['dataAsOf']}；报告：{result['reportPath']}")
    for code, item in result["stocks"].items():
        setup = item["setup"]
        recommended = item.get("recommended")
        print(
            f"{code}：状态 {item['status']}；建仓日 {setup['setupDate']}；"
            f"上沿 {setup.get('upper')} / 下沿 {setup.get('lower')}；"
            f"格数 {setup.get('levelCount')}；"
            f"推荐 {recommended['variant'] if recommended else '—'}"
        )
        if item["status"] != "ok":
            print(f"  原因：{item['rejectionReason']}")
        for row in item["comparison"]:
            print(
                f"  {row['variant']}（{row['label']}）：总收益 {row['totalReturn']}，"
                f"最大回撤 {row['maxDrawdown']}，胜率 {row['winRate']}，"
                f"交易 {row['tradeCount']} 次，平均资金占用 {row['averageCapitalOccupation']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
