# -*- coding: utf-8 -*-
"""行业温度接口（02 号票）：31 个一级行业的当日 / 5 日 / 20 日横截面。

两种「没有数」刻意用不同状态码区分，页面文案因此可以不同：
- 分类没导 → 200 + `items: []` + `classification: null`（去导入分类）；
- 当日行情没入库 → 404（去运行记录补行情）。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.schemas import ok
from app.services import industry_heat
from app.storage.parquet_store import MarketDataError

router = APIRouter(tags=["industries"])


@router.get("/industries")
def industries(request: Request) -> dict:
    try:
        data = industry_heat.snapshot(request.app.state.settings)
    except industry_heat.NoMarketData as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return ok(data)
