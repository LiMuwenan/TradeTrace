# -*- coding: utf-8 -*-
"""性能基准驱动：3 次冷启动（每次新进程）+ 1 进程内 3 次暖缓存，汇总写 bench_results.json。

运行：python bench_driver.py（任意目录；结果落本脚本同目录）。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PYTHON = sys.executable


def run_child(script: str, marker: str, env: dict) -> tuple[dict, float]:
    started = time.perf_counter()
    completed = subprocess.run(
        [PYTHON, str(HERE / script)],
        cwd=str(HERE.parents[2] / "backend"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=900,
    )
    wall = time.perf_counter() - started
    if completed.returncode != 0:
        raise SystemExit(f"{script} failed rc={completed.returncode}\n{completed.stdout}\n{completed.stderr}")
    for line in completed.stdout.splitlines():
        if line.startswith(marker):
            return json.loads(line[len(marker):]), wall
    raise SystemExit(f"{script} 输出缺少 {marker}：{completed.stdout}")


def main() -> int:
    import os

    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    cold_runs = []
    for index in range(3):
        payload, total_wall = run_child("bench_cold.py", "RESULT_JSON ", env)
        payload["totalProcessWallSeconds"] = round(total_wall, 3)
        payload["coldIndex"] = index + 1
        cold_runs.append(payload)
        print("cold", index + 1, json.dumps(payload, ensure_ascii=False), flush=True)

    warm_raw, warm_total_wall = run_child("bench_warm.py", "WARM_JSON ", env)
    warm_payload = {"totalProcessWallSeconds": round(warm_total_wall, 3), **warm_raw}
    print("warm", json.dumps(warm_payload, ensure_ascii=False), flush=True)

    summary = {"cold": cold_runs, "warm": warm_payload}
    (HERE / "bench_results.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
