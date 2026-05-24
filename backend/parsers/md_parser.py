"""
Markdown 文档解析器
"""
import re
from typing import Dict, Any


class MdParser:
    """解析 Markdown 文件"""

    def parse(self, file_path: str) -> Dict[str, Any]:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()

        result = {
            "type": "md",
            "full_text": content,
            "structure": [],
            "tables": [],
            "paragraphs": []
        }

        lines = content.split("\n")
        current_section = ""
        current_text = []

        for line in lines:
            stripped = line.strip()

            # 识别标题
            heading_match = re.match(r'^(#{1,6})\s+(.+)', stripped)
            if heading_match:
                # 保存上一段落
                if current_text:
                    result["paragraphs"].append({
                        "section": current_section,
                        "text": "\n".join(current_text)
                    })
                    current_text = []

                level = len(heading_match.group(1))
                title = heading_match.group(2).strip()
                result["structure"].append({"level": level, "title": title})
                current_section = title
                continue

            # 识别表格
            if "|" in stripped and not stripped.startswith("```"):
                # 简单表格解析
                cells = [c.strip() for c in stripped.split("|") if c.strip()]
                if cells and not all(c.replace("-", "").replace(":", "") == "" for c in cells):
                    if not result["tables"] or result["tables"][-1].get("_closed"):
                        result["tables"].append({"headers": cells, "rows": [], "_closed": False})
                    else:
                        result["tables"][-1]["rows"].append(cells)
                continue
            else:
                # 关闭当前表格
                if result["tables"] and not result["tables"][-1].get("_closed"):
                    result["tables"][-1]["_closed"] = True

            if stripped:
                current_text.append(stripped)

        # 最后一段
        if current_text:
            result["paragraphs"].append({
                "section": current_section,
                "text": "\n".join(current_text)
            })

        # 清理表格的 _closed 标记
        for t in result["tables"]:
            t.pop("_closed", None)

        return result
