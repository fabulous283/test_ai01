# project-helper

项目学习助手：输入 GitHub 仓库地址，后端克隆并分析源码，生成通俗中文报告；前端实时显示分析进度，并支持基于源码工具的流式问答。

## 需要填写的配置

后端和 DeepSeek 配置集中在根目录 `.env`：

```env
DEEPSEEK_API_KEY=你的 DeepSeek API Key
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1
DEEPSEEK_MODEL=deepseek-v4-pro
APP_NAME=project-helper
DATABASE_URL=sqlite:///./data/project_helper.db
STORAGE_DIR=./data
REPOS_DIR=./data/repos
CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
MAX_FILES=360
MAX_FILE_BYTES=180000
```

前端 API 地址集中在 `frontend/.env`：

```env
VITE_API_BASE=http://127.0.0.1:8000
```

`.env.example` 和 `frontend/.env.example` 是模板文件，真正运行时读取 `.env`。

## 启动后端

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
```

## 启动前端

另开一个终端：

```powershell
cd frontend
npm install
npm run dev
```

访问 `http://127.0.0.1:5173`。

未配置 `DEEPSEEK_API_KEY` 时，分析报告和问答会使用本地启发式兜底，应用仍可运行。
