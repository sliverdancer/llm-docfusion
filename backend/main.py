"""
DocFusion FastAPI entrypoint.
"""
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from database import init_db
from routers import chat, doc_ops, documents, tables

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)

init_db()

FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"

app = FastAPI(
    title="DocFusion Document Intelligence",
    description="Document understanding and multi-source fusion system.",
    version="1.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(documents.router)
app.include_router(tables.router)
app.include_router(chat.router)
app.include_router(doc_ops.router)


@app.get("/api/health")
async def health_check():
    return {"status": "ok", "service": "DocFusion"}


@app.get("/api/stats")
async def get_stats():
    from database import Document, ExtractedData, SessionLocal, TableFillRecord

    db = SessionLocal()
    try:
        doc_count = db.query(Document).filter(Document.is_current == True).count()  # noqa: E712
        extracted_docs = (
            db.query(Document)
            .filter(Document.is_current == True, Document.status == "extracted")  # noqa: E712
            .count()
        )
        extracted_count = (
            db.query(ExtractedData)
            .join(Document, ExtractedData.document_id == Document.id)
            .filter(Document.is_current == True)  # noqa: E712
            .count()
        )
        fill_count = db.query(TableFillRecord).count()
        return {
            "success": True,
            "data": {
                "total_documents": doc_count,
                "extracted_documents": extracted_docs,
                "total_extracted_data": extracted_count,
                "total_table_fills": fill_count,
            },
        }
    finally:
        db.close()


if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="static-assets")

    @app.get("/{full_path:path}")
    async def serve_frontend(request: Request, full_path: str):
        file_path = FRONTEND_DIST / full_path
        if full_path and file_path.exists() and file_path.is_file():
            return FileResponse(str(file_path))
        return FileResponse(str(FRONTEND_DIST / "index.html"))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)

