# -*- coding: utf-8 -*-
"""年度 Parquet `back_factor` 对齐重算命令：

    python -m app.realign_back_factor --parquet-dir <行情目录> [--years 2015-2020] [--backup-dir <备份根目录>] [--meta-dir <meta.db 所在目录>] [--apply]

默认 **dry-run**：只打印对账报告，不创建备份、不写任何文件。
显式 `--apply` 才先整年备份到备份根目录下的时间戳子目录并逐文件核对 SHA-256，
再用临时文件 + 原子替换写盘，写后重读校验不变量（恒等式按相对误差 ≤ 1e-9 判定）。
备份根目录缺省为行情目录同级的 `<行情目录名>_backup`。
`--apply` 同时给出 `--meta-dir` 时，写盘校验通过后自动刷新该目录 `meta.db` 的
`code_alias`（manual 4 对 + 自动识别簇）；不给则不动 `meta.db`。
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
from app.storage.code_alias import refresh_code_aliases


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
    parser.add_argument(
        "--meta-dir",
        help="meta.db 所在目录；仅与 --apply 同用时生效，写盘校验通过后刷新 code_alias",
    )
    parser.add_argument("--apply", action="store_true", help="确认写盘：先备份并核对哈希，再原子替换")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    parquet_dir = Path(args.parquet_dir)
    refresh_meta = Path(args.meta_dir) if args.apply and args.meta_dir else None
    messages: list[str] = []

    def after_apply() -> None:
        assert refresh_meta is not None
        result = refresh_code_aliases(refresh_meta, parquet_dir)
        messages.append(
            f"代码映射已刷新：manual {result.manual_rows} 行 / auto {result.auto_rows} 行 / "
            f"簇 {result.clusters} 个"
        )

    try:
        report = realign_back_factors(
            parquet_dir,
            years=parse_years(args.years),
            backup_dir=Path(args.backup_dir) if args.backup_dir else None,
            apply=args.apply,
            after_apply=after_apply if refresh_meta is not None else None,
        )
    except (RealignError, ValueError, OSError) as exc:
        print(f"失败：{exc}")
        return 1
    print(format_report(report))
    for message in messages:
        print(message)
    return 1 if report.alias_refresh_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
