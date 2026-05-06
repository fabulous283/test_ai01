from pydantic import BaseModel, Field


class AnalyzeRequest(BaseModel):
    repo_url: str = Field(..., examples=["https://github.com/tiangolo/fastapi"])
    force: bool = False


class AnalyzeResponse(BaseModel):
    project_id: int
    cached: bool
    status: str


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1)


class ProjectResponse(BaseModel):
    id: int
    repo_url: str
    repo_name: str
    status: str
    report: str | None = None
    summary_json: str | None = None
    error: str | None = None
