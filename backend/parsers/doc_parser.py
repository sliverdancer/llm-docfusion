"""
Legacy .doc parser with best-effort conversion.

Preferred path on Windows:
- convert .doc -> .docx via Microsoft Word COM
- then reuse DocxParser

Fallbacks:
- RTF content stored with .doc extension
- OOXML content misnamed as .doc
- lightweight binary text recovery
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional


def _looks_like_zip_docx(raw: bytes) -> bool:
    return raw.startswith(b"PK")


def _looks_like_rtf(raw: bytes) -> bool:
    return raw.lstrip().startswith(b"{\\rtf")


def _decode_rtf(raw: bytes) -> str:
    text = raw.decode("latin1", errors="ignore")
    text = re.sub(
        r"\\u(-?\d+)\??",
        lambda m: chr(int(m.group(1)) if int(m.group(1)) >= 0 else int(m.group(1)) + 65536),
        text,
    )
    text = re.sub(
        r"\\'([0-9a-fA-F]{2})",
        lambda m: bytes.fromhex(m.group(1)).decode("cp936", errors="ignore"),
        text,
    )
    text = text.replace("\\par", "\n").replace("\\line", "\n").replace("\\tab", "\t")
    text = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", text)
    text = text.replace("{", "").replace("}", "")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_binary_text_fallback(file_path: str) -> str:
    raw = Path(file_path).read_bytes()
    fragments = []

    utf16_chunks = re.findall(rb"(?:[\x20-\x7E]\x00|[\x80-\xFF][\x00-\xFF]){12,}", raw)
    for chunk in utf16_chunks[:200]:
        try:
            text = chunk.decode("utf-16le", errors="ignore")
        except Exception:
            continue
        text = re.sub(r"[^\w\u4e00-\u9fff\s，。；：,.%()\-/]", "", text)
        if len(text.strip()) >= 12:
            fragments.append(text.strip())

    ascii_chunks = re.findall(rb"[\x20-\x7E]{20,}", raw)
    for chunk in ascii_chunks[:200]:
        text = chunk.decode("latin1", errors="ignore").strip()
        if len(text) >= 20 and any(ch.isalpha() for ch in text):
            fragments.append(text)

    seen = set()
    deduped = []
    for frag in fragments:
        if frag in seen:
            continue
        seen.add(frag)
        deduped.append(frag)

    return "\n".join(deduped[:200]).strip()


class DocParser:
    """Best-effort parser for legacy .doc files."""

    def _make_temp_path(self, suffix: str) -> str:
        fd, path = tempfile.mkstemp(suffix=suffix)
        os.close(fd)
        return path

    def _convert_with_word(self, file_path: str, target_suffix: str = ".docx") -> Optional[str]:
        try:
            import pythoncom
            from win32com import client
        except Exception:
            return None

        pythoncom.CoInitialize()
        word = None
        doc = None
        out_path = self._make_temp_path(target_suffix)
        try:
            word = client.DispatchEx("Word.Application")
            word.Visible = False
            word.DisplayAlerts = 0

            doc = word.Documents.Open(os.path.abspath(file_path), False, True, False)
            format_map = {
                ".docx": 16,  # wdFormatXMLDocument
                ".pdf": 17,   # wdFormatPDF
            }
            doc.SaveAs(os.path.abspath(out_path), FileFormat=format_map[target_suffix])
            return out_path
        except Exception:
            if os.path.exists(out_path):
                try:
                    os.remove(out_path)
                except Exception:
                    pass
            return None
        finally:
            if doc is not None:
                try:
                    doc.Close(False)
                except Exception:
                    pass
            if word is not None:
                try:
                    word.Quit()
                except Exception:
                    pass
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    def _parse_via_docx(self, docx_path: str, profile: str) -> Dict[str, Any]:
        from .docx_parser import DocxParser

        parsed = DocxParser().parse(docx_path, profile=profile)
        parsed["type"] = "doc"
        parsed.setdefault("metadata", {})
        parsed["metadata"]["converted_from"] = ".doc"
        parsed["metadata"]["conversion_strategy"] = "word_com_docx"
        return parsed

    def _parse_via_pdf(self, pdf_path: str, profile: str) -> Dict[str, Any]:
        from .pdf_parser import PdfParser

        parsed = PdfParser().parse(pdf_path, profile=profile)
        parsed["type"] = "doc"
        parsed.setdefault("metadata", {})
        parsed["metadata"]["converted_from"] = ".doc"
        parsed["metadata"]["conversion_strategy"] = "word_com_pdf"
        return parsed

    def parse(self, file_path: str, profile: str = "balanced") -> Dict[str, Any]:
        raw_head = Path(file_path).read_bytes()[:4096]

        if _looks_like_zip_docx(raw_head):
            tmp_docx = self._make_temp_path(".docx")
            try:
                Path(tmp_docx).write_bytes(Path(file_path).read_bytes())
                parsed = self._parse_via_docx(tmp_docx, profile)
                parsed.setdefault("metadata", {})
                parsed["metadata"]["conversion_strategy"] = "renamed_docx"
                return parsed
            finally:
                if os.path.exists(tmp_docx):
                    try:
                        os.remove(tmp_docx)
                    except Exception:
                        pass

        if _looks_like_rtf(raw_head):
            text = _decode_rtf(Path(file_path).read_bytes())
            return {
                "type": "doc",
                "text_content": text,
                "full_text": text,
                "tables": [],
                "images": [],
                "paragraphs": [],
                "structure": [],
                "metadata": {
                    "converted_from": ".doc",
                    "conversion_strategy": "rtf_fallback",
                },
            }

        tmp_docx = self._convert_with_word(file_path, ".docx")
        if tmp_docx:
            try:
                return self._parse_via_docx(tmp_docx, profile)
            finally:
                if os.path.exists(tmp_docx):
                    try:
                        os.remove(tmp_docx)
                    except Exception:
                        pass

        tmp_pdf = self._convert_with_word(file_path, ".pdf")
        if tmp_pdf:
            try:
                return self._parse_via_pdf(tmp_pdf, profile)
            finally:
                if os.path.exists(tmp_pdf):
                    try:
                        os.remove(tmp_pdf)
                    except Exception:
                        pass

        text = _extract_binary_text_fallback(file_path)
        return {
            "type": "doc",
            "text_content": text,
            "full_text": text,
            "tables": [],
            "images": [],
            "paragraphs": [],
            "structure": [],
            "metadata": {
                "converted_from": ".doc",
                "conversion_strategy": "binary_text_fallback",
            },
        }
