# -*- coding: utf-8 -*-
"""冷进程峰值内存测量：父进程拉起 bench_cold.py 并按 0.2s 轮询子进程 PeakWorkingSetSize。

子进程同样已修正 ctypes 原型并自行上报 peakWorkingSetMB，两者互相印证。
结果写 mem_probe.json（不参与耗时统计，只取冷进程峰值内存）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


class _PMC(ctypes.Structure):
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
_KERNEL32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_KERNEL32.OpenProcess.restype = wt.HANDLE
_KERNEL32.CloseHandle.argtypes = [wt.HANDLE]
_KERNEL32.CloseHandle.restype = wt.BOOL
_PSAPI.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_PMC), wt.DWORD]
_PSAPI.GetProcessMemoryInfo.restype = wt.BOOL

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _sample(handle: ctypes.c_void_p) -> tuple[float, float] | None:
    counters = _PMC()
    counters.cb = ctypes.sizeof(counters)
    if not _PSAPI.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
        return None
    mb = 1024 * 1024
    return counters.PeakWorkingSetSize / mb, counters.WorkingSetSize / mb


def main() -> int:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.Popen(
        [sys.executable, str(HERE / "bench_cold.py")],
        cwd=str(HERE.parents[2] / "backend"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    handle = _KERNEL32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, proc.pid)
    peak_ws = 0.0
    peak_sample_peak = 0.0
    while proc.poll() is None:
        if handle:
            sample = _sample(handle)
            if sample is not None:
                peak_ws = max(peak_ws, sample[1])
                peak_sample_peak = max(peak_sample_peak, sample[0])
        time.sleep(0.2)
    stdout, stderr = proc.communicate()
    if handle:
        _KERNEL32.CloseHandle(handle)
    child_payload = None
    for line in stdout.splitlines():
        if line.startswith("RESULT_JSON "):
            child_payload = json.loads(line[len("RESULT_JSON "):])
    result = {
        "returncode": proc.returncode,
        "parentObservedPeakSampledMB": round(peak_sample_peak, 1),
        "parentObservedMaxWorkingSetMB": round(peak_ws, 1),
        "childPayload": child_payload,
        "stderrTail": stderr[-500:],
    }
    (HERE / "mem_probe.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if proc.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
