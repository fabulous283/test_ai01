from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from .agent import stream_answer
from .analyzer import analyze_repository
from .db import init_db
from .repository import (
    clone_or_update,
    get_or_create_project,
    get_project,
    list_projects,
    save_project_analysis,
    set_project_status,
)
from .schemas import AnalyzeRequest, AnalyzeResponse, ChatRequest, ProjectResponse
from .config import get_settings

settings = get_settings()

app = FastAPI(title=f"{settings.app_name} API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

event_queues: dict[int, asyncio.Queue[dict]] = {}


@app.on_event("startup")
def startup() -> None:
    init_db()


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/projects", response_model=list[ProjectResponse])
def projects() -> list[dict]:
    return list_projects()


@app.get("/api/projects/{project_id}", response_model=ProjectResponse)
def project(project_id: int) -> dict:
    item = get_project(project_id)
    if not item:
        raise HTTPException(status_code=404, detail="项目不存在")
    return item


@app.post("/api/analyze", response_model=AnalyzeResponse)
async def analyze(payload: AnalyzeRequest, background_tasks: BackgroundTasks) -> dict:
    try:
        project, cached = get_or_create_project(payload.repo_url, payload.force)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not cached:
        event_queues[project["id"]] = asyncio.Queue()
        background_tasks.add_task(run_analysis, project["id"], payload.force)
    return {"project_id": project["id"], "cached": cached, "status": project["status"]}


@app.get("/api/projects/{project_id}/events")
async def project_events(project_id: int) -> StreamingResponse:
    async def generate() -> AsyncIterator[str]:
        project = get_project(project_id)
        if not project:
            yield sse({"stage": "error", "message": "项目不存在", "percent": 100})
            return
        if project["status"] == "completed":
            yield sse({"stage": "done", "message": "已命中缓存", "percent": 100})
            return
        queue = event_queues.setdefault(project_id, asyncio.Queue())
        while True:
            item = await queue.get()
            yield sse(item)
            if item.get("stage") in {"done", "error"}:
                break

    return StreamingResponse(generate(), media_type="text/event-stream")


@app.post("/api/projects/{project_id}/chat/stream")
async def chat_stream(project_id: int, payload: ChatRequest) -> StreamingResponse:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    if project["status"] != "completed":
        raise HTTPException(status_code=409, detail="请先完成项目分析")

    async def generate() -> AsyncIterator[str]:
        try:
            async for item in stream_answer(project, payload.question):
                yield sse(item)
        except Exception as exc:
            yield sse({"type": "status", "content": f"问答服务异常：{exc}"})
            yield sse({"type": "token", "content": f"\n\n> 问答服务异常：{exc}"})
        yield sse({"type": "done", "content": ""})

    return StreamingResponse(generate(), media_type="text/event-stream")


async def run_analysis(project_id: int, force: bool) -> None:
    queue = event_queues.setdefault(project_id, asyncio.Queue())

    async def progress(stage: str, message: str, percent: int) -> None:
        await queue.put({"stage": stage, "message": message, "percent": percent})

    try:
        project = get_project(project_id)
        if not project:
            return
        set_project_status(project_id, "running")
        await progress("clone", "克隆或更新 GitHub 仓库", 8)
        root = await asyncio.to_thread(clone_or_update, project, force)
        report, summary, files = await analyze_repository(root, project["repo_name"], progress)
        save_project_analysis(project_id, report, summary, files)
        await progress("done", "分析完成，报告已缓存", 100)
    except Exception as exc:
        set_project_status(project_id, "failed", str(exc))
        await queue.put({"stage": "error", "message": str(exc), "percent": 100})


def sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
