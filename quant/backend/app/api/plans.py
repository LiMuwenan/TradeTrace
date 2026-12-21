# -*- coding: utf-8 -*-
"""交易计划接口（04 号票）：模板元数据、预览、创建、列表/详情与生命周期动作。

本模块只做参数接收与错误码映射：业务校验与状态机在 `app.services.plans`。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.schemas import ok
from app.services import plans as plans_service
from app.services.plans import (
    PlanConflictError,
    PlanNotFoundError,
    PlanValidationError,
)

router = APIRouter(tags=["plans"])


class PlanRequest(BaseModel):
    code: str
    template: str
    params: Any = None
    planCapital: Any = None


class EntryConfirmRequest(BaseModel):
    entryDate: str


class GridLevelFixRequest(BaseModel):
    filled: bool


@router.get("/plans/templates")
def list_templates() -> dict:
    return ok(plans_service.list_templates())


@router.post("/plans/preview")
def preview_plan(request: Request, payload: PlanRequest) -> dict:
    try:
        data = plans_service.preview_plan(
            request.app.state.settings,
            code=payload.code,
            template=payload.template,
            params=payload.params,
            plan_capital=payload.planCapital,
        )
    except PlanValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ok(data)


@router.get("/plans")
def list_plans(
    request: Request,
    status: str | None = None,
    page: int = 1,
    pageSize: int = plans_service.DEFAULT_PAGE_SIZE,
) -> dict:
    try:
        data = plans_service.list_plans(
            request.app.state.settings,
            status=status,
            page=page,
            page_size=pageSize,
            names=request.app.state.stock_names.names(),
        )
    except PlanValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ok(data)


@router.post("/plans", status_code=201)
def create_plan(request: Request, payload: PlanRequest) -> dict:
    try:
        data = plans_service.create_plan(
            request.app.state.settings,
            code=payload.code,
            template=payload.template,
            params=payload.params,
            plan_capital=payload.planCapital,
            names=request.app.state.stock_names.names(),
        )
    except PlanValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PlanConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ok(data)


@router.get("/plans/{plan_id}")
def get_plan(request: Request, plan_id: int) -> dict:
    try:
        data = plans_service.get_plan(
            request.app.state.settings,
            plan_id,
            names=request.app.state.stock_names.names(),
        )
    except PlanNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ok(data)


@router.post("/plans/{plan_id}/entry/confirm")
def confirm_entry(request: Request, plan_id: int, payload: EntryConfirmRequest) -> dict:
    try:
        data = plans_service.confirm_entry(
            request.app.state.settings,
            plan_id,
            entry_date=payload.entryDate,
            names=request.app.state.stock_names.names(),
        )
    except PlanValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PlanNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PlanConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ok(data)


@router.post("/plans/{plan_id}/exit/confirm")
def confirm_exit(request: Request, plan_id: int) -> dict:
    try:
        data = plans_service.confirm_exit(
            request.app.state.settings,
            plan_id,
            names=request.app.state.stock_names.names(),
        )
    except PlanNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PlanConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ok(data)


@router.patch("/plans/{plan_id}/grid-levels/{level}")
def fix_grid_level(
    request: Request, plan_id: int, level: int, payload: GridLevelFixRequest
) -> dict:
    try:
        data = plans_service.fix_grid_level(
            request.app.state.settings,
            plan_id,
            level=level,
            filled=payload.filled,
            names=request.app.state.stock_names.names(),
        )
    except PlanValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PlanNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PlanConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ok(data)


@router.post("/plans/{plan_id}/cancel")
def cancel_plan(request: Request, plan_id: int) -> dict:
    try:
        data = plans_service.cancel_plan(
            request.app.state.settings,
            plan_id,
            names=request.app.state.stock_names.names(),
        )
    except PlanNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PlanConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ok(data)
