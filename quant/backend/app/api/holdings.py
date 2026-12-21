# -*- coding: utf-8 -*-
"""持仓同步接口：协议 v1 的接收端与 quant 页面读取。

协议：`docs/protocols/2026-12-20-持仓与成本同步协议.md`（v1）。
请求体先按原始字节检查 1 MB 上限，再解析 JSON；业务校验在 `services.holdings`。
"""
from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, HTTPException, Request

from app.schemas import ok
from app.services import holdings as holdings_service
from app.services.holdings import SnapshotBadRequest, SnapshotInvalid

router = APIRouter(tags=["holdings"])

MAX_BODY_BYTES = 1024 * 1024


def _reject_constant(value: str):
    raise ValueError(f"非法 JSON 常量：{value}")


@router.post("/holdings/snapshot")
async def post_snapshot(request: Request) -> dict:
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="请求体超过 1 MB 上限")
    try:
        payload = json.loads(body, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="请求体不是合法的 JSON") from exc

    try:
        data = holdings_service.receive_snapshot(request.app.state.settings, payload)
    except SnapshotBadRequest as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SnapshotInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=500, detail="持仓快照保存失败，请稍后重试") from exc
    return ok(data)


@router.get("/holdings")
def get_holdings(request: Request) -> dict:
    try:
        data = holdings_service.current_holdings(request.app.state.settings)
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=500, detail="持仓数据读取失败，请稍后重试") from exc
    return ok(data)
