"""
文档解析器包
"""
from pathlib import Path
from typing import Optional


def get_parser(file_path: str):
    """根据文件扩展名获取对应的解析器"""
    ext = Path(file_path).suffix.lower()
    if ext == ".docx":
        from .docx_parser import DocxParser
        return DocxParser()
    elif ext == ".doc":
        from .doc_parser import DocParser
        return DocParser()
    elif ext == ".xlsx":
        from .xlsx_parser import XlsxParser
        return XlsxParser()
    elif ext == ".md":
        from .md_parser import MdParser
        return MdParser()
    elif ext == ".txt":
        from .txt_parser import TxtParser
        return TxtParser()
    elif ext == ".pdf":
        from .pdf_parser import PdfParser
        return PdfParser()
    elif ext in (".png", ".jpg", ".jpeg", ".bmp", ".tiff", ".tif", ".webp"):
        from .image_parser import ImageParser
        return ImageParser()
    else:
        raise ValueError(f"不支持的文件类型: {ext}")
