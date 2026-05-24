# LLM DocFusion

[English](README.md) | [简体中文](README.zh-CN.md)

LLM DocFusion is an LLM-powered document understanding and multi-source data fusion system. It provides a local web application for document parsing, information extraction, document Q&A, template-based table filling, and document editing workflows.

## Preview

Screenshots and demo videos are intentionally left as placeholders before the first public release assets are finalized.

### Screenshots

| Dashboard | Document Extraction | Template Filling |
| --- | --- | --- |
| `docs/media/screenshots/dashboard.png` | `docs/media/screenshots/extraction.png` | `docs/media/screenshots/template-fill.png` |

### Demo Video

Add the project demo video link here after uploading it to GitHub Releases or another public video host:

```text
Demo video: TODO
```

## Features

- Parse common document formats, including `.doc`, `.docx`, `.xlsx`, `.md`, `.txt`, `.pdf`, and common image formats.
- Extract structured information from uploaded documents.
- Browse, search, and reuse extracted document data.
- Ask questions over uploaded and extracted document content.
- Fill Excel or Word templates from one or more source documents.
- Import, edit, operate on, and export rich-text documents.
- Run locally with FastAPI, React, and SQLite.

## Tech Stack

- Backend: Python, FastAPI, SQLAlchemy, SQLite, OpenAI-compatible SDK
- Frontend: Vite, React, Ant Design, TipTap
- Document processing: python-docx, openpyxl, PyMuPDF, Pillow, OCR dependencies
- Runtime: Python 3.10+, Node.js 18+

## Project Structure

```text
.
├── backend/                 # FastAPI service, parsers, routers, and document services
├── frontend/                # Vite + React frontend
├── examples/                # Public demo files for extraction and template filling
├── docs/media/              # Placeholder location for screenshots and demo media
├── API_KEY_SETUP.md         # API key configuration notes
├── start_demo.bat           # Windows one-click demo startup script
├── .env.example             # Environment variable template
├── CONTRIBUTING.md
├── SECURITY.md
├── CHANGELOG.md
├── LICENSE
└── README.md
```

## Environment Variables

Copy `.env.example` and configure the variables as needed. The backend reads environment variables from the system environment by default. You can also set them temporarily in the current terminal session.

Key variables:

```env
LLM_API_KEY=
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat
LLM_REASONER_MODEL=deepseek-reasoner

LLM_EXTRACT_API_KEY=
LLM_EXTRACT_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_EXTRACT_MODEL=qwen3.5-flash
```

Without an API key, the basic application can still start, but LLM-powered extraction, Q&A, and document operations may be unavailable.

See [API_KEY_SETUP.md](API_KEY_SETUP.md) for more details.

## Getting Started

### Windows Quick Start

```bat
start_demo.bat
```

The script checks Python, npm, dependencies, frontend build output, and then starts the backend service. The default URL is:

```text
http://localhost:8000
```

### Manual Startup

Backend:

```powershell
cd backend
python -m pip install -r requirements.txt
python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

Frontend development server:

```powershell
cd frontend
npm install
npm run dev
```

The frontend dev server runs at `http://localhost:3000` by default and proxies `/api` requests to the backend through Vite.

## Demo Samples

The `examples/` directory contains public demo files:

- `01_extraction_qa`: upload documents, extract information, browse data, and run document Q&A.
- `02_standard_template_fill`: fill a standard spreadsheet template from a source document.
- `03_city_person_template_fill`: map person-profile text into a structured spreadsheet template.
- `04_advanced_comprehensive`: test longer documents, multiple fields, and comprehensive template filling.

## Development Notes

- `backend/data.db` is a runtime SQLite database and is not committed.
- `backend/uploads/` and `backend/outputs/` are local runtime directories. Only README placeholders are kept.
- `frontend/dist/` and `frontend/node_modules/` are generated or installed artifacts and are not committed.
- Competition deliverables and large demo videos are not included in the repository. Use GitHub Releases, external links, or a separate archive if needed.
- The default configuration is intended for local demos. For production deployment, restrict CORS, file upload limits, and API key management.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.
