from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Awaitable, Callable

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from .config import get_settings
from .repository import build_tree, iter_source_files, read_text_file

Progress = Callable[[str, str, int], Awaitable[None]]


async def analyze_repository(root: Path, repo_name: str, progress: Progress) -> tuple[str, dict, list[dict]]:
    await progress("scan", "扫描源码文件和目录结构", 18)
    files = iter_source_files(root)
    languages = Counter(file["language"] for file in files)
    top_dirs: dict[str, list[str]] = defaultdict(list)
    for file in files:
        top = file["path"].split("/")[0]
        top_dirs[top].append(file["path"])

    await progress("stack", "识别技术栈、入口文件和配置文件", 34)
    samples = collect_samples(root, files)
    summary = {
        "repo_name": repo_name.replace("__", "/"),
        "file_count": len(files),
        "languages": languages.most_common(),
        "top_dirs": {k: len(v) for k, v in sorted(top_dirs.items(), key=lambda item: len(item[1]), reverse=True)[:12]},
        "entrypoints": find_entrypoints(files),
        "tech_stack": infer_stack(files, samples),
        "tree": build_tree(files),
    }

    await progress("report", "生成通俗分析报告", 62)
    report = await build_report_with_llm(summary, samples)
    await progress("persist", "写入 SQLite 缓存", 88)
    return report, summary, files


def collect_samples(root: Path, files: list[dict]) -> dict[str, str]:
    wanted_names = {
        "README",
        "README.md",
        "pyproject.toml",
        "requirements.txt",
        "package.json",
        "vite.config.ts",
        "vite.config.js",
        "main.py",
        "app.py",
        "server.py",
        "Dockerfile",
    }
    samples: dict[str, str] = {}
    for file in files:
        name = file["path"].split("/")[-1]
        if name in wanted_names or file["path"].count("/") <= 1 and len(samples) < 18:
            try:
                samples[file["path"]] = read_text_file(root, file["path"], max_chars=5000)
            except Exception:
                continue
        if len(samples) >= 24:
            break
    return samples


def find_entrypoints(files: list[dict]) -> list[str]:
    patterns = ("main.", "app.", "server.", "index.", "src/main.", "src/App.", "manage.py")
    return [file["path"] for file in files if any(file["path"].endswith(pattern) or pattern in file["path"] for pattern in patterns)][:20]


def infer_stack(files: list[dict], samples: dict[str, str]) -> list[str]:
    paths = {file["path"] for file in files}
    stack = []
    joined = "\n".join(samples.values()).lower()
    checks = [
        ("Python", any(path.endswith(".py") for path in paths)),
        ("FastAPI", "fastapi" in joined),
        ("Django", "django" in joined),
        ("Flask", "flask" in joined),
        ("Vue", any(path.endswith(".vue") for path in paths) or "vue" in joined),
        ("React", any(path.endswith((".jsx", ".tsx")) for path in paths) or "react" in joined),
        ("Vite", any(path.startswith("vite.config") for path in paths) or "vite" in joined),
        ("TypeScript", any(path.endswith((".ts", ".tsx")) for path in paths)),
        ("Node.js", "package.json" in paths),
        ("SQLite", "sqlite" in joined),
        ("Docker", "Dockerfile" in paths or "docker-compose.yml" in paths),
    ]
    for name, matched in checks:
        if matched:
            stack.append(name)
    return stack or ["暂未从配置中识别出明确技术栈"]


async def build_report_with_llm(summary: dict, samples: dict[str, str]) -> str:
    settings = get_settings()
    fallback = build_fallback_report(summary, samples)
    if not settings.deepseek_api_key:
        return fallback

    prompt = f"""
你是项目学习助手。请基于结构化源码摘要，写一份中文项目阅读报告，要求新人也能看懂。

必须覆盖：
1. 项目概述
2. 技术栈
3. 目录结构
4. 核心模块
5. 数据流/请求流
6. Mermaid 流程图：必须包含一个 ```mermaid 代码块，用 flowchart TD 表达从用户请求到核心模块、缓存、前端展示、源码问答的链路
7. 设计模式或工程习惯
8. 阅读路线
9. 给初学者的类比解释

源码摘要：
{json.dumps(summary, ensure_ascii=False, indent=2)}

关键文件片段：
{json.dumps(samples, ensure_ascii=False)[:18000]}
"""
    try:
        model = ChatOpenAI(
            model=settings.deepseek_model,
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
            temperature=0.2,
        )
        result = await model.ainvoke([SystemMessage(content="你擅长把复杂源码讲得清楚、准确、友好。"), HumanMessage(content=prompt)])
        text = str(result.content)
        if "```mermaid" not in text:
            text = text.rstrip() + "\n\n## Mermaid 流程图\n\n" + build_mermaid_diagram(summary)
        return text
    except Exception as exc:
        return fallback + f"\n\n> DeepSeek 调用失败，已使用本地分析报告兜底：`{exc}`"


def build_mermaid_diagram(summary: dict) -> str:
    stack = " / ".join(summary.get("tech_stack", [])[:4]) or "识别技术栈"
    entrypoints = summary.get("entrypoints") or []
    entry = "<br/>".join(entrypoints[:3]) if entrypoints else "入口文件 / README"
    return f"""```mermaid
flowchart TD
  A["用户提交 GitHub 仓库"] --> B["FastAPI 创建分析任务"]
  B --> C["Git 克隆或更新仓库"]
  C --> D["扫描目录与源码文件 ({summary.get("file_count", 0)} 个文件)"]
  D --> E["识别技术栈：{stack}"]
  E --> F["定位入口：{entry}"]
  F --> G["DeepSeek / 本地兜底生成报告"]
  G --> H["SQLite 缓存分析结果"]
  H --> I["Vue 前端渲染 Markdown + Mermaid"]
  I --> J["源码问答 Agent"]
  J --> K["list_files / read_file / search_code"]
  K --> L["流式回答用户问题"]
```"""


def build_fallback_report(summary: dict, samples: dict[str, str]) -> str:
    languages = ", ".join(f"{name}({count})" for name, count in summary["languages"]) or "未识别"
    stack = ", ".join(summary["tech_stack"])
    entrypoints = "\n".join(f"- `{path}`" for path in summary["entrypoints"]) or "- 暂未识别出明显入口"
    dirs = "\n".join(f"- `{name}`：约 {count} 个源码/配置文件" for name, count in summary["top_dirs"].items())
    config_files = "\n".join(f"- `{path}`" for path in samples.keys()) or "- 暂无关键配置样本"
    mermaid = build_mermaid_diagram(summary)
    return f"""# {summary["repo_name"]} 源码分析报告

## 1. 项目概述

这个项目一共扫描到 **{summary["file_count"]}** 个主要源码/配置文件。可以先把它理解成一台机器：配置文件告诉机器怎么启动，入口文件负责接收外部请求，核心目录里放着真正干活的模块。

## 2. 技术栈

- 语言分布：{languages}
- 推断技术栈：{stack}

## 3. 目录结构

```text
{summary["tree"]}
```

重点目录：

{dirs}

## 4. 核心入口

{entrypoints}

初学者阅读时，先找入口，再顺着 import、路由、组件引用往下走，比从第一个文件硬读到最后一个文件更轻松。

## 5. 数据流/执行流

一般可以按这条路线理解：

1. 配置文件决定依赖、启动命令和构建方式。
2. 入口文件创建应用对象或主组件。
3. 路由、命令或页面把用户输入交给业务模块。
4. 业务模块读取数据库、文件、网络服务或状态。
5. 结果回到接口、页面或命令行输出。

## 6. Mermaid 流程图

{mermaid}

## 7. 设计模式和工程习惯

- 如果项目有 `src`、`app`、`packages` 等目录，通常是在按功能或层次拆分代码。
- 如果出现 `service`、`controller`、`router`、`model`，多半是典型分层结构。
- 如果配置文件较多，说明项目重视工程化，例如 lint、测试、构建、部署。

## 8. 阅读建议

1. 先读 `README` 和包管理配置，搞清楚项目解决什么问题。
2. 再读入口文件，确认程序从哪里开始跑。
3. 接着读路由、页面或命令处理层，理解外部输入怎么进入系统。
4. 最后读核心业务模块和测试，用测试反推预期行为。

## 9. 关键文件样本

{config_files}

你可以在右侧问答区继续提问，例如：“登录流程怎么走？”、“核心类有哪些？”、“从 main 函数开始讲一遍”。
"""
