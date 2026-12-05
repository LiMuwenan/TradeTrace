# -*- coding: utf-8 -*-
"""行业分类的 Web 上传（04 号票）：预览与确认两个端点。

两条纪律：

- **预览不写库**：`dry_run=True` 走的是同一个 `import_industry`，只是不落快照、不留审计。
  页面上看到的「新增 / 变更 / 消失」就是真导入会得到的结果，不是另算一套。
- **确认幂等**：同一份文件（sha256 相同）已经在库里时不再写第二次——双击「确认导入」
  不该产生两条审计与两次整表替换。判断依据是库内状态，不是时间窗。

文件层面的拦截（扩展名、空文件、体积）在这里做，给出可行动的话；工作簿结构问题
（缺表、缺列、层级冲突）交给导入服务，按 E1–E7 原样返回，页面据此逐条展示。
"""
from __future__ import annotations

from fastapi import APIRouter, File, HTTPException, Request, UploadFile

from app.schemas import ok
from app.services import industry_import

router = APIRouter(tags=["industries"])

XLSX_SUFFIX = ".xlsx"
MB = 1024 * 1024


@router.post("/industries/import/preview")
async def preview_import(request: Request, file: UploadFile = File(...)) -> dict:
    """只看会发生什么：不写快照、不留审计。结构错误也返回 200 + `result: failed`。"""
    data, name = await _read_upload(file)
    result = industry_import.import_industry(
        request.app.state.settings,
        "web",
        dry_run=True,
        file_bytes=data,
        file_name=name,
    )
    return ok(result.as_dict())


@router.post("/industries/import")
async def commit_import(request: Request, file: UploadFile = File(...)) -> dict:
    """确认导入：整表替换 + 审计。同一份文件重复确认只返回 `duplicate: true`。"""
    data, name = await _read_upload(file)
    result = industry_import.import_industry(
        request.app.state.settings,
        "web",
        file_bytes=data,
        file_name=name,
        skip_duplicate=True,
    )
    return ok(result.as_dict())


async def _read_upload(file: UploadFile) -> tuple[bytes, str]:
    """文件层的三道闸：文件名、扩展名、体积。过不去就不必解析工作簿。"""
    name = _base_name(file.filename or "")
    if not name:
        raise HTTPException(status_code=400, detail="没有拿到文件名，请重新选择文件")
    if not name.lower().endswith(XLSX_SUFFIX):
        raise HTTPException(
            status_code=400,
            detail=f"只支持 {XLSX_SUFFIX} 工作簿；.xls 请先在 Excel 里另存为 {XLSX_SUFFIX} 再上传",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="文件是空的，请确认选对了文件")

    limit = industry_import.MAX_FILE_BYTES
    if len(data) > limit:
        raise HTTPException(
            status_code=413,
            detail=(
                f"文件 {len(data) / MB:.1f} MB，超过 {limit // MB} MB 上限；"
                "申万分类工作簿通常不到 1 MB，请确认没有选到别的表格"
            ),
        )
    return data, name


def _base_name(filename: str) -> str:
    """只留文件名本身：审计里存路径没有意义，也避免把客户端的目录结构带进库。"""
    return filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
