# -*- coding: utf-8 -*-
"""策略与策略版本只读接口（spec §10）：S1 不开放任何写策略配置的入口。

- `GET /api/v1/strategies`：策略列表（含各版本摘要，按 `versionNo` 降序）；
- `GET /api/v1/strategy-versions/{versionId}`：版本详情（`config` 为解析后的对象），
  不存在返回 404「策略版本不存在」。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.schemas import ok
from app.storage import strategy_store

router = APIRouter(tags=["strategies"])

VERSION_NOT_FOUND = "策略版本不存在"


@router.get("/strategies")
def list_strategies(request: Request) -> dict:
    settings = request.app.state.settings
    items = strategy_store.list_strategies(settings.meta_dir, timezone=settings.timezone)
    return ok({"items": items})


@router.get("/strategy-versions/{version_id}")
def get_strategy_version(request: Request, version_id: str) -> dict:
    settings = request.app.state.settings
    try:
        parsed_id = int(version_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=VERSION_NOT_FOUND) from None
    version = strategy_store.get_strategy_version(
        settings.meta_dir, parsed_id, timezone=settings.timezone
    )
    if version is None:
        raise HTTPException(status_code=404, detail=VERSION_NOT_FOUND)
    return ok(version)
