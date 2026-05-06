from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from .config import get_settings
from .db import connect, now_iso, row_to_dict


SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".idea",
    ".vscode",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "target",
    ".next",
    ".nuxt",
    "coverage",
}

LANG_BY_EXT = {
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "React JSX",
    ".ts": "TypeScript",
    ".tsx": "React TSX",
    ".vue": "Vue",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".cs": "C#",
    ".php": "PHP",
    ".rb": "Ruby",
    ".md": "Markdown",
    ".json": "JSON",
    ".yml": "YAML",
    ".yaml": "YAML",
    ".toml": "TOML",
    ".sql": "SQL",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
}

LANG_BY_NAME = {
    "README": "Markdown",
    "Dockerfile": "Dockerfile",
    "Makefile": "Makefile",
    "LICENSE": "Text",
    ".env.example": "Env",
}


def normalize_repo_url(repo_url: str) -> tuple[str, str]:
    parsed = urlparse(repo_url.strip())
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != "github.com":
        raise ValueError("请输入 GitHub HTTPS 仓库地址，例如 https://github.com/owner/repo")
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) < 2:
        raise ValueError("GitHub 地址需要包含 owner/repo")
    owner, repo = parts[0], parts[1].removesuffix(".git")
    if not re.fullmatch(r"[\w.-]+", owner) or not re.fullmatch(r"[\w.-]+", repo):
        raise ValueError("GitHub 仓库名包含不支持的字符")
    return f"https://github.com/{owner}/{repo}.git", f"{owner}__{repo}"


def get_or_create_project(repo_url: str, force: bool = False) -> tuple[dict, bool]:
    normalized_url, repo_name = normalize_repo_url(repo_url)
    clone_path = str(get_settings().repos_dir / repo_name)
    with connect() as conn:
        existing = row_to_dict(conn.execute("SELECT * FROM projects WHERE repo_url = ?", (normalized_url,)).fetchone())
        if existing and existing["status"] == "completed" and not force:
            return existing, True
        if existing:
            conn.execute(
                """
                UPDATE projects
                SET status = 'pending', error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (now_iso(), existing["id"]),
            )
            project = row_to_dict(conn.execute("SELECT * FROM projects WHERE id = ?", (existing["id"],)).fetchone())
            return project, False
        cur = conn.execute(
            """
            INSERT INTO projects (repo_url, repo_name, clone_path, status, created_at, updated_at)
            VALUES (?, ?, ?, 'pending', ?, ?)
            """,
            (normalized_url, repo_name, clone_path, now_iso(), now_iso()),
        )
        project = row_to_dict(conn.execute("SELECT * FROM projects WHERE id = ?", (cur.lastrowid,)).fetchone())
        return project, False


def get_project(project_id: int) -> dict | None:
    with connect() as conn:
        return row_to_dict(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())


def list_projects() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC LIMIT 30").fetchall()
        return [dict(row) for row in rows]


def set_project_status(project_id: int, status: str, error: str | None = None) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE projects SET status = ?, error = ?, updated_at = ? WHERE id = ?",
            (status, error, now_iso(), project_id),
        )


def save_project_analysis(project_id: int, report: str, summary: dict, files: list[dict]) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM files WHERE project_id = ?", (project_id,))
        for file in files:
            conn.execute(
                """
                INSERT OR REPLACE INTO files (project_id, path, language, size, sha1)
                VALUES (?, ?, ?, ?, ?)
                """,
                (project_id, file["path"], file["language"], file["size"], file["sha1"]),
            )
        conn.execute(
            """
            UPDATE projects
            SET status = 'completed', report = ?, summary_json = ?, error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (report, json.dumps(summary, ensure_ascii=False), now_iso(), project_id),
        )


def clone_or_update(project: dict, force: bool = False) -> Path:
    path = Path(project["clone_path"])
    if path.exists() and (path / ".git").exists():
        try:
            subprocess.run(["git", "-C", str(path), "pull", "--ff-only"], check=True, capture_output=True, text=True, timeout=120)
        except subprocess.CalledProcessError:
            pass
        return path
    if force and path.exists():
        shutil.rmtree(path, onerror=_remove_readonly)
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "--depth", "1", project["repo_url"], str(path)], check=True, capture_output=True, text=True, timeout=180)
    return path


def _remove_readonly(func, path, _exc_info) -> None:
    Path(path).chmod(0o700)
    func(path)


def iter_source_files(root: Path) -> list[dict]:
    settings = get_settings()
    files: list[dict] = []
    for path in root.rglob("*"):
        if len(files) >= settings.max_files:
            break
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        if path.stat().st_size > settings.max_file_bytes:
            continue
        language = LANG_BY_NAME.get(path.name) or LANG_BY_EXT.get(path.suffix.lower())
        if not language:
            continue
        data = path.read_bytes()
        files.append(
            {
                "path": str(path.relative_to(root)).replace("\\", "/"),
                "language": language,
                "size": len(data),
                "sha1": hashlib.sha1(data).hexdigest(),
            }
        )
    return files


def read_text_file(root: Path, rel_path: str, max_chars: int = 16000) -> str:
    safe = (root / rel_path).resolve()
    if root.resolve() not in safe.parents and safe != root.resolve():
        raise ValueError("路径越界")
    if not safe.is_file():
        raise FileNotFoundError(rel_path)
    data = safe.read_bytes()
    return data[:max_chars].decode("utf-8", errors="replace")


def build_tree(files: list[dict], max_lines: int = 120) -> str:
    lines: list[str] = []
    for file in files[:max_lines]:
        depth = file["path"].count("/")
        prefix = "  " * depth + "- "
        lines.append(prefix + file["path"].split("/")[-1])
    if len(files) > max_lines:
        lines.append(f"... 还有 {len(files) - max_lines} 个文件")
    return "\n".join(lines)
