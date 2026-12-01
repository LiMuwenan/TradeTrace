# -*- coding: utf-8 -*-
"""均线位置接口：单只（个股详情卡片）与自选全景共用同一份响应形状（01 票）。

`code` 可选：给了就只算这一只，且不受自选范围限制（详情页要能打开任意股票）；
不给则按自选里的股票算。日期缺省取库内最近已入库交易日。
"""
from __future__ import annotations

from datetime import date as date_type

from fastapi import APIRouter, HTTPException, Request

from app.schemas import ok
from app.services import ma_position
from app.storage.schema import IngestError

router = APIRouter(tags=["ma-positions"])

CODE_FORMAT_MESSAGE = "标的代码格式应为 sh.600000 / sz.000001"
DATE_FORMAT_MESSAGE = "日期格式应为 YYYY-MM-DD"


@router.get("/ma-positions")
def ma_positions(
    request: Request, date: str | None = None, code: str | None = None
) -> dict:
    day = _parse_date(date)
    try:
        data = ma_position.snapshot(
            request.app.state.settings,
            trade_date=day,
            code=code,
            names=request.app.state.stock_names.names(),
        )
    except IngestError as exc:
        raise HTTPException(status_code=400, detail=CODE_FORMAT_MESSAGE) from exc
    except ma_position.NoMarketData as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ma_position.MarketDataUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return ok(data)


def _parse_date(raw: str | None) -> str | None:
    """只认 `YYYY-MM-DD`；形如 `2026/03/30` 或 `20260330` 一律 400，不做宽松猜测。"""
    if raw is None or raw == "":
        return None
    try:
        return date_type.fromisoformat(raw).isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=DATE_FORMAT_MESSAGE) from exc
