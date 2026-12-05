# -*- coding: utf-8 -*-
"""股票筛选接口：方案元数据与按方案运行。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.schemas import ok
from app.services import screening

router = APIRouter(tags=["screenings"])


@router.get("/screenings")
def list_screenings() -> dict:
    return ok(screening.list_presets())


@router.get("/screenings/{preset}")
def run_screening(
    request: Request,
    preset: str,
    n: str | None = None,
    threshold: str | None = None,
    k: str | None = None,
    pct: str | None = None,
    scope: str | None = None,
    window: str | None = None,
    side: str | None = None,
) -> dict:
    params: dict[str, str] = {}
    if n is not None:
        params["n"] = n
    if threshold is not None:
        params["threshold"] = threshold
    if k is not None:
        params["k"] = k
    if pct is not None:
        params["pct"] = pct
    if scope is not None:
        params["scope"] = scope
    if window is not None:
        params["window"] = window
    if side is not None:
        params["side"] = side
    try:
        data = screening.run_preset(
            request.app.state.settings,
            preset,
            params,
            names=request.app.state.stock_names.names(),
        )
    except screening.UnknownPreset as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except screening.InvalidScreenParam as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except screening.NoMarketData as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except screening.MarketDataUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return ok(data)
