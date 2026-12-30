# -*- coding: utf-8 -*-
"""指数清单只读接口：回测页基准下拉的候选项来自真实指数目录（08 号票）。

- `GET /api/v1/indices` → `data: { items: [ { code, name } ] }`，顺序沿用 `load_catalog`。
"""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.schemas import ok
from app.storage.index_catalog import load_catalog

router = APIRouter(tags=["indices"])


@router.get("/indices")
def list_indices(request: Request) -> dict:
    settings = request.app.state.settings
    catalog = load_catalog(settings.meta_dir)
    return ok({"items": [{"code": code, "name": name} for code, name in catalog.items()]})
