# -*- coding: utf-8 -*-
"""冷启动单次真实回测（每个进程只跑 1 次）：供 bench_driver.py 拉起 3 次取冷缓存口径。

计时口径：
- totalProcessWallSeconds 由父进程测量（含 Python 解释器启动与 app 模块导入）；
- inProcessWallSeconds：本脚本导入完成后、调用 submit_backtest 到返回的墙钟（同步执行器，
  含读取 Parquet、对齐复权、目标生成、撮合、统计与落库）；
- elapsedMs：应用 `backtest_run.elapsed_ms`（工作线程入口到 complete_run 的 monotonic 耗时）。
内存口径：进程 PeakWorkingSetSize（Windows GetProcessMemoryInfo，含原生扩展内存）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import sys
import time
from pathlib import Path

T_SCRIPT_START = time.perf_counter()
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "backend"))

PAYLOAD = {
    "strategyVersionId": 1,
    "startDate": "2016-01-01",
    "benchmark": "sh.000300",
    "includeGross": True,
}


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


_KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
_PSAPI = ctypes.WinDLL("psapi", use_last_error=True)
_KERNEL32.GetCurrentProcess.restype = wt.HANDLE
_PSAPI.GetProcessMemoryInfo.argtypes = [
    wt.HANDLE,
    ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
    wt.DWORD,
]
_PSAPI.GetProcessMemoryInfo.restype = wt.BOOL


def peak_working_set_mb() -> float | None:
    counters = _PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(counters)
    handle = _KERNEL32.GetCurrentProcess()
    ok = _PSAPI.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
    return round(counters.PeakWorkingSetSize / (1024 * 1024), 1) if ok else None


def main() -> int:
    from app.config import load_settings
    from app.services import backtest_service

    settings = load_settings()
    backtest_service.set_executor(lambda job: job())
    t_run = time.perf_counter()
    result = backtest_service.submit_backtest(settings, PAYLOAD)
    wall = time.perf_counter() - t_run
    record = backtest_service.get_backtest(settings, result["runId"])
    payload = {
        "kind": "cold",
        "runId": result["runId"],
        "status": record["status"],
        "error": record["error"],
        "inProcessWallSeconds": round(wall, 3),
        "elapsedMs": record["elapsedMs"],
        "importAndSetupSeconds": round(t_run - T_SCRIPT_START, 3),
        "peakWorkingSetMB": peak_working_set_mb(),
    }
    print("RESULT_JSON " + json.dumps(payload, ensure_ascii=False))
    return 0 if record["status"] == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
