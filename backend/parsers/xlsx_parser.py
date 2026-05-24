"""
XLSX parser with compatibility fallback for OOXML Strict workbooks.
"""
import os
import tempfile
import zipfile
from typing import Any, Dict, List, Optional

import openpyxl


class XlsxParser:
    """Parse Excel files and extract sheet/table data."""

    _FULL_TEXT_PREVIEW_ROW_LIMIT = 24
    _FULL_TEXT_PREVIEW_CELL_LIMIT = 12
    _STRICT_NAMESPACE_REPLACEMENTS = (
        (
            b"http://purl.oclc.org/ooxml/spreadsheetml/main",
            b"http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        ),
        (
            b"http://purl.oclc.org/ooxml/officeDocument/relationships",
            b"http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        ),
    )

    def _is_numeric_like(self, value: str) -> bool:
        text = str(value or "").strip().replace(",", "").replace("%", "")
        if not text:
            return False
        try:
            float(text)
            return True
        except ValueError:
            return False

    def _repair_strict_ooxml_package(self, file_path: str) -> Optional[str]:
        try:
            with zipfile.ZipFile(file_path, "r") as zin:
                temp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
                temp.close()
                repaired_path = temp.name
                with zipfile.ZipFile(repaired_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                    for item in zin.infolist():
                        payload = zin.read(item.filename)
                        lower_name = item.filename.lower()
                        if lower_name.endswith(".xml") or lower_name.endswith(".rels"):
                            for src, dst in self._STRICT_NAMESPACE_REPLACEMENTS:
                                payload = payload.replace(src, dst)
                        zout.writestr(item, payload)
                return repaired_path
        except Exception:
            return None

    def _load_workbook_with_repair(self, file_path: str, data_only: bool = True):
        repaired_path = None
        last_error: Optional[Exception] = None
        try:
            wb = openpyxl.load_workbook(file_path, data_only=data_only)
            if wb.sheetnames:
                return wb, repaired_path
            wb.close()
            last_error = ValueError("Workbook opened without visible sheets")
        except Exception as exc:
            last_error = exc

        repaired_path = self._repair_strict_ooxml_package(file_path)
        if not repaired_path:
            if last_error is not None:
                raise last_error
            raise ValueError(f"Unable to repair workbook: {file_path}")

        wb = openpyxl.load_workbook(repaired_path, data_only=data_only)
        return wb, repaired_path

    def _close_workbook(self, wb, repaired_path: Optional[str]) -> None:
        try:
            wb.close()
        finally:
            if repaired_path and os.path.exists(repaired_path):
                try:
                    os.remove(repaired_path)
                except OSError:
                    pass

    def _choose_horizontal_header_row(self, ws) -> int:
        first_non_empty = 0
        best_row = 0
        best_score = float("-inf")

        merged_title_rows = set()
        try:
            for merged in ws.merged_cells.ranges:
                if merged.min_row == merged.max_row and merged.max_col > merged.min_col:
                    merged_title_rows.add(merged.min_row - 1)
        except Exception:
            pass

        rows_cache: List[List[str]] = []
        for row in ws.iter_rows(values_only=True):
            rows_cache.append([str(cell) if cell is not None else "" for cell in row])

        for r_idx, row_data in enumerate(rows_cache[:15]):
            non_empty = [(c_idx, str(v).strip()) for c_idx, v in enumerate(row_data) if str(v).strip()]
            if not non_empty:
                continue

            if best_score == float("-inf"):
                first_non_empty = r_idx

            non_empty_count = len(non_empty)
            text_like_count = sum(1 for _, v in non_empty if not self._is_numeric_like(v))
            next_counts = [
                sum(1 for cell in future_row if str(cell).strip())
                for future_row in rows_cache[r_idx + 1:r_idx + 4]
            ]

            score = 0.0
            score += min(non_empty_count, 8) * 3.0
            score += text_like_count * 1.2
            if non_empty_count == 1:
                score -= 6.0
                if len(non_empty[0][1]) >= 8:
                    score -= 2.0
            if r_idx in merged_title_rows:
                score -= 5.0
            if next_counts:
                score += min(2.0, sum(1 for cnt in next_counts if cnt <= non_empty_count) * 0.8)

            if score > best_score:
                best_score = score
                best_row = r_idx

        return best_row if best_score != float("-inf") else first_non_empty

    def _build_sheet_preview_lines(self, sheet_name: str, headers: List[str], rows: List[List[str]]) -> List[str]:
        preview_lines = [f"\n## 工作表: {sheet_name}"]
        normalized_headers = [str(cell or "").strip() for cell in headers]
        if normalized_headers:
            preview_lines.append("表头: " + " | ".join(normalized_headers[: self._FULL_TEXT_PREVIEW_CELL_LIMIT]))

        row_count = len(rows)
        if row_count:
            preview_lines.append(f"数据行数: {row_count}")

        preview_limit = min(row_count, self._FULL_TEXT_PREVIEW_ROW_LIMIT)
        for row_idx in range(preview_limit):
            row = rows[row_idx]
            limited_cells = [str(cell or "").strip() for cell in row[: self._FULL_TEXT_PREVIEW_CELL_LIMIT]]
            if any(limited_cells):
                preview_lines.append(" | ".join(limited_cells))

        if row_count > preview_limit:
            preview_lines.append(f"... 其余 {row_count - preview_limit} 行已省略")

        return preview_lines

    def parse(self, file_path: str) -> Dict[str, Any]:
        wb, repaired_path = self._load_workbook_with_repair(file_path, data_only=True)
        try:
            result = {
                "type": "xlsx",
                "sheets": [],
                "full_text": "",
                "tables": [],
            }

            full_text_parts: List[str] = []

            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                header_row = self._choose_horizontal_header_row(ws)
                sheet_data = {
                    "name": sheet_name,
                    "headers": [],
                    "rows": [],
                    "raw": [],
                }

                for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
                    row_data = [str(cell) if cell is not None else "" for cell in row]

                    if not any(cell.strip() for cell in row_data):
                        continue

                    sheet_data["raw"].append(row_data)

                    if r_idx == header_row:
                        sheet_data["headers"] = row_data
                    elif r_idx > header_row:
                        sheet_data["rows"].append(row_data)

                result["sheets"].append(sheet_data)
                result["tables"].append(
                    {
                        "index": len(result["tables"]),
                        "sheet_name": sheet_name,
                        "headers": sheet_data["headers"],
                        "rows": sheet_data["rows"],
                        "raw": sheet_data["raw"],
                    }
                )
                full_text_parts.extend(
                    self._build_sheet_preview_lines(
                        sheet_name,
                        sheet_data["headers"],
                        sheet_data["rows"],
                    )
                )

            result["full_text"] = "\n".join(full_text_parts)
            return result
        finally:
            self._close_workbook(wb, repaired_path)

    def _detect_orientation(self, ws) -> str:
        all_rows = []
        for row in ws.iter_rows(values_only=True):
            row_data = [str(cell) if cell is not None else "" for cell in row]
            if any(cell.strip() for cell in row_data):
                all_rows.append(row_data)

        if not all_rows:
            return "horizontal"

        num_rows = len(all_rows)
        num_cols = max(len(r) for r in all_rows) if all_rows else 0

        if num_rows <= 1:
            return "horizontal"

        first_col_all_text = True
        first_col_count = 0
        for row in all_rows:
            if row and row[0].strip():
                first_col_count += 1
                try:
                    float(row[0].strip())
                    first_col_all_text = False
                except ValueError:
                    pass

        first_row = all_rows[0]
        first_row_text_count = sum(1 for c in first_row if c.strip())

        if num_cols <= 3 and num_rows >= 3 and first_col_all_text and first_col_count >= num_rows * 0.8:
            return "vertical"

        if num_rows <= 3 and first_row_text_count >= 3:
            return "horizontal"

        return "horizontal"

    def get_template_structure(self, file_path: str) -> Dict[str, Any]:
        wb, repaired_path = self._load_workbook_with_repair(file_path, data_only=False)
        try:
            template = {
                "type": "xlsx_template",
                "sheets": [],
                "fields": [],
            }

            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                orientation = self._detect_orientation(ws)

                sheet_info = {
                    "name": sheet_name,
                    "headers": [],
                    "header_row": 0,
                    "data_rows_count": 0,
                    "rows": [],
                    "max_row": ws.max_row,
                    "max_col": ws.max_column,
                    "orientation": orientation,
                }

                if orientation == "vertical":
                    vertical_fields = []
                    for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
                        row_data = [str(cell) if cell is not None else "" for cell in row]
                        if row_data and row_data[0].strip():
                            vertical_fields.append({"row": r_idx, "col": 0, "name": row_data[0].strip()})
                        sheet_info["rows"].append(row_data)

                    sheet_info["headers"] = vertical_fields
                    sheet_info["data_rows_count"] = len(vertical_fields)
                else:
                    header_row = self._choose_horizontal_header_row(ws)
                    data_row_count = 0

                    for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
                        row_data = [str(cell) if cell is not None else "" for cell in row]
                        if r_idx < header_row:
                            continue
                        if r_idx == header_row:
                            sheet_info["headers"] = [
                                {"col": c, "name": v.strip()}
                                for c, v in enumerate(row_data)
                                if v.strip()
                            ]
                            sheet_info["header_row"] = r_idx
                        else:
                            data_row_count += 1
                        sheet_info["rows"].append(row_data)

                    sheet_info["data_rows_count"] = data_row_count

                template["sheets"].append(sheet_info)
                for header in sheet_info["headers"]:
                    template["fields"].append(header["name"])

            return template
        finally:
            self._close_workbook(wb, repaired_path)
