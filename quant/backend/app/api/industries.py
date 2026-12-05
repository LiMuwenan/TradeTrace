# -*- coding: utf-8 -*-
"""行业温度接口：一级全景（02 号票）与二级下钻（03 号票）。

两种「没有数」刻意用不同状态码区分，页面文案因此可以不同：
- 分类没导 → 200 + `items: []` + `classification: null`（去导入分类）；
- 当日行情没入库 → 404（去运行记录补行情）；
- 地址里的代码不是一级行业 → 404（前端回落到一级全景并改写地址）。

二级页只多两件事：多返回父行 `industry`，`items` 换成该一级下的二级清单。
列、排序、样本不足判定全部与一级页共用，接口不另开一套形状。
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


@router.get("/industries/{sw1_code}")
def industry_detail(request: Request, sw1_code: str) -> dict:
    try:
        data = industry_heat.industry_detail(request.app.state.settings, sw1_code)
    except industry_heat.UnknownIndustry as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except industry_heat.NoMarketData as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return ok(data)
