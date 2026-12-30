# -*- coding: utf-8 -*-
"""年度 Parquet `back_factor` 对齐重算命令：

    python -m app.realign_back_factor --parquet-dir <行情目录> [--years 2015-2020] [--backup-dir <备份根目录>] [--apply]

默认 **dry-run**：只打印对账报告，不创建备份、不写任何文件。
显式 `--apply` 才先整年备份到备份根目录下的时间戳子目录并逐文件核对 SHA-256，
再用临时文件 + 原子替换写盘，写后重读校验不变量。
备份根目录缺省为行情目录同级的 `<行情目录名>_backup`。
写盘完成后刷新代码映射的回调在服务函数 `realign_back_factors(..., after_apply=...)` 预留。
"""
from __future__ import annotations

import argparse
from pathlib import Path

from app.services.factor_realign import (
    RealignError,
    format_report,
    parse_years,
    realign_back_factors,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="按 preclose 收益链对齐重算年度 Parquet 的 back_factor（默认 dry-run）"
    )
    parser.add_argument("--parquet-dir", required=True, help="年度 Parquet 所在目录（<年份>.parquet）")
    parser.add_argument("--years", help="年份范围，如 2015-2020 或 2020,2022；缺省处理全部年份")
    parser.add_argument(
        "--backup-dir",
        help="备份根目录；缺省为行情目录同级的 <目录名>_backup",
    )
    parser.add_argument("--apply", action="store_true", help="确认写盘：先备份并核对哈希，再原子替换")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = realign_back_factors(
            Path(args.parquet_dir),
            years=parse_years(args.years),
            backup_dir=Path(args.backup_dir) if args.backup_dir else None,
            apply=args.apply,
        )
    except (RealignError, ValueError, OSError) as exc:
        print(f"失败：{exc}")
        return 1
    print(format_report(report))
    return 1 if report.alias_refresh_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
