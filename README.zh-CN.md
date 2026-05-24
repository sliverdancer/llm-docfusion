# LLM DocFusion

[English](README.md) | [简体中文](README.zh-CN.md)

LLM DocFusion 是一个基于大语言模型的文档理解与多源数据融合系统，提供本地 Web 应用能力，用于文档解析、信息抽取、文档问答、模板填表和文档编辑工作流。

## 预览

截图和演示视频会在公开发布素材确认后补充。当前先预留位置，便于后续直接添加。

### 运行截图

| 仪表盘 | 文档抽取 | 模板填表 |
| --- | --- | --- |
| `docs/media/screenshots/dashboard.png` | `docs/media/screenshots/extraction.png` | `docs/media/screenshots/template-fill.png` |

### 演示视频

将演示视频上传到 GitHub Releases 或其他公开视频平台后，在这里补充链接：

```text
Demo video: TODO
```

## 功能特性

- 支持解析 `.doc`、`.docx`、`.xlsx`、`.md`、`.txt`、`.pdf` 和常见图片格式。
- 从上传文档中抽取结构化信息。
- 浏览、搜索和复用已抽取的文档数据。
- 基于上传文档和抽取结果进行文档问答。
- 将一个或多个源文档中的信息填充到 Excel 或 Word 模板。
- 支持富文本文档导入、编辑、智能操作和导出。
- 基于 FastAPI、React 和 SQLite 本地运行，适合演示和轻量部署。

## 技术栈

- 后端：Python、FastAPI、SQLAlchemy、SQLite、OpenAI-compatible SDK
- 前端：Vite、React、Ant Design、TipTap
- 文档处理：python-docx、openpyxl、PyMuPDF、Pillow、OCR 相关依赖
- 运行环境：Python 3.10+、Node.js 18+

## 项目结构

```text
.
├── backend/                 # FastAPI 服务、解析器、路由和文档处理服务
├── frontend/                # Vite + React 前端
├── examples/                # 用于抽取和模板填表的公开演示文件
├── docs/media/              # 截图和演示媒体占位目录
├── API_KEY_SETUP.md         # API Key 配置说明
├── start_demo.bat           # Windows 一键演示启动脚本
├── .env.example             # 环境变量模板
├── CONTRIBUTING.md
├── SECURITY.md
├── CHANGELOG.md
├── LICENSE
└── README.md
```

## 环境变量

复制 `.env.example` 并按需配置。后端默认从系统环境变量读取配置，也可以在当前终端中临时设置。

主要变量：

```env
LLM_API_KEY=
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat
LLM_REASONER_MODEL=deepseek-reasoner

LLM_EXTRACT_API_KEY=
LLM_EXTRACT_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_EXTRACT_MODEL=qwen3.5-flash
```

未配置 API Key 时，基础应用仍可启动，但依赖大模型的抽取、问答和文档操作能力可能不可用。

更多说明见 [API_KEY_SETUP.md](API_KEY_SETUP.md)。

## 快速开始

### Windows 一键启动

```bat
start_demo.bat
```

脚本会检查 Python、npm、依赖安装状态、前端构建产物，并启动后端服务。默认访问地址：

```text
http://localhost:8000
```

### 手动启动

后端：

```powershell
cd backend
python -m pip install -r requirements.txt
python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

前端开发服务：

```powershell
cd frontend
npm install
npm run dev
```

前端开发服务默认运行在 `http://localhost:3000`，并通过 Vite 将 `/api` 请求代理到后端。

## 演示样例

`examples/` 目录包含公开演示文件：

- `01_extraction_qa`：上传文档、抽取信息、浏览数据并进行文档问答。
- `02_standard_template_fill`：从源文档填充标准电子表格模板。
- `03_city_person_template_fill`：将城市人物介绍文本映射到结构化表格模板。
- `04_advanced_comprehensive`：测试长文档、多字段和综合模板填表。

## 开发说明

- `backend/data.db` 是运行时 SQLite 数据库，不提交到 Git。
- `backend/uploads/` 和 `backend/outputs/` 是本地运行目录，只保留 README 占位文件。
- `frontend/dist/` 和 `frontend/node_modules/` 是生成或安装产物，不提交到 Git。
- 比赛交付物和大型演示视频不包含在仓库中。需要发布时建议使用 GitHub Releases、外部链接或独立归档。
- 默认配置适合本地演示。生产部署时请收紧 CORS、配置文件上传限制，并使用更安全的 API Key 管理方式。

## License

本项目基于 MIT License 开源。详见 [LICENSE](LICENSE)。
