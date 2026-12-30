# -*- coding: utf-8 -*-
"""回测接口（07 号票，spec §10）：提交、列表、详情与订单明细分页。

- `POST /api/v1/backtests`：同步完成全部参数校验（不合法一律 400，策略版本不存在 404），
  插入 `running` 记录后交给后台执行器并立即返回 `{runId, status: "running"}`；
- `GET /api/v1/backtests`：分页列表（`id` 降序）；
- `GET /api/v1/backtests/{runId}`：详情（done 时含 `summary` / `navSeries` / `boundaries`）；
- `GET /api/v1/backtests/{runId}/orders`：按状态筛选的订单分页（running 时返回 200 空列表）。

本模块只做 HTTP 参数校验与异常映射，业务逻辑在 `app.services.backtest_service`。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.schemas import ok
from app.services import backtest_service

router = APIRouter(tags=["backtests"])

BACKTEST_NOT_FOUND = "回测记录不存在"


def _parse_run_id(raw: str) -> int:
    try:
        return int(raw)
    except ValueError:
        raise HTTPException(status_code=404, detail=BACKTEST_NOT_FOUND) from None


@router.post("/backtests")
def create_backtest(request: Request, payload: dict) -> dict:
    settings = request.app.state.settings
    try:
        data = backtest_service.submit_backtest(
            settings, payload, index_fetcher=request.app.state.index_fetcher
        )
    except backtest_service.StrategyVersionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except backtest_service.BacktestValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ok(data)


@router.get("/backtests")
def list_backtests(
    request: Request,
    page: int = 1,
    pageSize: int = backtest_service.DEFAULT_LIST_PAGE_SIZE,
) -> dict:
    if page < 1:
        raise HTTPException(status_code=400, detail="page 从 1 开始")
    if not 1 <= pageSize <= backtest_service.MAX_LIST_PAGE_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"pageSize 应在 1-{backtest_service.MAX_LIST_PAGE_SIZE} 之间",
        )
    data = backtest_service.list_backtests(
        request.app.state.settings, page=page, page_size=pageSize
    )
    return ok(data)


@router.get("/backtests/{run_id}")
def backtest_detail(request: Request, run_id: str) -> dict:
    parsed_id = _parse_run_id(run_id)
    try:
        data = backtest_service.get_backtest(request.app.state.settings, parsed_id)
    except backtest_service.BacktestNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ok(data)


@router.get("/backtests/{run_id}/orders")
def backtest_orders(
    request: Request,
    run_id: str,
    status: str = "all",
    page: int = 1,
    pageSize: int = backtest_service.DEFAULT_ORDER_PAGE_SIZE,
) -> dict:
    if page < 1:
        raise HTTPException(status_code=400, detail="page 从 1 开始")
    if not 1 <= pageSize <= backtest_service.MAX_ORDER_PAGE_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"pageSize 应在 1-{backtest_service.MAX_ORDER_PAGE_SIZE} 之间",
        )
    if status not in backtest_service.ORDER_STATUS_FILTERS:
        raise HTTPException(
            status_code=400,
            detail=f"未知的订单状态：{status}，可选 "
            f"{'/'.join(backtest_service.ORDER_STATUS_FILTERS)}",
        )
    parsed_id = _parse_run_id(run_id)
    try:
        data = backtest_service.list_backtest_orders(
            request.app.state.settings,
            parsed_id,
            status=status,
            page=page,
            page_size=pageSize,
        )
    except backtest_service.BacktestNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ok(data)
