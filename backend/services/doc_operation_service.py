"""
文档智能操作服务
"""
import logging
from typing import Dict, Any
from sqlalchemy.orm import Session

from database import Document, ExtractedData
from services.llm_service import llm_service

logger = logging.getLogger(__name__)


class DocOperationService:
    """文档智能操作服务 — 自然语言指令处理"""

    def execute_operation(self, db: Session, instruction: str, document_id: int = None) -> Dict[str, Any]:
        """根据自然语言指令执行文档操作"""

        # 获取文档内容
        doc_content = ""
        if document_id:
            doc = db.query(Document).filter(Document.id == document_id, Document.is_current == True).first()  # noqa: E712
            if doc:
                doc_content = doc.text_content or ""

        # 解析指令
        operation = llm_service.parse_document_operation(instruction, doc_content)
        op_type = operation.get("operation", "unknown")

        # 根据操作类型执行
        if op_type == "extract":
            return self._handle_extract(db, operation, document_id, doc_content)
        elif op_type == "summarize":
            return self._handle_summarize(operation, doc_content)
        elif op_type == "search":
            return self._handle_search(db, operation)
        elif op_type == "analyze":
            return self._handle_analyze(db, operation, doc_content)
        else:
            return self._handle_generic(operation, instruction, doc_content)

    def _handle_extract(self, db: Session, operation: Dict, doc_id: int, content: str) -> Dict:
        """处理提取操作"""
        target = operation.get("target", "")
        prompt = f"从以下文档中提取关于'{target}'的信息：\n\n{content[:5000]}"
        result = llm_service.chat(prompt)
        return {"type": "extract", "result": result}

    def _handle_summarize(self, operation: Dict, content: str) -> Dict:
        """处理摘要操作"""
        prompt = f"请对以下文档进行摘要：\n\n{content[:5000]}"
        result = llm_service.chat(prompt)
        return {"type": "summarize", "result": result}

    def _handle_search(self, db: Session, operation: Dict) -> Dict:
        """处理搜索操作"""
        target = operation.get("target", "")
        # 在提取数据中搜索
        results = db.query(ExtractedData).filter(
            ExtractedData.field_name.contains(target) |
            ExtractedData.field_value.contains(target) |
            ExtractedData.category.contains(target)
        ).limit(20).all()

        items = [{
            "field_name": r.field_name,
            "field_value": r.field_value,
            "category": r.category
        } for r in results]

        return {"type": "search", "result": items, "count": len(items)}

    def _handle_analyze(self, db: Session, operation: Dict, content: str) -> Dict:
        """处理分析操作"""
        prompt = f"请分析以下文档内容：\n\n{content[:5000]}"
        result = llm_service.chat(prompt)
        return {"type": "analyze", "result": result}

    def _handle_generic(self, operation: Dict, instruction: str, content: str) -> Dict:
        """处理通用操作"""
        prompt = f"用户指令：{instruction}\n\n文档内容：\n{content[:5000]}"
        result = llm_service.chat(prompt)
        return {"type": "generic", "result": result}


doc_operation_service = DocOperationService()
