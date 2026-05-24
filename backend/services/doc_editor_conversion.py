"""
Helpers for converting between DOCX files and semantic editor HTML.
"""
from __future__ import annotations

import base64
import binascii
import html
import io
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple, Union

from docx import Document as DocxDocument
from docx.document import Document as _Document
from docx.oxml.ns import qn
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.shared import Inches, Pt, RGBColor
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from lxml import html as lxml_html

DOCX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
DEFAULT_EXPORT_FILENAME = "document.docx"

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_BLOCK_TAGS = {
    "address",
    "article",
    "aside",
    "blockquote",
    "div",
    "footer",
    "header",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "ul",
}
_LIST_TAGS = {"ol", "ul"}
_SKIP_TAGS = {"script", "style"}
_ALIGN_TO_NAME = {
    WD_ALIGN_PARAGRAPH.LEFT: "left",
    WD_ALIGN_PARAGRAPH.CENTER: "center",
    WD_ALIGN_PARAGRAPH.RIGHT: "right",
    WD_ALIGN_PARAGRAPH.JUSTIFY: "justify",
}
_NAME_TO_ALIGN = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
}
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_MEDIA_TAGS = {"audio", "embed", "iframe", "img", "object", "video"}
_INLINE_TEXT_TAGS = {"t", "deltext", "instrtext"}
_ATTACHMENT_CLASS = "doc-attachment"
_EMBEDDED_ASSET_ATTRS = ("src", "href", "data-url")
_DATA_URL_PATTERN = re.compile(
    r"^data:(?P<mime>[^;,]+)?(?:;[^,]*)?;base64,(?P<data>[A-Za-z0-9+/=\s]+)$",
    flags=re.IGNORECASE,
)


@dataclass(frozen=True)
class InlineStyle:
    bold: bool = False
    italic: bool = False
    underline: bool = False
    font_size_pt: Optional[float] = None
    color_hex: str = ""


def sanitize_docx_download_name(filename: str, default: str = DEFAULT_EXPORT_FILENAME) -> str:
    candidate = Path(str(filename or "").strip() or default).name
    candidate = _INVALID_FILENAME_CHARS.sub("_", candidate).strip().strip(".")
    if not candidate:
        candidate = default

    stem, ext = Path(candidate).stem, Path(candidate).suffix
    if not stem:
        stem = Path(default).stem or "document"
    if ext.lower() != ".docx":
        ext = ".docx"
    return f"{stem}{ext}"


def replace_embedded_asset_urls_with_placeholders(html_content: str) -> Tuple[str, Dict[str, str]]:
    root = _parse_html_root(html_content)
    replacements: Dict[str, str] = {}
    asset_index = 1

    for element in root.iter():
        for attr in _EMBEDDED_ASSET_ATTRS:
            value = str(element.get(attr, "") or "").strip()
            if not value.startswith("data:"):
                continue
            placeholder = f"__DOC_ASSET_{asset_index}__"
            replacements[placeholder] = value
            element.set(attr, placeholder)
            asset_index += 1

    return _serialize_html_fragment(root), replacements


def restore_embedded_asset_urls(html_content: str, replacements: Dict[str, str]) -> str:
    restored = str(html_content or "")
    for placeholder, value in replacements.items():
        restored = restored.replace(placeholder, value)
    return restored


def _open_docx_with_repair(file_path: str) -> _Document:
    """Open a DOCX file, repairing broken .rels references if needed.

    Some government/official DOCX files reference parts (e.g. word/footnotes.xml)
    in their .rels that don't actually exist in the ZIP archive.  python-docx
    raises ``KeyError`` in these cases.  This function delegates to the repair
    mechanism in ``DocxParser`` to strip dangling references before retrying.
    """
    try:
        return DocxDocument(file_path)
    except KeyError as exc:
        if "There is no item named" not in str(exc):
            raise
        from parsers.docx_parser import DocxParser
        parser = DocxParser()
        repaired_path = parser._repair_missing_relationship_parts(file_path)
        if not repaired_path:
            raise
        try:
            return DocxDocument(repaired_path)
        finally:
            # Clean up the temporary repaired file
            try:
                import os as _os
                _os.remove(repaired_path)
            except OSError:
                pass


def convert_docx_to_semantic_html(file_path: str) -> str:
    document = _open_docx_with_repair(file_path)
    blocks: List[str] = []
    for block in _iter_block_items(document):
        if isinstance(block, Paragraph):
            blocks.append(_paragraph_to_html(block))
        elif isinstance(block, Table):
            blocks.append(_table_to_html(block))
    raw_lines = [part for part in blocks if part]
    merged = _merge_body_paragraphs(raw_lines)
    trimmed = _trim_document_edge_blank_paragraphs(merged)
    return "\n".join(trimmed)


# ---------------------------------------------------------------------------
# Paragraph merging – fixes "one-line-per-paragraph" style common in Chinese
# government / official DOCX files (often converted from PDF).  Each printed
# line is stored as a separate <w:p>, which looks correct in Word's fixed page
# layout but fragments badly in a variable-width web editor.  This pass joins
# consecutive <p> elements that belong to the same logical paragraph.
# ---------------------------------------------------------------------------

# Terminal punctuation marks that indicate a sentence/paragraph has ended.
_TERMINAL_PUNCT = frozenset("。！？；：）)》】")

# Patterns that mark the start of a new logical section – never merge INTO these.
_SECTION_START_RE = re.compile(
    r"^[（(一二三四五六七八九十]+[）)]"   # (一) (二) etc.
    r"|^[一二三四五六七八九十]+、"         # 一、 二、 etc.
    r"|^图[\s\t\u3000]"                   # 图 1  图 2
    r"|^表[\s\t\u3000]"                   # 表 1  表 2
    r"|^单位[：:]"                         # 单位：万人
    r"|^注[：:]"                           # 注：
)

_STRIP_TAGS_RE = re.compile(r"<[^>]+>")


def _is_centered_paragraph(line: str) -> bool:
    normalized = re.sub(r"\s+", "", str(line or "")).lower()
    return "text-align:center" in normalized


def _is_blank_paragraph_html(line: str) -> bool:
    stripped = str(line or "").strip()
    if not stripped.startswith("<p") or "<img" in stripped:
        return False
    plain = (
        _STRIP_TAGS_RE.sub("", stripped)
        .replace("\xa0", "")
        .replace("\u3000", "")
        .strip()
    )
    return plain == ""


def _trim_document_edge_blank_paragraphs(html_lines: List[str]) -> List[str]:
    start = 0
    end = len(html_lines)
    while start < end and _is_blank_paragraph_html(html_lines[start]):
        start += 1
    while end > start and _is_blank_paragraph_html(html_lines[end - 1]):
        end -= 1
    return html_lines[start:end]


def _merge_body_paragraphs(html_lines: List[str]) -> List[str]:
    """Merge consecutive <p> elements that were split mid-sentence.

    Rules – two adjacent lines are merged when ALL of the following hold:
      1. Both are ``<p>`` (not headings, tables, images, etc.)
      2. Neither contains an ``<img`` tag (image paragraphs stay separate)
      3. The *previous* paragraph does NOT end with terminal punctuation
      4. The *next* paragraph does NOT start with a section-header pattern
      5. The previous paragraph's plain-text length is < 80 characters
         (a genuine long paragraph is unlikely to be a "split line")

    Empty ``<p>`` tags between two mergeable paragraphs are silently
    consumed (Chinese gov-doc PDFs often produce spurious blank lines
    between split-line paragraphs).

    The merge keeps the *first* paragraph's opening ``<p …>`` tag and appends
    the inner HTML of subsequent paragraphs.
    """
    if not html_lines:
        return html_lines

    result: List[str] = []
    # Accumulator: (opening_tag_with_attrs, accumulated_inner_html, plain_text)
    acc_tag: Optional[str] = None
    acc_inner: str = ""
    acc_text: str = ""
    # Buffer for empty <p> lines encountered while we have an active accumulator.
    # They are only emitted if the merge chain breaks (meaning they were truly
    # paragraph separators, not artefacts of a line-per-paragraph split).
    pending_empty: List[str] = []

    for line in html_lines:
        tag_match = re.match(r"<(\w+)", line)
        tag = tag_match.group(1) if tag_match else ""

        is_p = tag == "p"
        plain = _STRIP_TAGS_RE.sub("", line).strip()
        has_img = "<img" in line

        # Empty <p> — buffer it instead of breaking the chain.
        if is_p and not plain and not has_img:
            if acc_tag is not None:
                pending_empty.append(line)
            else:
                result.append(line)
            continue

        # Non-<p> or <p> with image — always breaks the merge chain.
        if not is_p or has_img:
            _flush_merge_acc(result, acc_tag, acc_inner, pending_empty)
            acc_tag = None
            acc_inner = ""
            acc_text = ""
            pending_empty = []
            result.append(line)
            continue

        # Check if this <p> starts a new logical section
        starts_section = bool(_SECTION_START_RE.match(plain))
        is_centered = _is_centered_paragraph(line)

        # Section header — always starts a new paragraph and also flushes
        # whatever we were accumulating.  Emitted standalone (never merged).
        if starts_section or is_centered:
            _flush_merge_acc(result, acc_tag, acc_inner, pending_empty)
            acc_tag = None
            acc_inner = ""
            acc_text = ""
            pending_empty = []
            result.append(line)
            continue

        if acc_tag is None:
            # Start a new accumulator
            m = re.match(r"(<p[^>]*>)(.*)</p>$", line, re.DOTALL)
            if m:
                acc_tag = m.group(1)
                acc_inner = m.group(2)
                acc_text = plain
            else:
                result.append(line)
            continue

        # Decide: merge into accumulator or flush?
        prev_last = acc_text[-1] if acc_text else ""
        should_merge = (
            prev_last not in _TERMINAL_PUNCT
            and len(acc_text) < 80
        )

        if should_merge:
            # Discard buffered empty lines (they were artefacts)
            pending_empty = []
            # Extract inner HTML of current <p> and append
            m = re.match(r"<p[^>]*>(.*)</p>$", line, re.DOTALL)
            if m:
                acc_inner += m.group(1)
                acc_text += plain
            else:
                _flush_merge_acc(result, acc_tag, acc_inner, pending_empty)
                acc_tag = None
                acc_inner = ""
                acc_text = ""
                pending_empty = []
                result.append(line)
        else:
            _flush_merge_acc(result, acc_tag, acc_inner, pending_empty)
            pending_empty = []
            m = re.match(r"(<p[^>]*>)(.*)</p>$", line, re.DOTALL)
            if m:
                acc_tag = m.group(1)
                acc_inner = m.group(2)
                acc_text = plain
            else:
                acc_tag = None
                acc_inner = ""
                acc_text = ""
                result.append(line)

    _flush_merge_acc(result, acc_tag, acc_inner, pending_empty)
    return result


def _flush_merge_acc(
    result: List[str],
    tag: Optional[str],
    inner: str,
    pending_empty: Optional[List[str]] = None,
) -> None:
    """Emit the accumulated merged paragraph (if any) followed by buffered empties."""
    if tag is not None and inner:
        result.append(f"{tag}{inner}</p>")
    if pending_empty:
        result.extend(pending_empty)


def write_semantic_html_to_docx(html_content: str, output_path: str, template_path: str = "") -> None:
    """Export editor HTML to DOCX.

    If *template_path* points to the original DOCX that was imported, the
    export will *clone* that file and patch paragraph text in-place, thereby
    preserving page layout, indentation, line-spacing, fonts, headers/footers
    and all other formatting that HTML cannot represent.

    Falls back to from-scratch generation when no template is available or
    the paragraph match-rate is too low (< 40%).
    """
    if template_path and os.path.isfile(template_path):
        try:
            _export_with_template(html_content, template_path, output_path)
            return
        except _TemplateBackfillError:
            pass  # fall through to from-scratch
    document = semantic_html_to_docx_document(html_content)
    document.save(output_path)


class _TemplateBackfillError(Exception):
    """Raised when template backfill cannot proceed."""


# ---------------------------------------------------------------------------
# Template backfill export
# ---------------------------------------------------------------------------

import os
import copy
import difflib
from lxml import etree as _etree

_WP = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _export_with_template(html_content: str, template_path: str, output_path: str) -> None:
    """Clone *template_path* and patch paragraphs with text from *html_content*."""
    editor_blocks = _extract_editor_paragraphs(html_content)
    if not editor_blocks:
        raise _TemplateBackfillError("empty editor content")

    template_doc = DocxDocument(template_path)
    template_paras = [p for p in template_doc.paragraphs if p.text.strip()]

    if not template_paras:
        raise _TemplateBackfillError("empty template")

    # Build mapping: editor paragraph index → list of template paragraph indices
    mapping = _match_editor_to_template(editor_blocks, template_paras)

    # Check match rate
    matched_template_count = sum(len(v) for v in mapping.values())
    match_rate = matched_template_count / len(template_paras) if template_paras else 0
    if match_rate < 0.40:
        raise _TemplateBackfillError(f"low match rate: {match_rate:.0%}")

    # --- Patch the template ---
    # Strategy: for each matched editor paragraph, update the first matched
    # template paragraph's text and remove the rest (they were merged).
    # Unmatched template paragraphs remain as-is.
    # New editor paragraphs (not in mapping) are inserted.

    paras_to_remove = set()
    paras_updated = set()

    for editor_idx, tmpl_indices in mapping.items():
        if not tmpl_indices:
            continue
        editor_text = editor_blocks[editor_idx]["text"]
        editor_html_inner = editor_blocks[editor_idx].get("inner", "")

        # Update the FIRST matched template paragraph
        first_tmpl = template_paras[tmpl_indices[0]]
        _replace_paragraph_text(first_tmpl, editor_text)
        paras_updated.add(tmpl_indices[0])

        # Mark remaining matched template paragraphs for removal
        for ti in tmpl_indices[1:]:
            paras_to_remove.add(ti)

    # Remove merged-away paragraphs (iterate in reverse to keep indices valid)
    all_paras_elements = list(template_doc.element.body)
    para_elements_ordered = [p._element for p in template_doc.paragraphs]
    for ti in sorted(paras_to_remove, reverse=True):
        el = template_paras[ti]._element
        parent = el.getparent()
        if parent is not None:
            parent.remove(el)

    # Insert new editor paragraphs (those without a match)
    # Find the body element to append to
    body = template_doc.element.body
    for editor_idx in sorted(set(range(len(editor_blocks))) - set(mapping.keys())):
        eb = editor_blocks[editor_idx]
        # Find insertion point: after the last matched template paragraph
        # that precedes this editor paragraph
        ref_tmpl_idx = _find_preceding_match(editor_idx, mapping, template_paras)
        new_para = _create_paragraph_from_text(template_doc, eb["text"], ref_tmpl_idx, template_paras)
        if ref_tmpl_idx is not None and template_paras[ref_tmpl_idx]._element.getparent() is not None:
            template_paras[ref_tmpl_idx]._element.addnext(new_para._element)
        else:
            body.append(new_para._element)

    template_doc.save(output_path)


def _extract_editor_paragraphs(html_content: str) -> List[dict]:
    """Extract paragraph text blocks from editor HTML."""
    result = []
    for line in html_content.split("\n"):
        line = line.strip()
        if not line:
            continue
        tag_m = re.match(r"<(\w+)", line)
        if not tag_m:
            continue
        tag = tag_m.group(1)
        # Only process paragraph-like blocks (not tables, images etc.)
        if tag not in ("p", "h1", "h2", "h3", "h4", "h5", "h6"):
            continue
        plain = _STRIP_TAGS_RE.sub("", line).strip()
        if not plain:
            continue
        inner_m = re.match(r"<\w+[^>]*>(.*)</\w+>$", line, re.DOTALL)
        inner = inner_m.group(1) if inner_m else plain
        result.append({"text": plain, "inner": inner, "tag": tag})
    return result


def _match_editor_to_template(
    editor_blocks: List[dict],
    template_paras: List[Paragraph],
) -> dict:
    """Match each editor paragraph to one or more consecutive template paragraphs.

    Returns {editor_idx: [tmpl_idx, ...], ...}.

    The algorithm scans template paragraphs sequentially.  For each editor
    paragraph, it greedily accumulates consecutive template paragraphs until
    the combined text matches (or is a close enough prefix of) the editor text.
    """
    mapping: dict = {}
    tmpl_cursor = 0
    n_tmpl = len(template_paras)

    for ei, eb in enumerate(editor_blocks):
        editor_text = _norm(eb["text"])
        if not editor_text:
            continue

        best_match_indices: List[int] = []
        best_ratio = 0.0

        # Try to find a consecutive run of template paragraphs starting at
        # or after tmpl_cursor that best matches this editor paragraph.
        # Do not backtrack into already-matched template paragraphs: overlap
        # makes short standalone lines disappear during template export.
        search_start = tmpl_cursor
        for start in range(search_start, min(n_tmpl, search_start + 15)):
            combined = ""
            indices = []
            for j in range(start, min(n_tmpl, start + 8)):
                combined += _norm(template_paras[j].text)
                indices.append(j)

                ratio = _similarity(editor_text, combined)
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_match_indices = list(indices)

                # Perfect or near-perfect match — stop early
                if ratio > 0.92:
                    break

            if best_ratio > 0.92:
                break

        if best_ratio >= 0.50 and best_match_indices:
            mapping[ei] = best_match_indices
            tmpl_cursor = best_match_indices[-1] + 1

    return mapping


def _norm(text: str) -> str:
    """Normalize text for comparison: strip whitespace and collapse spaces."""
    return re.sub(r"\s+", "", text.strip())


def _similarity(a: str, b: str) -> float:
    """Quick similarity ratio between two strings."""
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    # For performance, use a length-based pre-filter
    len_ratio = min(len(a), len(b)) / max(len(a), len(b))
    if len_ratio < 0.3:
        return len_ratio * 0.5
    return difflib.SequenceMatcher(None, a, b).ratio()


def _replace_paragraph_text(para: Paragraph, new_text: str) -> None:
    """Replace a paragraph's text content while preserving its pPr (formatting).

    Keeps the first run's rPr (character formatting) and applies it to the
    replacement text.  All other runs are removed.
    """
    # Preserve paragraph-level properties (indentation, spacing, alignment, style)
    pPr = para._element.find(qn("w:pPr"))

    # Save first run's rPr for character formatting
    first_rPr = None
    runs = para.runs
    if runs:
        rPr_el = runs[0]._element.find(qn("w:rPr"))
        if rPr_el is not None:
            first_rPr = copy.deepcopy(rPr_el)

    # Remove all existing runs and other content (but not pPr)
    for child in list(para._element):
        if child.tag != qn("w:pPr"):
            para._element.remove(child)

    # Add a single new run with the replacement text
    new_run = para._element.makeelement(qn("w:r"), {})
    if first_rPr is not None:
        new_run.append(first_rPr)
    new_t = new_run.makeelement(qn("w:t"), {})
    new_t.text = new_text
    new_t.set(qn("xml:space"), "preserve")
    new_run.append(new_t)
    para._element.append(new_run)


def _find_preceding_match(
    editor_idx: int, mapping: dict, template_paras: List[Paragraph]
) -> Optional[int]:
    """Find the template paragraph index of the closest preceding matched editor paragraph."""
    for ei in range(editor_idx - 1, -1, -1):
        if ei in mapping and mapping[ei]:
            return mapping[ei][-1]
    return None


def _create_paragraph_from_text(
    doc: DocxDocument,
    text: str,
    ref_tmpl_idx: Optional[int],
    template_paras: List[Paragraph],
) -> Paragraph:
    """Create a new paragraph inheriting formatting from a reference template paragraph."""
    para = doc.add_paragraph()

    # Copy pPr from reference paragraph
    if ref_tmpl_idx is not None and ref_tmpl_idx < len(template_paras):
        ref_para = template_paras[ref_tmpl_idx]
        ref_pPr = ref_para._element.find(qn("w:pPr"))
        if ref_pPr is not None:
            new_pPr = copy.deepcopy(ref_pPr)
            existing_pPr = para._element.find(qn("w:pPr"))
            if existing_pPr is not None:
                para._element.remove(existing_pPr)
            para._element.insert(0, new_pPr)

        # Copy rPr from reference paragraph's first run
        if ref_para.runs:
            ref_rPr = ref_para.runs[0]._element.find(qn("w:rPr"))
            if ref_rPr is not None and para.runs:
                new_rPr = copy.deepcopy(ref_rPr)
                para.runs[0]._element.insert(0, new_rPr)

    # Set text
    if para.runs:
        para.runs[0].text = text
    else:
        run = para.add_run(text)
        # Try to copy rPr from reference
        if ref_tmpl_idx is not None and ref_tmpl_idx < len(template_paras):
            ref_para = template_paras[ref_tmpl_idx]
            if ref_para.runs:
                ref_rPr = ref_para.runs[0]._element.find(qn("w:rPr"))
                if ref_rPr is not None:
                    run._element.insert(0, copy.deepcopy(ref_rPr))

    return para

def semantic_html_to_docx_document(html_content: str) -> DocxDocument:
    root = _parse_html_root(html_content)
    blocks = list(_iter_html_blocks(root))
    document = DocxDocument()

    if document.paragraphs:
        default_paragraph = document.paragraphs[0]
        default_paragraph._element.getparent().remove(default_paragraph._element)

    if not blocks:
        document.add_paragraph("")
        return document

    for block in blocks:
        if isinstance(block, str):
            text = _normalize_whitespace(block)
            if not text:
                continue
            paragraph = document.add_paragraph()
            _append_text_with_style(paragraph, block, InlineStyle())
            continue

        tag = _tag_name(block)
        if tag == "table":
            _append_table(document, block)
        elif tag in _LIST_TAGS:
            _append_list(document, block)
        elif tag == "br":
            document.add_paragraph("")
        else:
            _append_block_element(document, block)
    return document


def normalize_semantic_html_for_diff(html_content: str) -> str:
    root = _parse_html_root(html_content)
    lines: List[str] = []
    for block in _iter_html_blocks(root):
        if isinstance(block, str):
            text = _normalize_whitespace(block)
            if text:
                lines.append(f"P: {text}")
            continue

        tag = _tag_name(block)
        if tag == "br":
            lines.append("BR")
            continue
        if _is_attachment_node(block):
            lines.append(f"FILE: {_attachment_label(block)}")
            continue
        if tag == "img":
            lines.append(f"IMG: {_image_label(block)}")
            continue
        if tag in _MEDIA_TAGS:
            lines.append(f"{tag.upper()}: {_media_label(block)}")
            continue
        if tag == "table":
            lines.extend(_table_to_diff_lines(block))
            continue
        if tag in _LIST_TAGS:
            lines.extend(_list_to_diff_lines(block))
            continue

        label = tag.upper() if tag in {"p", "div", "blockquote", "pre"} or tag.startswith("h") else "P"
        align = _extract_alignment(block)
        prefix = label if not align else f"{label}[align={align}]"
        semantic_text = _semantic_inline_text(block)
        lines.append(f"{prefix}: {semantic_text or '<blank>'}")
    return "\n".join(lines)


def _append_block_element(document: DocxDocument, element) -> Paragraph:
    tag = _tag_name(element)
    if _is_attachment_node(element):
        target = document.add_paragraph()
        _append_attachment_text(target, element)
        return target

    align = _extract_alignment(element)
    if tag in _HEADING_TAGS:
        target = document.add_heading("", level=int(tag[1]))
    else:
        target = document.add_paragraph()

    if align in _NAME_TO_ALIGN:
        target.alignment = _NAME_TO_ALIGN[align]

    _append_inline_node(target, element, InlineStyle())
    if not target.text and not target.runs:
        target.add_run("")
    return target


def _append_list(document: DocxDocument, list_node) -> None:
    ordered = _tag_name(list_node) == "ol"
    item_index = 1
    for child in list_node:
        if _tag_name(child) != "li":
            continue
        prefix = f"{item_index}. " if ordered else "* "
        paragraph = document.add_paragraph()
        paragraph.add_run(prefix)
        _append_inline_node(paragraph, child, InlineStyle())
        item_index += 1


def _append_table(document: DocxDocument, table_node) -> None:
    row_nodes = _extract_row_nodes(table_node)
    if not row_nodes:
        return

    max_cols = max((len(_extract_cell_nodes(row)) for row in row_nodes), default=0)
    if max_cols <= 0:
        return

    table = document.add_table(rows=len(row_nodes), cols=max_cols)
    for row_index, row_node in enumerate(row_nodes):
        cell_nodes = _extract_cell_nodes(row_node)
        for col_index in range(max_cols):
            cell = table.rows[row_index].cells[col_index]
            cell_node = cell_nodes[col_index] if col_index < len(cell_nodes) else None
            _populate_word_cell(cell, cell_node)


def _populate_word_cell(cell: _Cell, cell_node) -> None:
    paragraph = cell.paragraphs[0]
    _clear_paragraph(paragraph)
    if cell_node is None:
        return

    base_style = InlineStyle(bold=_tag_name(cell_node) == "th")
    align = _extract_alignment(cell_node)
    if align in _NAME_TO_ALIGN:
        paragraph.alignment = _NAME_TO_ALIGN[align]

    child_blocks = list(_iter_cell_blocks(cell_node))
    if not child_blocks:
        _append_inline_node(paragraph, cell_node, base_style)
        return

    first = True
    for block in child_blocks:
        target = paragraph if first else cell.add_paragraph()
        if first:
            _clear_paragraph(target)
        block_align = _extract_alignment(block)
        if block_align in _NAME_TO_ALIGN:
            target.alignment = _NAME_TO_ALIGN[block_align]
        _append_inline_node(target, block, base_style)
        first = False


def _iter_cell_blocks(cell_node) -> Iterator:
    for child in cell_node:
        tag = _tag_name(child)
        if tag in _SKIP_TAGS:
            continue
        if tag in {"p", "div", "blockquote", "pre"}:
            yield child
        elif tag in _LIST_TAGS:
            for nested in child:
                if _tag_name(nested) == "li":
                    yield nested


def _extract_row_nodes(table_node) -> List:
    rows: List = []
    for child in table_node:
        tag = _tag_name(child)
        if tag == "tr":
            rows.append(child)
        elif tag in {"thead", "tbody", "tfoot"}:
            for row in child:
                if _tag_name(row) == "tr":
                    rows.append(row)
    if rows:
        return rows
    return [row for row in table_node.iterdescendants() if _tag_name(row) == "tr"]


def _extract_cell_nodes(row_node) -> List:
    return [child for child in row_node if _tag_name(child) in {"th", "td"}]


def _append_inline_node(paragraph: Paragraph, element, style: InlineStyle) -> None:
    if _is_attachment_node(element):
        _append_attachment_text(paragraph, element)
        return
    tag = _tag_name(element)
    if tag == "img":
        _append_image_element(paragraph, element)
        return
    if tag in _MEDIA_TAGS:
        _append_text_with_style(paragraph, _media_label(element), style)
        return

    merged_style = _merge_inline_style(style, element)
    if getattr(element, "text", None):
        _append_text_with_style(paragraph, element.text, merged_style)

    for child in element:
        child_tag = _tag_name(child)
        if child_tag in _SKIP_TAGS:
            pass
        elif _is_attachment_node(child):
            _append_attachment_text(paragraph, child)
        elif child_tag == "img":
            _append_image_element(paragraph, child)
        elif child_tag in _MEDIA_TAGS:
            _append_text_with_style(paragraph, _media_label(child), merged_style)
        elif child_tag == "br":
            paragraph.add_run().add_break()
        elif child_tag in _BLOCK_TAGS and child_tag not in {"li"}:
            _append_text_with_style(paragraph, child.text_content(), merged_style)
        else:
            _append_inline_node(paragraph, child, merged_style)
        if child.tail:
            _append_text_with_style(paragraph, child.tail, merged_style)


def _append_text_with_style(paragraph: Paragraph, text: str, style: InlineStyle) -> None:
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    parts = normalized.split("\n")
    for idx, part in enumerate(parts):
        if part:
            run = paragraph.add_run(part)
            _apply_run_style(run, style)
        if idx < len(parts) - 1:
            break_run = paragraph.add_run()
            _apply_run_style(break_run, style)
            break_run.add_break()


def _apply_run_style(run, style: InlineStyle) -> None:
    run.bold = style.bold
    run.italic = style.italic
    run.underline = style.underline
    if style.font_size_pt:
        run.font.size = Pt(style.font_size_pt)
    if style.color_hex:
        try:
            run.font.color.rgb = RGBColor.from_string(style.color_hex)
        except ValueError:
            pass


def _merge_inline_style(base: InlineStyle, element) -> InlineStyle:
    tag = _tag_name(element)
    styles = _parse_style_attr(element.get("style", ""))
    bold = base.bold or tag in {"b", "strong"} or styles.get("font-weight", "").strip().lower() in {"700", "bold"}
    italic = base.italic or tag in {"em", "i"} or styles.get("font-style", "").strip().lower() == "italic"
    underline = base.underline or tag == "u" or "underline" in styles.get("text-decoration", "").strip().lower()
    font_size_pt = base.font_size_pt
    color_hex = base.color_hex

    raw_size = styles.get("font-size", "").strip().lower()
    if raw_size.endswith("pt"):
        try:
            font_size_pt = float(raw_size[:-2])
        except ValueError:
            pass

    parsed_color = _normalize_color(styles.get("color", ""))
    if parsed_color:
        color_hex = parsed_color

    return replace(
        base,
        bold=bold,
        italic=italic,
        underline=underline,
        font_size_pt=font_size_pt,
        color_hex=color_hex,
    )


def _parse_style_attr(style_value: str) -> dict:
    styles = {}
    for item in str(style_value or "").split(";"):
        if ":" not in item:
            continue
        key, value = item.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key:
            styles[key] = value
    return styles


def _extract_alignment(element) -> str:
    styles = _parse_style_attr(element.get("style", ""))
    align = styles.get("text-align", "").strip().lower()
    return align if align in _NAME_TO_ALIGN else ""


def _normalize_color(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.startswith("#"):
        hex_value = raw[1:]
        if len(hex_value) == 3:
            hex_value = "".join(ch * 2 for ch in hex_value)
        if re.fullmatch(r"[0-9a-fA-F]{6}", hex_value):
            return hex_value.upper()
    rgb_match = re.fullmatch(r"rgb\((\d{1,3}),\s*(\d{1,3}),\s*(\d{1,3})\)", raw, flags=re.IGNORECASE)
    if rgb_match:
        channels = [max(0, min(255, int(item))) for item in rgb_match.groups()]
        return "".join(f"{channel:02X}" for channel in channels)
    return ""


def _has_class(element, class_name: str) -> bool:
    classes = str(element.get("class", "") or "").split()
    return class_name in classes


def _is_attachment_node(element) -> bool:
    return _has_class(element, _ATTACHMENT_CLASS) or bool(element.get("data-url"))


def _attachment_label(element) -> str:
    filename = (
        str(element.get("data-file-name", "") or "").strip()
        or str(element.get("download", "") or "").strip()
        or _normalize_whitespace(element.text_content())
    )
    if filename:
        return filename
    return "attachment"


def _image_label(element) -> str:
    return (
        str(element.get("alt", "") or "").strip()
        or str(element.get("data-file-name", "") or "").strip()
        or "image"
    )


def _media_label(element) -> str:
    return (
        str(element.get("data-file-name", "") or "").strip()
        or str(element.get("title", "") or "").strip()
        or str(element.get("src", "") or element.get("data", "") or element.get("href", "") or "").strip()
        or _tag_name(element)
    )


def _append_attachment_text(paragraph: Paragraph, element) -> None:
    label = _attachment_label(element)
    mime_type = str(element.get("data-mime-type", "") or "").strip()
    file_size = str(element.get("data-file-size", "") or "").strip()
    meta_parts = []
    if mime_type:
        meta_parts.append(mime_type)
    if file_size:
        meta_parts.append(file_size)
    display = f"[Attachment] {label}"
    if meta_parts:
        display += f" ({', '.join(meta_parts)})"
    run = paragraph.add_run(display)
    run.underline = True


def _append_image_element(paragraph: Paragraph, element) -> None:
    image_blob = _decode_data_url(element.get("src", "") or "")
    if not image_blob:
        _append_text_with_style(paragraph, f"[Image] {_image_label(element)}", InlineStyle())
        return

    width_inches = _extract_length_inches(element.get("width", "") or "") or _extract_length_inches(
        _parse_style_attr(element.get("style", "")).get("width", "")
    )
    picture_run = paragraph.add_run()
    try:
        picture_stream = io.BytesIO(image_blob)
        if width_inches:
            picture_run.add_picture(picture_stream, width=Inches(width_inches))
        else:
            picture_run.add_picture(picture_stream)
    except Exception:
        _append_text_with_style(paragraph, f"[Image] {_image_label(element)}", InlineStyle())


def _decode_data_url(value: str) -> Optional[bytes]:
    match = _DATA_URL_PATTERN.match(str(value or "").strip())
    if not match:
        return None
    try:
        return base64.b64decode(match.group("data"), validate=False)
    except (ValueError, binascii.Error):
        return None


def _extract_length_inches(value: str) -> Optional[float]:
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(px|pt|in|cm|mm)?", raw)
    if not match:
        return None

    amount = float(match.group(1))
    unit = match.group(2) or "px"
    if unit == "px":
        inches = amount / 96.0
    elif unit == "pt":
        inches = amount / 72.0
    elif unit == "in":
        inches = amount
    elif unit == "cm":
        inches = amount / 2.54
    else:
        inches = amount / 25.4
    return max(0.2, min(6.5, inches))


def _table_to_diff_lines(table_node) -> List[str]:
    lines = ["TABLE"]
    for row in _extract_row_nodes(table_node):
        cell_nodes = _extract_cell_nodes(row)
        cells = [_semantic_inline_text(cell) or "<blank>" for cell in cell_nodes]
        row_type = "TH" if any(_tag_name(cell) == "th" for cell in cell_nodes) else "TD"
        lines.append(f"{row_type}: " + " | ".join(cells))
    return lines


def _list_to_diff_lines(list_node) -> List[str]:
    ordered = _tag_name(list_node) == "ol"
    lines: List[str] = []
    index = 1
    for item in list_node:
        if _tag_name(item) != "li":
            continue
        prefix = f"{index}." if ordered else "*"
        lines.append(f"LI[{prefix}]: {_semantic_inline_text(item) or '<blank>'}")
        index += 1
    return lines


def _semantic_inline_text(element, style: InlineStyle | None = None) -> str:
    if _is_attachment_node(element):
        return f"[FILE {_attachment_label(element)}]"

    current_style = _merge_inline_style(style or InlineStyle(), element)
    tag = _tag_name(element)
    if tag == "img":
        return f"[IMAGE {_image_label(element)}]"
    if tag in _MEDIA_TAGS:
        return f"[{tag.upper()} {_media_label(element)}]"

    parts: List[str] = []
    if getattr(element, "text", None):
        parts.append(_normalize_whitespace(element.text))

    for child in element:
        tag = _tag_name(child)
        if tag == "br":
            parts.append("<br>")
        elif tag in _SKIP_TAGS:
            pass
        elif _is_attachment_node(child):
            parts.append(f"[FILE {_attachment_label(child)}]")
        elif tag == "img":
            parts.append(f"[IMAGE {_image_label(child)}]")
        elif tag in _MEDIA_TAGS:
            parts.append(f"[{tag.upper()} {_media_label(child)}]")
        elif tag in _BLOCK_TAGS and tag not in {"li"}:
            child_text = _normalize_whitespace(child.text_content())
            if child_text:
                parts.append(child_text)
        else:
            child_text = _semantic_inline_text(child, current_style)
            if child_text:
                child_style = _merge_inline_style(current_style, child)
                parts.append(_wrap_diff_text(child_text, child_style, current_style))
        if child.tail:
            tail = _normalize_whitespace(child.tail)
            if tail:
                parts.append(tail)
    return "".join(parts).strip()


def _wrap_diff_text(text: str, style: InlineStyle, base: InlineStyle) -> str:
    markers = []
    if style.bold and not base.bold:
        markers.append("bold")
    if style.italic and not base.italic:
        markers.append("italic")
    if style.underline and not base.underline:
        markers.append("underline")
    if style.font_size_pt and style.font_size_pt != base.font_size_pt:
        markers.append(f"size={style.font_size_pt:g}pt")
    if style.color_hex and style.color_hex != base.color_hex:
        markers.append(f"color=#{style.color_hex}")
    if not markers:
        return text
    return f"<{','.join(markers)}>{text}</>"


def _normalize_whitespace(text: str) -> str:
    value = str(text or "").replace("\xa0", " ")
    value = re.sub(r"[ \t\f\v]+", " ", value)
    return value.strip()


def _parse_html_root(html_content: str):
    content = str(html_content or "").strip()
    if not content:
        return lxml_html.fragment_fromstring("<div></div>", create_parent=False)
    return lxml_html.fragment_fromstring(content, create_parent="div")


def _serialize_html_fragment(root) -> str:
    parts: List[str] = []
    if getattr(root, "text", None):
        parts.append(root.text)
    for child in root:
        parts.append(lxml_html.tostring(child, encoding="unicode", with_tail=False))
        if child.tail:
            parts.append(child.tail)
    return "".join(parts)


def _iter_html_blocks(root) -> Iterator[Union[str, object]]:
    if getattr(root, "text", None) and _normalize_whitespace(root.text):
        yield root.text
    for child in root:
        yield from _yield_block_or_descendants(child)
        if child.tail and _normalize_whitespace(child.tail):
            yield child.tail


def _yield_block_or_descendants(node) -> Iterator[Union[str, object]]:
    tag = _tag_name(node)
    if tag in _SKIP_TAGS:
        return
    if tag == "br":
        yield node
        return
    if _is_attachment_node(node) or tag in _MEDIA_TAGS:
        yield node
        return
    if tag == "table":
        yield node
        return
    if tag in _LIST_TAGS:
        yield node
        return
    if tag in _BLOCK_TAGS:
        container_tags = {"div", "section", "article", "main", "aside", "header", "footer", "nav"}
        if tag in container_tags and _has_direct_block_children(node):
            if node.text and _normalize_whitespace(node.text):
                yield node.text
            for child in node:
                yield from _yield_block_or_descendants(child)
                if child.tail and _normalize_whitespace(child.tail):
                    yield child.tail
            return
        yield node
        return
    if _has_direct_block_children(node):
        if node.text and _normalize_whitespace(node.text):
            yield node.text
        for child in node:
            yield from _yield_block_or_descendants(child)
            if child.tail and _normalize_whitespace(child.tail):
                yield child.tail
        return
    if node.text_content() and _normalize_whitespace(node.text_content()):
        yield node


def _has_direct_block_children(node) -> bool:
    for child in node:
        if _tag_name(child) in (_BLOCK_TAGS | {"br"}):
            return True
    return False


def _iter_block_items(parent: Union[_Document, _Cell]) -> Iterator[Union[Paragraph, Table]]:
    if isinstance(parent, _Document):
        parent_element = parent.element.body
    elif isinstance(parent, _Cell):
        parent_element = parent._tc
    else:
        raise TypeError(f"Unsupported parent type: {type(parent)!r}")

    for child in parent_element.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, parent)
        elif isinstance(child, CT_Tbl):
            yield Table(child, parent)


def _paragraph_to_html(paragraph: Paragraph) -> str:
    tag = _paragraph_tag_name(paragraph)
    align = _ALIGN_TO_NAME.get(paragraph.alignment, "")
    # Only preserve center alignment (for figure captions / titles).
    # Suppress justify/right — these depend on Word's indentation system
    # (left indent + right indent + alignment work together) which we cannot
    # faithfully reproduce in a web editor without full pagination.
    style_attr = ' style="text-align:center"' if align == "center" else ""
    inner_html = _paragraph_inner_html(paragraph) or "<br/>"
    return f"<{tag}{style_attr}>{inner_html}</{tag}>"


def _paragraph_inner_html(paragraph: Paragraph) -> str:
    runs = [_run_to_html(run) for run in paragraph.runs]
    content = "".join(fragment for fragment in runs if fragment)
    if content:
        return content
    return html.escape(paragraph.text or "").replace("\n", "<br/>")


def _run_to_html(run) -> str:
    fragments: List[str] = []
    saw_content = False

    for child in run._element:
        tag = _tag_name(child)
        if tag in _INLINE_TEXT_TAGS:
            saw_content = True
            fragments.append(_wrap_run_text_html(child.text or "", run))
        elif tag in {"br", "cr"}:
            saw_content = True
            fragments.append("<br/>")
        elif tag == "tab":
            saw_content = True
            fragments.append(_wrap_run_text_html("    ", run))
        elif tag == "drawing":
            saw_content = True
            fragments.extend(_drawing_to_html_fragments(run, child))

    if saw_content:
        return "".join(fragment for fragment in fragments if fragment)

    if not run.text:
        return ""
    return _wrap_run_text_html(run.text, run)


def _wrap_run_text_html(text: str, run) -> str:
    escaped = html.escape(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")
    if not escaped:
        return ""

    wrapped = escaped
    if run.bold:
        wrapped = f"<strong>{wrapped}</strong>"
    if run.italic:
        wrapped = f"<em>{wrapped}</em>"
    if run.underline:
        wrapped = f"<u>{wrapped}</u>"

    styles = []
    if run.font.size:
        styles.append(f"font-size:{run.font.size.pt:g}pt")
    if run.font.color and run.font.color.rgb:
        styles.append(f"color:#{str(run.font.color.rgb).upper()}")
    if styles:
        wrapped = f'<span style="{";".join(styles)}">{wrapped}</span>'
    return wrapped


def _drawing_to_html_fragments(run, drawing_element) -> List[str]:
    fragments: List[str] = []
    width_px, _ = _drawing_dimensions_px(drawing_element)
    alt_text = _drawing_alt_text(drawing_element)
    for blip in drawing_element.xpath(".//*[local-name()='blip']"):
        rid = blip.get(qn("r:embed")) or blip.get(qn("r:link"))
        if not rid:
            continue
        related_part = run.part.related_parts.get(rid)
        if related_part is None:
            continue
        mime_type = str(getattr(related_part, "content_type", "") or "image/png")
        image_b64 = base64.b64encode(related_part.blob).decode("ascii")
        # Small inline images (≤ 40px) are typically character-replacement
        # shapes in Word — render them inline so they flow with surrounding text
        # instead of appearing as oversized standalone "big characters".
        _INLINE_IMG_THRESHOLD = 40
        is_inline = bool(width_px and width_px <= _INLINE_IMG_THRESHOLD)
        if is_inline:
            styles = [f"width:{width_px}px", "display:inline", "vertical-align:middle", "height:auto"]
        else:
            styles = ["display:block", "max-width:100%", "height:auto", "margin:8px 0"]
            if width_px:
                styles.insert(0, f"width:{width_px}px")
        # Tiptap preserves class/style/alt attributes through its ProseMirror
        # schema. Use class="inline-char-img" as the primary marker, and also
        # keep [inline] alt prefix for backward compatibility with CSS selectors.
        effective_alt = f"[inline]{alt_text}" if is_inline else alt_text
        alt_attr = html.escape(effective_alt, quote=True)
        cls_attr = ' class="inline-char-img"' if is_inline else ''
        width_attr = f' width="{width_px}"' if width_px else ''
        fragments.append(
            f'<img src="data:{mime_type};base64,{image_b64}" alt="{alt_attr}"{cls_attr}{width_attr} '
            f'style="{";".join(styles)}"/>'
        )
    return fragments


def _drawing_dimensions_px(drawing_element) -> Tuple[Optional[int], Optional[int]]:
    extents = drawing_element.xpath(".//*[local-name()='extent']")
    if not extents:
        return None, None
    cx = extents[0].get("cx")
    cy = extents[0].get("cy")
    try:
        width_px = max(1, round(int(cx) / 9525)) if cx else None
        height_px = max(1, round(int(cy) / 9525)) if cy else None
        return width_px, height_px
    except (TypeError, ValueError):
        return None, None


def _drawing_alt_text(drawing_element) -> str:
    doc_props = drawing_element.xpath(".//*[local-name()='docPr']")
    if not doc_props:
        return "Embedded image"
    doc_prop = doc_props[0]
    return str(doc_prop.get("descr") or doc_prop.get("title") or doc_prop.get("name") or "Embedded image").strip()


def _table_to_html(table: Table) -> str:
    row_html: List[str] = []
    for row_index, row in enumerate(table.rows):
        cell_tag = "th" if row_index == 0 else "td"
        cells = []
        for cell in row.cells:
            inner = _cell_to_html(cell) or "<br/>"
            cells.append(f"<{cell_tag}>{inner}</{cell_tag}>")
        row_html.append(f"<tr>{''.join(cells)}</tr>")

    if not row_html:
        return "<table><tbody></tbody></table>"

    thead = f"<thead>{row_html[0]}</thead>"
    tbody = "".join(row_html[1:])
    return '<table style="border-collapse:collapse;width:100%">' + thead + f"<tbody>{tbody}</tbody></table>"


def _cell_to_html(cell: _Cell) -> str:
    fragments: List[str] = []
    for block in _iter_block_items(cell):
        if isinstance(block, Paragraph):
            fragments.append(_paragraph_inner_html(block) or "<br/>")
        elif isinstance(block, Table):
            fragments.append(_table_to_html(block))
    return "<br/>".join(fragment for fragment in fragments if fragment)


def _paragraph_tag_name(paragraph: Paragraph) -> str:
    style_name = str(paragraph.style.name if paragraph.style else "").strip()
    for pattern in (r"heading\s*([1-6])", r"标题\s*([1-6])", r"heading([1-6])"):
        match = re.search(pattern, style_name, flags=re.IGNORECASE)
        if match:
            return f"h{match.group(1)}"
    # Word built-in Title / Subtitle styles
    style_lower = style_name.lower()
    if style_lower in ("title", "标题"):
        return "h1"
    if style_lower in ("subtitle", "副标题"):
        return "h2"
    return "p"


def _tag_name(node) -> str:
    tag = getattr(node, "tag", "")
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        tag = tag.rsplit("}", 1)[-1]
    return tag.lower()


def _clear_paragraph(paragraph: Paragraph) -> None:
    element = paragraph._element
    for child in list(element):
        element.remove(child)
