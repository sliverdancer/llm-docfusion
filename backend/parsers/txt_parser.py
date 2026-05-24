"""
TXT 文本解析器
"""
import re
from typing import Dict, Any


class TxtParser:
    """解析纯文本文件"""

    def parse(self, file_path: str) -> Dict[str, Any]:
        # 尝试多种编码
        content = ""
        for encoding in ["utf-8", "gbk", "gb2312", "latin-1"]:
            try:
                with open(file_path, "r", encoding=encoding) as f:
                    content = f.read()
                break
            except (UnicodeDecodeError, UnicodeError):
                continue

        result = {
            "type": "txt",
            "full_text": content,
            "structure": [],
            "paragraphs": []
        }

        # 按段落分割（以空行分隔）
        paragraphs = re.split(r'\n\s*\n', content)
        for i, para in enumerate(paragraphs):
            text = para.strip()
            if text:
                result["paragraphs"].append({
                    "index": i,
                    "text": text
                })

        return result
