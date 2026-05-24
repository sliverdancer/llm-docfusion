"""
Pydantic 数据模型
"""
from pydantic import BaseModel
from typing import Optional, List, Any
from datetime import datetime


# ==================== 文档相关 ====================

class DocumentResponse(BaseModel):
    id: int
    filename: str
    file_type: str
    file_size: int
    status: str
    created_at: datetime
    text_preview: Optional[str] = None

    class Config:
        from_attributes = True


class DocumentDetail(BaseModel):
    id: int
    filename: str
    file_type: str
    file_size: int
    text_content: str
    status: str
    created_at: datetime
    extracted_data: List[dict] = []

    class Config:
        from_attributes = True


# ==================== 提取数据相关 ====================

class ExtractedDataItem(BaseModel):
    id: int
    document_id: int
    category: str
    field_name: str
    field_value: str
    confidence: float
    source_text: str

    class Config:
        from_attributes = True


# ==================== 表格填写相关 ====================

class TableFillRequest(BaseModel):
    template_id: Optional[int] = None


class TableFillResponse(BaseModel):
    id: int
    template_filename: str
    output_filename: str
    fill_data: dict
    response_time: float
    status: str
    created_at: datetime

    class Config:
        from_attributes = True


# ==================== 聊天相关 ====================

class ChatRequest(BaseModel):
    message: str
    session_id: Optional[int] = None


class ChatResponse(BaseModel):
    role: str
    content: str
    created_at: datetime


# ==================== 通用响应 ====================

class SuccessResponse(BaseModel):
    success: bool = True
    message: str = ""
    data: Any = None


class ErrorResponse(BaseModel):
    success: bool = False
    message: str
    detail: Optional[str] = None
