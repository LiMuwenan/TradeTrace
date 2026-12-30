# -*- coding: utf-8 -*-
"""暖缓存口径：同一进程内连续跑 3 次真实回测（共用已导入模块与进程内缓存）。

计时口径：每次 submit_backtest（同步执行器）的墙钟 + 应用 elapsed_ms；
内存口径：每次运行结束后读进程 PeakWorkingSetSize（进程级高水位，取 3 次中最大值）。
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
    runs = []
    for _ in range(3):
        started = time.perf_counter()
        result = backtest_service.submit_backtest(settings, PAYLOAD)
        wall = time.perf_counter() - started
        record = backtest_service.get_backtest(settings, result["runId"])
        runs.append(
            {
                "kind": "warm",
                "runId": result["runId"],
                "status": record["status"],
                "error": record["error"],
                "inProcessWallSeconds": round(wall, 3),
                "elapsedMs": record["elapsedMs"],
                "peakWorkingSetMB": peak_working_set_mb(),
            }
        )
    payload = {
        "importAndSetupSeconds": round(time.perf_counter() - T_SCRIPT_START, 3),
        "runs": runs,
    }
    print("WARM_JSON " + json.dumps(payload, ensure_ascii=False))
    return 0 if all(run["status"] == "done" for run in runs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
