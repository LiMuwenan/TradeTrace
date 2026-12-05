# -*- coding: utf-8 -*-
"""10 号票 · 证据脚本 2：跨页口径一致性（温度页 / 筛选 / 日报）。

步骤：
1. 复制真实 meta.db 到 `quant/data/e2e-acceptance/meta`，用真实工作簿导入行业快照；
2. 温度页一级全景取样本最多的行业，二级页核对父行与子行样本加总；
3. 生成当日日报，核对行业段的涨幅与上涨家数与温度页逐字相等；
4. 用 DuckDB 独立重算「行业内 PE 百分位」，与筛选结果条目比对。

    .venv\\Scripts\\python.exe ..\\..\\.scratch\\industry\\e2e\\step2_consistency.py
"""
from __future__ import annotations

import bisect
import json
import shutil
import sqlite3
import sys
from dataclasses import replace
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[3] / "quant" / "backend"
REPO = Path(__file__).resolve().parents[3]
WORKBOOK = REPO / "docs" / "data" / "申万行业分类2021.xlsx"
MARKET_DIR = Path(r"G:\各种资料\量化数据\data\market")
SITE = REPO / "quant" / "data" / "e2e-acceptance" / "meta"
PY = BACKEND / ".venv" / "Scripts" / "python.exe"

sys.path.insert(0, str(BACKEND))


def prepare_site() -> None:
    shutil.rmtree(SITE, ignore_errors=True)
    SITE.mkdir(parents=True)
    shutil.copy2(REPO / "quant" / "data" / "meta" / "meta.db", SITE / "meta.db")
    # 验收用的工作副本：清掉旧日报（历史快照早于行业段上线，generate 会原样保留已投递的旧文）
    conn = sqlite3.connect(SITE / "meta.db")
    try:
        conn.execute("DELETE FROM daily_report")
        conn.commit()
    finally:
        conn.close()


def members_of_sw1(sw1: str) -> list[str]:
    conn = sqlite3.connect(SITE / "meta.db")
    try:
        rows = conn.execute(
            "SELECT s.code FROM stock_industry s"
            " JOIN industry_node n3 ON s.sw3_code = n3.code"
            " JOIN industry_node n2 ON n3.parent_code = n2.code"
            " WHERE n2.parent_code = ?",
            (sw1,),
        ).fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows]


def independent_percentiles(codes: list[str], day: str) -> dict[str, dict]:
    """不经过 app 代码，直接读 Parquet 重算 PE 百分位。"""
    import duckdb

    conn = duckdb.connect()
    try:
        placeholders = ", ".join("?" * len(codes))
        rows = conn.execute(
            f"SELECT code, peTTM FROM read_parquet('{MARKET_DIR.as_posix()}/2026.parquet')"
            f" WHERE date = ? AND tradestatus = 1 AND code IN ({placeholders})",
            [day, *codes],
        ).fetchall()
    finally:
        conn.close()
    sample = sorted(float(pe) for code, pe in rows if pe is not None and float(pe) > 0)
    out: dict[str, dict] = {}
    if len(sample) < 20:
        return out
    for code, pe in rows:
        if pe is None or float(pe) <= 0:
            continue
        position = bisect.bisect_left(sample, float(pe))
        out[code] = {
            "pe": float(pe),
            "percentile": round(position / (len(sample) - 1) * 100),
            "sample": len(sample),
        }
    return out


def main() -> None:
    from fastapi.testclient import TestClient

    from app.config import load_settings
    from app.factory import create_app
    from app.services.industry_import import import_industry
    from app.storage.parquet_store import ParquetStore

    prepare_site()
    base = load_settings()
    settings = replace(
        base,
        meta_dir=SITE,
        parquet_dir=MARKET_DIR,
        industry_file=WORKBOOK,
        schedule_enabled=False,
    )
    imported = import_industry(
        settings, "web", dry_run=False, file_bytes=WORKBOOK.read_bytes(), file_name=WORKBOOK.name
    )
    assert imported.ok, imported.errors

    store = ParquetStore(MARKET_DIR)
    day = store.latest_date()
    app = create_app(settings)
    with TestClient(app) as client:
        heat = client.get("/api/v1/industries").json()["data"]
        screen = client.get(
            "/api/v1/screenings/value", params={"scope": "industry", "pct": 30}
        ).json()["data"]
        generated = client.post("/api/v1/reports/generate", json={"date": day}).json()["data"]
        report = client.get(f"/api/v1/reports/{day}").json()["data"]
        content = report["report"]
        moves = content.get("industryMoves") or {}

        # 温度页有涨幅、筛选有结果、日报前十也上榜的行业，三处才能对上同一行数
        by_industry: dict[str, list[dict]] = {}
        for row in screen["items"]:
            if row["industry"]:
                by_industry.setdefault(row["industry"]["code"], []).append(row)
        heat_by_code = {item["code"]: item for item in heat["items"]}
        move_codes = {m["code"] for m in moves.get("items", [])}
        candidates = [
            code
            for code, rows in by_industry.items()
            if code in heat_by_code
            and code in move_codes
            and heat_by_code[code]["pct"]["d1"] is not None
        ]
        assert candidates, "没有同时出现在温度页、筛选与日报前十里的行业"
        target_code = max(candidates, key=lambda code: (len(by_industry[code]), code))
        target = heat_by_code[target_code]
        hit_rows = by_industry[target_code]
        move = next((m for m in moves.get("items", []) if m["code"] == target["code"]), None)

        detail = client.get(f"/api/v1/industries/{target['code']}").json()["data"]
        child_sample_sum = sum(i["sampleCount"] for i in detail["items"])

    members = set(members_of_sw1(target["code"]))
    independent = independent_percentiles(sorted(members), day)

    mismatches = [
        {
            "code": row["code"],
            "api": row.get("pePercentile"),
            "independent": independent.get(row["code"], {}).get("percentile"),
        }
        for row in hit_rows
        if row.get("pePercentile") != independent.get(row["code"], {}).get("percentile")
    ]

    result = {
        "tradeDate": day,
        "import": {
            "ok": imported.ok,
            "coverage": imported.preview.coverage,
            "written": imported.preview.written_rows,
            "warning_count": len(imported.preview.warnings),
        },
        "industry": target,
        "detail": {
            "parentEqualsHeatRow": detail["industry"] == target,
            "parent": detail["industry"],
            "childCount": len(detail["items"]),
            "childSampleSum": child_sample_sum,
        },
        "report": {
            "generatedOk": bool(generated),
            "keptExisting": generated.get("kept"),
            "movesCount": len(moves.get("items", [])),
            "movesUnavailable": moves.get("unavailable"),
            "reason": moves.get("reason"),
            "move": move,
            "pctEqual": move is not None and move["pct"] == target["pct"]["d1"],
            "upCountEqual": move is not None and move["upCount"] == target["upCount"],
        },
        "screening": {
            "preset": "value",
            "scope": "industry",
            "pct": 30,
            "returned": len(screen["items"]),
            "industryMembersReturned": len(hit_rows),
            "industryFieldEqual": bool(hit_rows)
            and all(r["industry"] == {"code": target["code"], "name": target["name"]} for r in hit_rows),
            "sampleRows": [
                {
                    "code": r["code"],
                    "industry": r["industry"],
                    "pePercentile": r.get("pePercentile"),
                    "independent": independent.get(r["code"], {}).get("percentile"),
                }
                for r in hit_rows[:3]
            ],
            "percentileMismatches": mismatches,
        },
        "allConsistent": (
            detail["industry"] == target
            and child_sample_sum == target["sampleCount"]
            and move is not None
            and move["pct"] == target["pct"]["d1"]
            and move["upCount"] == target["upCount"]
            and bool(hit_rows)
            and not mismatches
        ),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
