"""
PDF parser based on PyMuPDF.

Supports:
- native text extraction
- table extraction
- embedded image extraction with OCR
- rendered-clip fallback for noisy embedded images
- OCR fallback for scanned PDFs
"""
from __future__ import annotations

import io
import logging
import os
import tempfile
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_ocr_engine = None


def _get_ocr():
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR

        _ocr_engine = RapidOCR()
    return _ocr_engine


class PdfParser:
    """Parse PDF documents with text, tables, and embedded images."""

    def _max_images_to_process(self, profile: str) -> int:
        if profile == "fast":
            return 4
        if profile == "accurate":
            return 20
        return 10

    def _render_scale(self, profile: str) -> float:
        if profile == "fast":
            return 1.35
        if profile == "accurate":
            return 1.8
        return 1.5

    def _extract_image_dimensions(self, image_bytes: bytes) -> Optional[Tuple[int, int]]:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(image_bytes)) as img:
                return int(img.width), int(img.height)
        except Exception:
            return None

    def _should_parse_image(self, width: int, height: int, profile: str) -> bool:
        area = width * height
        if profile == "fast":
            return width >= 260 and height >= 160 and area >= 60000
        if profile == "accurate":
            return width >= 72 and height >= 45 and area >= 6000
        return width >= 96 and height >= 64 and area >= 10000

    def _parse_image_bytes(self, image_bytes: bytes, image_ext: str, profile: str) -> Dict[str, Any]:
        from .image_parser import ImageParser

        suffix = "." + str(image_ext or "png").lstrip(".")
        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(image_bytes)
                tmp_path = tmp.name
            return ImageParser().parse(tmp_path, profile=profile)
        except Exception as e:
            logger.debug(f"PDF image OCR failed: {e}")
            return {}
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    def _table_quality_score(self, table: Dict[str, Any]) -> float:
        headers = [str(h or "").strip() for h in table.get("headers", []) or []]
        rows = table.get("rows", []) or []
        if not headers and not rows:
            return 0.0

        source = str(table.get("source", "") or "")
        score = 0.0
        if source.startswith("chart_ocr"):
            score += 7.5
        elif source.startswith("grouped_ocr"):
            score += 7.0
        elif source == "pdf_table":
            score += 4.0
        elif source == "grid_ocr":
            score += 0.8

        score += min(sum(1 for h in headers if h), 8) * 0.3
        score += min(len(rows), 24) * 0.16

        flat_cells = [str(cell or "").strip() for row in rows[:8] for cell in row if str(cell or "").strip()]
        if any("GYBRAND" in cell.upper() for cell in flat_cells):
            score -= 4.0
        if any("GYBRAND" in header.upper() for header in headers):
            score -= 3.0

        max_header_len = max((len(h) for h in headers if h), default=0)
        if max_header_len > 20:
            score -= 0.8

        return score

    def _image_result_score(self, parsed: Dict[str, Any]) -> float:
        if not parsed:
            return 0.0

        metadata = parsed.get("metadata", {}) or {}
        tables = parsed.get("tables", []) or []
        text_content = str(parsed.get("text_content", "") or "").strip()
        ocr_items = parsed.get("ocr_items", []) or []

        score = float(metadata.get("ocr_confidence", 0.0) or 0.0) * 2.5
        score += min(len(text_content), 1600) / 350.0
        score += min(len(ocr_items), 220) / 85.0
        score += sum(self._table_quality_score(table) for table in tables)

        image_type = str(metadata.get("image_type", "") or "")
        if image_type in {"chart", "table"}:
            score += 1.2
        return score

    def _has_preferred_tables(self, parsed: Dict[str, Any]) -> bool:
        if not parsed:
            return False
        for table in parsed.get("tables", []) or []:
            source = str(table.get("source", "") or "")
            if source.startswith(("chart_ocr", "grouped_ocr")):
                return True
        return False

    def _should_try_rendered_clip(self, parsed: Dict[str, Any]) -> bool:
        if not parsed:
            return True
        if self._has_preferred_tables(parsed):
            return False

        tables = parsed.get("tables", []) or []
        confidence = float((parsed.get("metadata", {}) or {}).get("ocr_confidence", 0.0) or 0.0)
        if not tables:
            return True
        if confidence < 0.78:
            return True
        if all(str(table.get("source", "") or "") == "grid_ocr" for table in tables):
            return True
        return False

    def _get_image_rect(self, page, xref: int):
        try:
            rects = page.get_image_rects(xref)
        except Exception:
            return None
        if not rects:
            return None
        return max(rects, key=lambda rect: float(rect.width) * float(rect.height))

    def _render_image_clip(self, page, rect, profile: str) -> bytes:
        import fitz

        margin_x = min(12.0, max(float(rect.width) * 0.03, 4.0))
        margin_y = min(12.0, max(float(rect.height) * 0.03, 4.0))
        clip = fitz.Rect(
            max(page.rect.x0, rect.x0 - margin_x),
            max(page.rect.y0, rect.y0 - margin_y),
            min(page.rect.x1, rect.x1 + margin_x),
            min(page.rect.y1, rect.y1 + margin_y),
        )
        pix = page.get_pixmap(matrix=fitz.Matrix(self._render_scale(profile), self._render_scale(profile)), clip=clip, alpha=False)
        return pix.tobytes("png")

    def _parse_pdf_image(self, doc, page, xref: int, profile: str) -> Dict[str, Any]:
        parsed_raw: Dict[str, Any] = {}
        image_ext = "png"

        try:
            extracted = doc.extract_image(xref)
        except Exception as e:
            logger.debug(f"PDF extract_image failed for xref {xref}: {e}")
            extracted = None

        if extracted and extracted.get("image"):
            image_ext = str(extracted.get("ext", "png") or "png")
            dims = self._extract_image_dimensions(extracted["image"])
            if dims and self._should_parse_image(dims[0], dims[1], profile):
                parsed_raw = self._parse_image_bytes(extracted["image"], image_ext, profile)

        parsed_rendered: Dict[str, Any] = {}
        rect = self._get_image_rect(page, xref)
        if rect is not None and self._should_try_rendered_clip(parsed_raw):
            try:
                rendered_bytes = self._render_image_clip(page, rect, profile)
                rendered_dims = self._extract_image_dimensions(rendered_bytes)
                if rendered_dims and self._should_parse_image(rendered_dims[0], rendered_dims[1], profile):
                    parsed_rendered = self._parse_image_bytes(rendered_bytes, "png", profile)
            except Exception as e:
                logger.debug(f"PDF rendered clip OCR failed for xref {xref}: {e}")

        best = parsed_raw
        if self._image_result_score(parsed_rendered) > self._image_result_score(parsed_raw) + 0.35:
            best = parsed_rendered

        if best:
            best.setdefault("metadata", {})
            if best is parsed_rendered and parsed_raw:
                best["metadata"]["pdf_image_strategy"] = "rendered_clip_preferred"
            elif best is parsed_rendered:
                best["metadata"]["pdf_image_strategy"] = "rendered_clip_only"
            else:
                best["metadata"]["pdf_image_strategy"] = "embedded_bytes"
        return best

    def _append_image_result(
        self,
        page_num: int,
        image_index: int,
        image_result: Dict[str, Any],
        result: Dict[str, Any],
        text_parts: List[str],
    ) -> bool:
        image_text = (image_result.get("text_content") or "").strip()
        image_tables = image_result.get("tables", []) or []
        metadata = image_result.get("metadata", {}) or {}
        image_type = metadata.get("image_type", "other")
        is_placeholder = image_text.startswith("[图片文件:") and "未识别到文字" in image_text

        if not image_text and not image_tables:
            return False
        if is_placeholder and not image_tables:
            return False

        result.setdefault("images", []).append({
            "index": image_index,
            "page": page_num,
            "type": image_type,
            "text_content": image_text,
            "tables": image_tables,
            "ocr_items": image_result.get("ocr_items", []) or [],
            "metadata": metadata,
        })

        text_parts.append(f"\n[PDF图片 p{page_num}#{image_index}] 类型: {image_type}")
        if image_text:
            text_parts.append(image_text)

        for table in image_tables:
            headers = table.get("headers", []) or []
            rows = table.get("rows", []) or []
            if not headers and not rows:
                continue

            result["tables"].append({
                "index": len(result["tables"]),
                "headers": headers,
                "rows": rows,
                "raw": [headers] + rows if headers else rows,
                "page": page_num,
                "from_image": True,
                "image_index": image_index,
                "image_type": image_type,
                "source": table.get("source", "image_ocr"),
            })

            text_parts.append(f"[PDF图片表格 p{page_num}#{image_index}]")
            if headers:
                text_parts.append(" | ".join(str(x) for x in headers))
            for row in rows:
                text_parts.append(" | ".join(str(x) for x in row))

        return True

    def parse(self, file_path: str, profile: str = "balanced") -> Dict[str, Any]:
        """Parse a PDF file into text, tables, and embedded image results."""
        import fitz

        try:
            doc = fitz.open(file_path)
        except Exception as e:
            logger.error(f"Unable to open PDF: {e}")
            return {"type": "pdf", "text_content": "", "full_text": "", "tables": [], "images": [], "metadata": {}}

        result: Dict[str, Any] = {
            "type": "pdf",
            "text_content": "",
            "full_text": "",
            "tables": [],
            "images": [],
            "metadata": {
                "page_count": len(doc),
                "title": doc.metadata.get("title", ""),
                "author": doc.metadata.get("author", ""),
                "native_text_char_count": 0,
                "embedded_image_count": 0,
                "rendered_clip_image_count": 0,
                "rendered_clip_preferred_count": 0,
                "full_page_ocr_used": False,
            },
        }

        text_parts: List[str] = []
        image_index = 0
        max_images = self._max_images_to_process(profile)
        native_text_chars = 0

        try:
            for page_idx, page in enumerate(doc):
                page_num = page_idx + 1

                try:
                    page_text = page.get_text("text") or ""
                except Exception:
                    page_text = ""

                if page_text.strip():
                    native_text_chars += len(page_text.strip())
                    text_parts.append(f"[PDF第{page_num}页]")
                    text_parts.append(page_text.strip())

                try:
                    tabs = page.find_tables()
                    for tab in tabs:
                        data = tab.extract()
                        if not data or len(data) < 2:
                            continue
                        headers = [str(h).strip() if h else "" for h in data[0]]
                        rows = []
                        for row in data[1:]:
                            cleaned = [str(c).strip() if c else "" for c in row]
                            if any(cleaned):
                                rows.append(cleaned)
                        if headers and rows:
                            result["tables"].append({
                                "index": len(result["tables"]),
                                "headers": headers,
                                "rows": rows,
                                "raw": [headers] + rows,
                                "page": page_num,
                                "source": "pdf_table",
                            })
                except Exception as e:
                    logger.debug(f"PDF table extraction failed on page {page_num}: {e}")

                if image_index >= max_images:
                    continue

                try:
                    page_images = page.get_images(full=True)
                except Exception as e:
                    logger.debug(f"PDF get_images failed on page {page_num}: {e}")
                    page_images = []

                seen_page_xrefs = set()
                for img_info in page_images:
                    if image_index >= max_images:
                        break

                    xref = int(img_info[0])
                    if xref in seen_page_xrefs:
                        continue
                    seen_page_xrefs.add(xref)

                    parsed_image = self._parse_pdf_image(doc, page, xref, profile)
                    if not parsed_image:
                        continue

                    image_index += 1
                    image_meta = parsed_image.get("metadata", {}) or {}
                    strategy = str(image_meta.get("pdf_image_strategy", "") or "")
                    if strategy in {"rendered_clip_only", "rendered_clip_preferred"}:
                        result["metadata"]["rendered_clip_image_count"] += 1
                    if strategy == "rendered_clip_preferred":
                        result["metadata"]["rendered_clip_preferred_count"] += 1
                    self._append_image_result(page_num, image_index, parsed_image, result, text_parts)

            text_content = "\n\n".join(part for part in text_parts if part)
            if not text_content.strip():
                logger.info("PDF has no extractable text blocks, falling back to full-page OCR...")
                text_content = self._ocr_pdf(doc)
                result["metadata"]["full_page_ocr_used"] = True

            result["text_content"] = text_content
            result["full_text"] = text_content
            result["metadata"]["embedded_image_count"] = len(result.get("images", []))
            result["metadata"]["native_text_char_count"] = native_text_chars

            logger.info(
                f"PDF parsed: text={len(text_content)} chars, tables={len(result['tables'])}, "
                f"images={len(result['images'])}, pages={result['metadata']['page_count']}"
            )
            return result
        finally:
            doc.close()

    def _ocr_pdf(self, doc) -> str:
        """OCR each page for scanned PDFs."""
        import numpy as np
        from PIL import Image

        ocr = _get_ocr()
        all_text = []

        max_pages = min(len(doc), 30)
        for page_num in range(max_pages):
            page = doc[page_num]
            pix = page.get_pixmap(dpi=200)
            img = Image.open(io.BytesIO(pix.tobytes("png")))
            img_array = np.array(img)

            result, _ = ocr(img_array)
            if result:
                page_text = "\n".join([line[1] for line in result])
                if page_text.strip():
                    all_text.append(f"--- 第{page_num + 1}页 ---\n{page_text.strip()}")

        if len(doc) > max_pages:
            all_text.append(f"\n...(仅 OCR 前 {max_pages} 页，共 {len(doc)} 页)...")

        return "\n\n".join(all_text)
