# -*- coding: utf-8 -*-
"""10 号票 · 证据脚本 1：真实工作簿双通道导入并比对快照。

CLI 与 Web 上传各导入到独立 meta 目录（parquet 只读指向真实行情），
逐行比对 industry_node / stock_industry，并记录覆盖数。

    .venv\\Scripts\\python.exe ..\\..\\.scratch\\industry\\e2e\\step1_import.py
"""
from __future__ import annotations

import hashlib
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
PY = BACKEND / ".venv" / "Scripts" / "python.exe"
MARKET_DIR = Path(r"G:\各种资料\量化数据\data\market")

sys.path.insert(0, str(BACKEND))


def snapshot_rows(meta_dir: Path) -> dict:
    conn = sqlite3.connect(meta_dir / "meta.db")
    conn.row_factory = sqlite3.Row
    try:
        nodes = [
            dict(r)
            for r in conn.execute(
                "SELECT code, level, name, parent_code, index_code FROM industry_node"
                " ORDER BY code"
            )
        ]
        stocks = [
            dict(r) for r in conn.execute("SELECT code, sw3_code FROM stock_industry ORDER BY code")
        ]
        audit = dict(
            conn.execute(
                "SELECT source, result, coverage, written_rows, file_rows, sha256"
                " FROM industry_import ORDER BY id DESC LIMIT 1"
            ).fetchone()
        )
    finally:
        conn.close()
    digest = hashlib.sha256(
        json.dumps([nodes, stocks], ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    return {
        "node_rows": len(nodes),
        "stock_rows": len(stocks),
        "node_levels": {
            lvl: sum(1 for n in nodes if n["level"] == lvl) for lvl in (1, 2, 3)
        },
        "audit": audit,
        "digest": digest,
        "sample_nodes": nodes[:3],
        "sample_stocks": stocks[:3],
    }


def run_cli(meta_dir: Path) -> dict:
    env = dict(os.environ)
    env.update(
        QUANT_META_DIR=str(meta_dir),
        QUANT_PARQUET_DIR=str(MARKET_DIR),
        QUANT_RAW_DIR=str(MARKET_DIR.parent / "raw"),
    )
    proc = subprocess.run(
        [str(PY), "-m", "app.import_industry", str(WORKBOOK), "-y"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return {
        "returncode": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def run_web(meta_dir: Path) -> dict:
    from fastapi.testclient import TestClient

    from dataclasses import replace

    from app.config import load_settings
    from app.factory import create_app

    base = load_settings()
    settings = replace(
        base,
        raw_dir=MARKET_DIR.parent / "raw",
        parquet_dir=MARKET_DIR,
        meta_dir=meta_dir,
        industry_file=WORKBOOK,
        schedule_enabled=False,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        with WORKBOOK.open("rb") as fh:
            preview = client.post(
                "/api/v1/industries/import/preview",
                files={
                    "file": (
                        WORKBOOK.name,
                        fh,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
        with WORKBOOK.open("rb") as fh:
            commit = client.post(
                "/api/v1/industries/import",
                files={
                    "file": (
                        WORKBOOK.name,
                        fh,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
    return {
        "preview_status": preview.status_code,
        "preview": preview.json(),
        "commit_status": commit.status_code,
        "commit": commit.json(),
    }


def main() -> None:
    assert WORKBOOK.is_file(), WORKBOOK
    root = Path(tempfile.mkdtemp(prefix="quant-e2e-import-"))
    cli_dir = root / "cli" / "meta"
    web_dir = root / "web" / "meta"
    cli_dir.mkdir(parents=True)
    web_dir.mkdir(parents=True)

    cli_run = run_cli(cli_dir)
    web_run = run_web(web_dir)

    cli_snap = snapshot_rows(cli_dir)
    web_snap = snapshot_rows(web_dir)
    result = {
        "workbook": str(WORKBOOK),
        "workbook_sha256": hashlib.sha256(WORKBOOK.read_bytes()).hexdigest(),
        "temp_root": str(root),
        "cli": {"run": cli_run, "snapshot": cli_snap},
        "web": web_run,
        "web_snapshot": web_snap,
        "row_identical": cli_snap["digest"] == web_snap["digest"],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
