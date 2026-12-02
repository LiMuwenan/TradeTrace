# -*- coding: utf-8 -*-
"""术语表接口：只读，与说明面板同源，不落库、无鉴权变更。"""
from __future__ import annotations

from fastapi import APIRouter

from app.schemas import ok
from app.services import glossary

router = APIRouter(tags=["glossary"])


@router.get("/glossary")
def list_glossary() -> dict:
    return ok(glossary.list_items())
