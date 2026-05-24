# 基于大语言模型的文档理解与多源数据融合系统

English alias: **DocFusion**

基于大语言模型的文档理解与多源数据融合系统（DocFusion）是一个面向文档理解、信息抽取、智能问答和模板填表的本地 Web 应用。项目由 FastAPI 后端和 Vite + React 前端组成，支持上传文本、Word、Excel、PDF 与图片等文件，结合大语言模型完成结构化抽取、跨文档问答、表格自动填充和文档编辑操作。

DocFusion is an LLM-powered document understanding and multi-source data fusion system. It is a local web application for document understanding, information extraction, intelligent Q&A, and template-based table filling. It combines a FastAPI backend with a Vite + React frontend, and supports text, Word, Excel, PDF, and image files. With LLM integration, it can extract structured information, answer questions across documents, fill spreadsheet templates, and assist document editing.

## 功能特性 / Features

- 多格式文档解析：支持 `.doc`、`.docx`、`.xlsx`、`.md`、`.txt`、`.pdf`、常见图片格式。
- 智能信息抽取：从上传文档中抽取结构化字段，并提供数据浏览与搜索。
- 多源文档问答：基于已上传与已抽取内容进行上下文问答。
- 模板表格填充：将文档中的信息自动回填到 Excel 或 Word 模板。
- 文档编辑与导出：支持导入文档、富文本编辑、文档操作与导出。
- 本地 SQLite 存储：默认使用本地数据库，便于演示和轻量部署。

- Multi-format parsing for `.doc`, `.docx`, `.xlsx`, `.md`, `.txt`, `.pdf`, and common image formats.
- Intelligent extraction of structured fields from uploaded documents.
- Multi-source Q&A over uploaded and extracted content.
- Template-based filling for Excel and Word files.
- Document import, rich-text editing, document operations, and export.
- Local SQLite storage for demos and lightweight deployments.

## 技术栈 / Tech Stack

- Backend: Python, FastAPI, SQLAlchemy, SQLite, OpenAI-compatible SDK
- Frontend: Vite, React, Ant Design, TipTap
- Document processing: python-docx, openpyxl, PyMuPDF, Pillow, OCR dependencies
- Runtime: Python 3.10+, Node.js 18+

## 项目结构 / Project Structure

```text
.
├── backend/                  # FastAPI service, parsers, routers, and document services
├── frontend/                 # Vite + React frontend
├── 演示样例文件/              # Public demo files for extraction and table filling
├── start_demo.bat            # Windows one-click demo startup script
├── LLM_API_KEY配置说明.txt    # API key configuration notes
├── .env.example              # Environment variable template
├── .gitignore
├── LICENSE
└── README.md
```

## 环境变量 / Environment Variables

复制 `.env.example`，按需配置环境变量。后端默认读取系统环境变量；也可以在当前终端中临时设置。

Copy `.env.example` and configure the variables as needed. The backend reads environment variables from the system environment by default. You can also set them temporarily in the current terminal session.

主要变量 / Key variables:

```env
LLM_API_KEY=
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat
LLM_REASONER_MODEL=deepseek-reasoner

LLM_EXTRACT_API_KEY=
LLM_EXTRACT_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_EXTRACT_MODEL=qwen3.5-flash
```

未配置 API Key 时，基础页面仍可启动，但依赖大模型的智能抽取、问答和文档操作能力可能不可用。

Without an API key, the basic application can still start, but LLM-powered extraction, Q&A, and document operations may be unavailable.

## 安装运行 / Getting Started

### Windows 快速启动 / Windows quick start

```bat
start_demo.bat
```

脚本会检查 Python、npm、前后端依赖、前端构建产物，并启动后端服务。默认访问地址：

The script checks Python, npm, dependencies, frontend build output, and then starts the backend service. The default URL is:

```text
http://localhost:8000
```

### 手动启动 / Manual startup

后端 / Backend:

```powershell
cd backend
python -m pip install -r requirements.txt
python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

前端开发服务 / Frontend dev server:

```powershell
cd frontend
npm install
npm run dev
```

前端开发服务默认运行在 `http://localhost:3000`，并通过 Vite 代理访问后端 `/api`。

The frontend dev server runs at `http://localhost:3000` by default and proxies `/api` requests to the backend through Vite.

## 演示样例 / Demo Samples

`演示样例文件/` 目录包含用于本地演示的公开样例：

The `演示样例文件/` directory contains public demo samples:

- `01_信息提取与问答`：用于文档上传、信息抽取、数据浏览和智能问答。
- `02_标准模板填表`：用于源文档到标准模板表格的自动填充。
- `03_城市人物模板填表`：用于人物信息类文本到表格模板的结构化回写。
- `04_进阶综合样例`：用于长文档、多字段和综合模板填表示例。

## 开发说明 / Development Notes

- `backend/data.db` 是运行时数据库，不提交到 Git。
- `backend/uploads/` 和 `backend/outputs/` 用于本地上传与生成结果，只保留说明文件。
- `frontend/dist/` 和 `frontend/node_modules/` 可重新生成，不提交到 Git。
- 根目录比赛交付物和演示视频不纳入开源仓库，建议通过 Release、外部链接或独立归档提供。
- 当前配置适合本地演示；生产部署时建议收紧 CORS、文件上传限制和 API Key 管理策略。

- `backend/data.db` is a runtime database and is not committed.
- `backend/uploads/` and `backend/outputs/` are local runtime directories; only placeholder notes are kept.
- `frontend/dist/` and `frontend/node_modules/` are generated or installed artifacts and are not committed.
- Competition deliverables and demo videos are not included in the open-source repository. Use GitHub Releases, external links, or a separate archive if needed.
- The default configuration is intended for local demos. For production deployment, restrict CORS, file upload limits, and API key management.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.
