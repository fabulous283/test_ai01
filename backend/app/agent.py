from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import AsyncIterator

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from .config import get_settings
from .repository import read_text_file


SKIP_PARTS = {".git", "node_modules", "dist", "build", ".venv", "__pycache__"}


def _safe_root(path: str) -> Path:
    root = Path(path).resolve()
    if not root.exists():
        raise FileNotFoundError("项目源码目录不存在")
    return root


def _search_code(root: Path, query: str, limit: int = 20) -> str:
    query_l = query.lower().strip()
    if not query_l:
        return "搜索词为空。"
    hits: list[str] = []
    for path in root.rglob("*"):
        if len(hits) >= limit:
            break
        if not path.is_file() or any(part in SKIP_PARTS for part in path.parts):
            continue
        try:
            rel = str(path.relative_to(root)).replace("\\", "/")
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            if query_l in line.lower():
                hits.append(f"{rel}:{line_no}: {line.strip()[:240]}")
                break
    return "\n".join(hits) or "没有搜索到匹配代码。"


def make_tools(root: Path):
    @tool
    def list_files(prefix: str = "") -> str:
        """List source files under an optional prefix."""
        rows = []
        for path in root.rglob("*"):
            if len(rows) >= 160:
                break
            if path.is_file() and not any(part in SKIP_PARTS for part in path.parts):
                rel = str(path.relative_to(root)).replace("\\", "/")
                if rel.startswith(prefix):
                    rows.append(rel)
        return "\n".join(rows)

    @tool
    def read_file(path: str) -> str:
        """Read a repository file by relative path."""
        return read_text_file(root, path, max_chars=18000)

    @tool
    def search_code(query: str) -> str:
        """Search source code lines by keyword."""
        return _search_code(root, query)

    return [list_files, read_file, search_code]


async def stream_answer(project: dict, question: str) -> AsyncIterator[dict]:
    root = _safe_root(project["clone_path"])
    settings = get_settings()
    if not settings.deepseek_api_key:
        yield {"type": "status", "content": "未配置 DEEPSEEK_API_KEY，使用本地搜索兜底回答。"}
        yield {"type": "token", "content": fallback_answer(root, question)}
        return

    tools = make_tools(root)
    tool_map = {t.name: t for t in tools}
    model = ChatOpenAI(
        model=settings.deepseek_model,
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        temperature=0.15,
        streaming=True,
    )

    evidence: list[str] = []
    tool_model = model.bind_tools(tools)
    try:
        planner_messages = [
            SystemMessage(
                content=(
                    "你是 project-helper 的源码问答 Agent。请判断需要调用哪些源码工具来回答问题。"
                    "可用工具包括 list_files、search_code、read_file。优先少量、精准地读取证据。"
                )
            ),
            HumanMessage(content=question),
        ]
        ai_msg = await tool_model.ainvoke(planner_messages)
        tool_calls = getattr(ai_msg, "tool_calls", None) or []
        if not tool_calls:
            yield {"type": "tool", "content": "模型未选择工具，改用本地关键词搜索。"}
            result = _search_code(root, question[:20], limit=12)
            evidence.append(f"search_code({question[:20]!r})\n{result}")

        for call in tool_calls[:4]:
            name = call["name"]
            args = call.get("args", {})
            if name not in tool_map:
                continue
            yield {"type": "tool", "content": f"调用工具 `{name}`：{args}"}
            try:
                result = await asyncio.to_thread(tool_map[name].invoke, args)
            except Exception as exc:
                result = f"工具调用失败：{exc}"
            evidence.append(f"{name}({args})\n{str(result)[:12000]}")
    except Exception as exc:
        yield {"type": "tool", "content": f"工具规划失败，改用本地搜索：{exc}"}
        result = _search_code(root, question[:20], limit=12)
        evidence.append(f"search_code({question[:20]!r})\n{result}")

    evidence.extend(collect_local_evidence(root, project, question))
    yield {"type": "status", "content": "整理答案"}

    final_messages = [
        SystemMessage(
            content=(
                "你是 project-helper 的源码讲解员。只能基于用户问题和工具证据回答。"
                "用中文，先给结论，再解释流程，并引用相关文件路径。"
                "工具证据中的 list_files、项目文件树、入口文件和搜索结果都是真实证据；"
                "不要在这些证据已存在时说结果未知。"
                "如果证据不足，请明确说明还需要读取哪些文件。"
            )
        ),
        HumanMessage(
            content=(
                f"用户问题：{question}\n\n"
                "工具证据：\n"
                + "\n\n---\n\n".join(evidence)
            )
        ),
    ]
    try:
        async for chunk in model.astream(final_messages):
            text = chunk.content if isinstance(chunk.content, str) else str(chunk.content)
            if text:
                yield {"type": "token", "content": text}
    except Exception as exc:
        yield {"type": "status", "content": f"模型生成失败，返回本地兜底答案：{exc}"}
        yield {"type": "token", "content": fallback_answer(root, question)}


def collect_local_evidence(root: Path, project: dict, question: str) -> list[str]:
    evidence: list[str] = []
    try:
        summary = json.loads(project.get("summary_json") or "{}")
    except json.JSONDecodeError:
        summary = {}

    if summary:
        evidence.append(
            "project_summary\n"
            + json.dumps(
                {
                    "repo_name": summary.get("repo_name"),
                    "file_count": summary.get("file_count"),
                    "languages": summary.get("languages"),
                    "entrypoints": summary.get("entrypoints"),
                    "tech_stack": summary.get("tech_stack"),
                    "tree": summary.get("tree"),
                },
                ensure_ascii=False,
                indent=2,
            )
        )

    for path in (summary.get("entrypoints") or [])[:5]:
        try:
            evidence.append(f"entrypoint:{path}\n{read_text_file(root, path, max_chars=9000)}")
        except Exception as exc:
            evidence.append(f"entrypoint:{path}\n读取失败：{exc}")

    keyword_map = {
        "请求": ["route", "router", "api", "server", "handler", "request"],
        "接口": ["route", "router", "api", "endpoint"],
        "启动": ["main", "server", "app", "startup"],
        "鉴权": ["auth", "token", "login", "permission"],
        "配置": ["config", "settings", "env"],
    }
    queries: list[str] = []
    for cn, terms in keyword_map.items():
        if cn in question:
            queries.extend(terms)
    if not queries:
        queries = [part for part in question.replace("？", " ").replace("?", " ").split() if len(part) >= 2][:3]

    for query in queries[:6]:
        evidence.append(f"search_code({query!r})\n{_search_code(root, query, limit=12)}")

    return evidence


def fallback_answer(root: Path, question: str) -> str:
    terms = [part for part in question.replace("？", " ").replace("?", " ").split() if len(part) >= 2]
    query = terms[0] if terms else question[:20]
    hits = _search_code(root, query, limit=12)
    return f"""我现在不能调用 DeepSeek，所以先基于本地代码搜索回答。

你的问题关键词：`{query}`

相关代码位置：

```text
{hits}
```

配置 `DEEPSEEK_API_KEY` 后，我可以继续用 LangChain Agent 自动读文件、搜索代码并流式生成更完整的解释。"""
