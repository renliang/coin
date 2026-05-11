"""Digest endpoint — 每日晨报的 JSON + Markdown 数据。

GET /api/digest               → 实时构建今日晨报(从 DB 读最新扫描)
GET /api/digest/file/{date}   → 读历史 digests/{date}.md 文件(若存在)
"""
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

from cli.digest import build_digest

router = APIRouter()


@router.get("/digest")
def digest(
    top: int = Query(5, ge=1, le=50),
    ema: int = Query(50, ge=10, le=200),
    min_rr: float = Query(1.5, ge=0, le=10),
) -> dict:
    """实时构建晨报。参数对齐 CLI: --top --ema --min-rr。"""
    return build_digest(top_n=top, ema_period=ema, min_rr=min_rr)


@router.get("/digest/file/{date}")
def digest_file(date: str) -> dict:
    """读取磁盘上某日的 Markdown 文件 (worker 生成的快照)。"""
    if not date or len(date) != 10 or date.count("-") != 2:
        raise HTTPException(status_code=400, detail="date 格式应为 YYYY-MM-DD")
    path = Path("digests") / f"{date}.md"
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"未找到 {path}")
    return {"date": date, "markdown": path.read_text(encoding="utf-8")}
