# -*- coding: utf-8 -*-
"""10 号票 · 证据脚本 4：导入失败（缺表）与覆盖数下降各留一份实测记录。

1. 缺表：把真实工作簿删掉「个股归属」表 → CLI 导入，断言拒绝（E1），保留失败审计；
2. 覆盖数下降：先导真实工作簿，再导一份只留约一半个股行的裁剪工作簿 →
   CLI 输出里出现 W4 警告，快照仍替换，审计里的 coverage 从 5216 降到裁剪值。

    .venv\\Scripts\\python.exe ..\\..\\.scratch\\industry\\e2e\\step4_failures.py
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[3] / "quant" / "backend"
REPO = Path(__file__).resolve().parents[3]
WORKBOOK = REPO / "docs" / "data" / "申万行业分类2021.xlsx"
MARKET_DIR = Path(r"G:\各种资料\量化数据\data\market")
PY = BACKEND / ".venv" / "Scripts" / "python.exe"

sys.path.insert(0, str(BACKEND))


def run_cli(meta_dir: Path, workbook: Path) -> dict:
    env = dict(os.environ)
    env.update(
        QUANT_META_DIR=str(meta_dir),
        QUANT_PARQUET_DIR=str(MARKET_DIR),
        QUANT_RAW_DIR=str(MARKET_DIR.parent / "raw"),
    )
    proc = subprocess.run(
        [str(PY), "-m", "app.import_industry", str(workbook), "-y"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return {"returncode": proc.returncode, "stdout": proc.stdout.strip(), "stderr": proc.stderr.strip()}


def last_audit(meta_dir: Path) -> dict | None:
    conn = sqlite3.connect(meta_dir / "meta.db")
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT imported_at, source, file_name, result, coverage, file_rows, detail"
            " FROM industry_import ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def stock_count(meta_dir: Path) -> int:
    conn = sqlite3.connect(meta_dir / "meta.db")
    try:
        return conn.execute("SELECT COUNT(*) FROM stock_industry").fetchone()[0]
    finally:
        conn.close()


def make_truncated_workbook(target: Path) -> None:
    from openpyxl import load_workbook

    wb = load_workbook(WORKBOOK, read_only=True)
    out = target
    keep_rows = 4500
    for title in wb.sheetnames:
        src = wb[title]
        rows = list(src.iter_rows(values_only=True))
        if title != "个股归属":
            continue
    # 重建一份：只写表头 + 前 keep_rows 行（缺表场景另做）
    from openpyxl import Workbook

    new = Workbook()
    for title, header_needed in (
        ("一级行业", None),
        ("二级行业", None),
        ("三级行业", None),
        ("个股归属", None),
    ):
        src = wb[title]
        rows = list(src.iter_rows(values_only=True))
        if title == "个股归属":
            rows = rows[: keep_rows + 1]
        sheet = new.create_sheet(title)
        for row in rows:
            sheet.append(list(row))
    del new["Sheet"]
    new.save(out)


def make_missing_sheet_workbook(target: Path) -> None:
    from openpyxl import load_workbook

    wb = load_workbook(WORKBOOK, read_only=True)
    new_name = {"一级行业", "二级行业", "三级行业"}  # 刻意丢掉「个股归属」
    out = type(wb)()
    for title in wb.sheetnames:
        if title not in new_name:
            continue
        sheet = out.create_sheet(title)
        for row in wb[title].iter_rows(values_only=True):
            sheet.append(list(row))
    out.save(target)


def main() -> None:
    root = Path(tempfile.mkdtemp(prefix="quant-e2e-fail-"))
    missing_wb = root / "缺个股归属表.xlsx"
    truncated_wb = root / "覆盖数下降.xlsx"
    make_missing_sheet_workbook(missing_wb)
    make_truncated_workbook(truncated_wb)

    # 场景 1：缺表 → E1 拒绝，失败审计落库
    fail_dir = root / "fail" / "meta"
    fail_dir.mkdir(parents=True)
    cli_fail = run_cli(fail_dir, missing_wb)
    audit_fail = last_audit(fail_dir)

    # 场景 2：先导全量，再导裁剪版 → W4 警告 + 快照替换
    drop_dir = root / "drop" / "meta"
    drop_dir.mkdir(parents=True)
    cli_full = run_cli(drop_dir, WORKBOOK)
    cli_drop = run_cli(drop_dir, truncated_wb)
    audit_full = last_audit(drop_dir)
    audit_drop = last_audit(drop_dir)
    stocks_after = stock_count(drop_dir)

    result = {
        "missingSheet": {
            "returncode": cli_fail["returncode"],
            "stdout": cli_fail["stdout"],
            "stderr": cli_fail["stderr"],
            "audit": audit_fail,
        },
        "coverageDrop": {
            "full": {"returncode": cli_full["returncode"], "stdout": cli_full["stdout"]},
            "truncated": {"returncode": cli_drop["returncode"], "stdout": cli_drop["stdout"]},
            "auditFull": audit_full,
            "auditTruncated": audit_drop,
            "stockRowsAfter": stocks_after,
        },
    }
    assert cli_fail["returncode"] != 0 and "[E1]" in cli_fail["stdout"], cli_fail
    assert audit_fail and audit_fail["result"] == "failed", audit_fail
    assert "W4" in cli_drop["stdout"], cli_drop
    assert stocks_after == 4500, stocks_after
    print(json.dumps(result, ensure_ascii=False, indent=2))
    shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
