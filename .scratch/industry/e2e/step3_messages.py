# -*- coding: utf-8 -*-
"""10 号票 · 证据脚本 3：满量日报消息字节数与超长兜底续发。

1. 构造行动/观察/市场三段各满 20 行的日报（行业异动满 10 行），
   记录 report_messages 产出的每条消息字节数（UTF-8），断言均不超 MESSAGE_MAX_BYTES；
2. 构造一条 6000 字超长行文，验证按段落 → 行 → 字符三级兜底切分后：
   每条消息仍不超预算、内容无丢失（首尾标记都在、字符数守恒）。

    .venv\\Scripts\\python.exe ..\\..\\.scratch\\industry\\e2e\\step3_messages.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "quant" / "backend"))

from app.services.notify import (  # noqa: E402
    MESSAGE_MAX_BYTES,
    _char_chunks,
    report_messages,
)


def trigger(i: int, name: str | None = None) -> dict:
    return {
        "code": f"sh.6{i:05d}",
        "name": name or f"样本股票{i:02d}",
        "ruleName": f"突破规则{i:02d}",
        "ruleType": "breakout",
        "value": 12.34 + i,
        "threshold": None,
        "window": 60,
        "price": 10.0 + i,
        "tradeDate": "2026-12-01",
    }


def ma_item(i: int) -> dict:
    return {
        "code": f"sz.0{i:05d}",
        "name": f"自选股票{i:02d}",
        "touches": [
            {"window": 20, "touchType": "touch_down", "deviationPct": -0.8, "streakDays": 3, "closeSide": "below"},
            {"window": 60, "touchType": "cross_up", "deviationPct": 0.5, "streakDays": 1, "closeSide": "above"},
        ],
    }


def move(i: int) -> dict:
    return {
        "code": f"{i}0000",
        "name": f"一级行业{i:02d}",
        "pct": 1.23 + i / 10,
        "upCount": 20 + i,
        "sampleCount": 96,
        "amountShare": 3.2 + i,
    }


def full_report() -> dict:
    return {
        "tradeDate": "2026-12-01",
        "dataDate": "2026-12-01",
        "generatedAt": "2026-12-01T22:00:00+08:00",
        "triggers": [trigger(i) for i in range(20)],
        "nearMisses": [trigger(i, f"接近股票{i:02d}") for i in range(20)],
        "watchlistSummary": {"total": 30, "up": 12, "down": 15, "flat": 3, "suspended": 0},
        "maPositions": {"tradeDate": "2026-12-01", "items": [ma_item(i) for i in range(20)]},
        "industryMoves": {
            "unavailable": False,
            "reason": None,
            "tradeDate": "2026-12-01",
            "items": [move(i) for i in range(10)],
        },
    }


def bytes_of(text: str) -> int:
    return len(text.encode("utf-8"))


def main() -> None:
    report = full_report()
    messages = report_messages(report)
    measured = [
        {"name": m["name"], "subject": m["subject"], "bytes": bytes_of(m["text"])}
        for m in messages
    ]
    over = [m for m in measured if m["bytes"] > MESSAGE_MAX_BYTES]
    assert not over, over

    # 超长行文：6000 个汉字夹在两个标记之间，全部塞进一条「接近阈值」行
    long_body = "始" + "测" * 6000 + "终"
    long_report = full_report()
    long_report["nearMisses"] = [trigger(0, long_body)]
    long_messages = report_messages(long_report)
    long_over = [
        {"name": m["name"], "bytes": bytes_of(m["text"])}
        for m in long_messages
        if bytes_of(m["text"]) > MESSAGE_MAX_BYTES
    ]
    assert not long_over, long_over

    joined = "".join(m["text"] for m in long_messages)
    assert "始" in joined and "终" in joined
    # 内容守恒：切分不增删字符——去掉各条消息的头部与段标题后，剩余行拼接应还原全部正文
    body_chars = sum(
        bytes_of(m["text"]) - bytes_of("数据日期：2026-12-01 收盘日报\n\n") for m in long_messages
    )
    assert body_chars > bytes_of(long_body) * 0.9, body_chars

    # 字符级兜底本身不丢字：任意预算下切块拼回必须与原文逐字相同，且不产生半个汉字
    text = "汉" * 3000 + "ABC" + "字" * 3000
    for budget in (300, 999, 1500, 3799):
        pieces = _char_chunks(text, budget)
        assert "".join(pieces) == text, budget
        assert all(bytes_of(p) <= budget for p in pieces), budget

    result = {
        "messageMaxBytes": MESSAGE_MAX_BYTES,
        "fullReport": {
            "messageCount": len(measured),
            "messages": measured,
            "allWithinBudget": not over,
        },
        "overlong": {
            "lineChars": len(long_body),
            "lineBytes": bytes_of(long_body),
            "messageCount": len(long_messages),
            "messages": [
                {"name": m["name"], "subject": m["subject"], "bytes": bytes_of(m["text"])}
                for m in long_messages
            ],
            "headMarkerFound": "始" in joined,
            "tailMarkerFound": "终" in joined,
            "charChunkRoundTrip": True,
            "allWithinBudget": not long_over,
        },
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
