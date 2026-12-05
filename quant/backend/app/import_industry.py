# -*- coding: utf-8 -*-
"""行业分类导入命令：

    python -m app.import_industry [工作簿] [--dry-run] [--yes]

不传路径时读 config.toml 的 `data.industry_file`（这一步交给导入服务，失败也留审计）。
先解析并预览（新增 / 变更 / 消失、覆盖数变化、警告），确认后才写库；
`--dry-run` 到此为止，`--yes` 跳过确认。
格式见 `docs/specs/2026-12-04-行业导入文件格式.md`。
"""
from __future__ import annotations

import argparse
from pathlib import Path

from app.config import load_settings
from app.services.industry_import import ImportPreview, ImportResult, import_industry

_YES = ("y", "yes", "是")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导入申万行业分类工作簿（整表替换）")
    parser.add_argument("source", nargs="?", help="工作簿路径，默认 config 的 data.industry_file")
    parser.add_argument("--dry-run", action="store_true", help="只预览与校验，不写库")
    parser.add_argument("-y", "--yes", action="store_true", help="跳过确认")
    args = parser.parse_args(argv)

    settings = load_settings()
    path = Path(args.source) if args.source else Path(settings.industry_file)
    print(f"工作簿：{path}")

    # 没传路径时不自己读文件：交给服务按配置读，读不到也会落一条失败审计
    data = None
    if args.source:
        try:
            data = path.read_bytes()
        except OSError as exc:
            print(f"无法读取工作簿：{exc.strerror or exc}")
            print("可用位置参数指定文件（仓库随带的样例在 docs/data/申万行业分类2021.xlsx）")
            return 1
    file_name = path.name if data is not None else None

    def run(dry_run: bool) -> ImportResult:
        return import_industry(
            settings, "cli", dry_run=dry_run, file_bytes=data, file_name=file_name
        )

    preview_run = run(dry_run=True)
    if not preview_run.ok:
        # 预演本身不写审计；失败也是一次尝试，因此再走一遍真实路径把这次尝试落下
        _print_errors(run(dry_run=False))
        return 1
    assert preview_run.preview is not None
    _print_preview(preview_run.preview)

    if args.dry_run:
        print("预演模式：未写库")
        return 0

    if not args.yes and not _confirm():
        print("已取消，未写库")
        return 1

    result = run(dry_run=False)
    if not result.ok:
        _print_errors(result)
        return 1
    print("导入完成，旧快照已被整份替换")
    print(f"审计：{_audit_line(result)}")
    return 0


def _print_preview(preview: ImportPreview) -> None:
    counts = preview.level_counts
    print(
        f"文件行数：{preview.file_rows}；写入 {preview.written_rows} 只个股"
        f"（一级 {counts['sw1']} / 二级 {counts['sw2']} / 三级 {counts['sw3']}）"
    )
    delta = "" if preview.coverage_delta is None else f"，较上次 {preview.coverage_delta:+d}"
    print(f"覆盖数：{preview.coverage}{delta}")
    print(f"差异：新增 {preview.added} / 变更 {preview.changed} / 消失 {preview.removed}")
    if preview.warning_count:
        print(f"警告：{preview.warning_count} 条")
        for issue in preview.warnings:
            print(f"  {issue.render()}")
        if preview.warning_count > len(preview.warnings):
            print(f"  ……另有 {preview.warning_count - len(preview.warnings)} 条，见审计 detail")
    else:
        print("警告：无")


def _print_errors(result: ImportResult) -> None:
    print("导入失败，旧快照保持可读")
    for issue in result.errors:
        print(f"  {issue.render()}")
    hidden = result.error_total - len(result.errors)
    if hidden > 0:
        print(f"  ……另有 {hidden} 条同类问题")


def _audit_line(result: ImportResult) -> str:
    audit = result.audit or {}
    return (
        f"{audit.get('imported_at', '?')} 来源 {audit.get('source', '?')}，"
        f"sha256 {str(audit.get('sha256', ''))[:12]}…，耗时 {audit.get('elapsed_ms', '?')} ms"
    )


def _confirm() -> bool:
    try:
        answer = input("确认导入？将整份替换当前行业分类 [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in _YES


if __name__ == "__main__":
    raise SystemExit(main())
