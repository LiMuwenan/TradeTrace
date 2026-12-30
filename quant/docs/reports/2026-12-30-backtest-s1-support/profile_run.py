# -*- coding: utf-8 -*-
"""性能剖析（非计时口径）：tracemalloc 单次 + cProfile 单次真实回测，定位瓶颈。

运行：cd quant/backend && python ../docs/reports/2026-12-30-backtest-s1-support/profile_run.py
"""
from __future__ import annotations

import cProfile
import io
import json
import pstats
import sys
import time
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "backend"))

from app.config import load_settings  # noqa: E402
from app.services import backtest_service  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent
PAYLOAD = {
    "strategyVersionId": 1,
    "startDate": "2016-01-01",
    "benchmark": "sh.000300",
    "includeGross": True,
}


def main() -> int:
    settings = load_settings()
    backtest_service.set_executor(lambda job: job())  # 同步执行，方便直接测量

    # 1) tracemalloc：Python 层分配峰值（会拖慢运行，只取内存口径）
    tracemalloc.start()
    started = time.perf_counter()
    result = backtest_service.submit_backtest(settings, PAYLOAD)
    wall = time.perf_counter() - started
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    record = backtest_service.get_backtest(settings, result["runId"])

    # 2) cProfile：函数级耗时归因（叠加剖析开销，只取相对占比）
    profiler = cProfile.Profile()
    started = time.perf_counter()
    profiler.enable()
    result2 = backtest_service.submit_backtest(settings, PAYLOAD)
    profiler.disable()
    wall2 = time.perf_counter() - started
    record2 = backtest_service.get_backtest(settings, result2["runId"])

    buffer = io.StringIO()
    stats = pstats.Stats(profiler, stream=buffer).sort_stats("cumulative")
    stats.print_stats(45)
    (OUT_DIR / "profile_cumulative.txt").write_text(buffer.getvalue(), encoding="utf-8")
    buffer = io.StringIO()
    stats.sort_stats("tottime").print_stats(30)
    (OUT_DIR / "profile_tottime.txt").write_text(buffer.getvalue(), encoding="utf-8")

    summary = {
        "tracemallocRun": {
            "runId": result["runId"],
            "status": record["status"],
            "error": record["error"],
            "wallSeconds": round(wall, 3),
            "elapsedMs": record["elapsedMs"],
            "tracemallocPeakBytes": peak,
        },
        "profiledRun": {
            "runId": result2["runId"],
            "status": record2["status"],
            "error": record2["error"],
            "wallSecondsWithCProfile": round(wall2, 3),
            "elapsedMs": record2["elapsedMs"],
        },
    }
    (OUT_DIR / "profile_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0 if record["status"] == "done" and record2["status"] == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
