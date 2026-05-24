from __future__ import annotations

import html
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

import fitz
import markdown as markdown_lib
from lxml import etree
from lxml import html as lxml_html


SAFE_MARKDOWN_EXTENSIONS = ["tables", "fenced_code", "sane_lists"]


def _find_pdf_font_file() -> str:
    candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyh.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return ""


def detect_line_ending(source_text: str) -> str:
    if "\r\n" in source_text:
        return "\r\n"
    if "\r" in source_text:
        return "\r"
    return "\n"


def read_text_file(file_path: str) -> str:
    with open(file_path, "rb") as handle:
        raw = handle.read()
    for encoding in ("utf-8", "utf-8-sig", "gbk", "gb2312", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def save_editor_source_file(file_path: str, source_dir: Path, original_name: str) -> str:
    suffix = Path(original_name or file_path).suffix or Path(file_path).suffix or ".bin"
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(original_name or file_path).stem)[:60] or "source"
    target = source_dir / f"src_{safe_stem}_{next(tempfile._get_candidate_names())}{suffix}"
    shutil.copy2(file_path, target)
    return str(target)


def convert_plain_text_to_html(text: str) -> str:
    lines = text.splitlines()
    if not lines:
        return "<p><br></p>"

    paragraphs: List[str] = []
    current: List[str] = []
    for line in lines:
        stripped = line.rstrip()
        if not stripped.strip():
            if current:
                paragraphs.append("<p>{}</p>".format("<br>".join(html.escape(part) for part in current)))
                current = []
            continue
        current.append(stripped)

    if current:
        paragraphs.append("<p>{}</p>".format("<br>".join(html.escape(part) for part in current)))
    return "\n".join(paragraphs) if paragraphs else "<p><br></p>"


def convert_markdown_to_editor_html(markdown_text: str) -> str:
    rendered = markdown_lib.markdown(markdown_text or "", extensions=SAFE_MARKDOWN_EXTENSIONS)
    if not rendered.strip():
        return "<p><br></p>"
    return rendered


def convert_pdf_parse_to_editor_html(parsed: Dict[str, Any]) -> str:
    parts: List[str] = []
    full_text = str(parsed.get("full_text") or parsed.get("text_content") or "").strip()
    if full_text:
        paragraphs = [chunk.strip() for chunk in re.split(r"\n\s*\n", full_text) if chunk.strip()]
        for paragraph in paragraphs:
            safe_text = "<br>".join(html.escape(line.strip()) for line in paragraph.splitlines() if line.strip())
            if safe_text:
                parts.append(f"<p>{safe_text}</p>")

    for table in parsed.get("tables", []) or []:
        headers = [html.escape(str(cell or "").strip()) for cell in table.get("headers", []) or []]
        rows = table.get("rows", []) or []
        if not headers and not rows:
            continue
        table_html = ["<table>"]
        if headers:
            table_html.append("<thead><tr>{}</tr></thead>".format("".join(f"<th>{cell}</th>" for cell in headers)))
        if rows:
            body_rows = []
            for row in rows:
                body_rows.append("<tr>{}</tr>".format("".join(f"<td>{html.escape(str(cell or '').strip())}</td>" for cell in row)))
            table_html.append("<tbody>{}</tbody>".format("".join(body_rows)))
        table_html.append("</table>")
        parts.append("".join(table_html))

    return "\n".join(parts) if parts else "<p><br></p>"


def html_to_plain_text(html_content: str) -> str:
    root = lxml_html.fragment_fromstring(html_content or "<div></div>", create_parent="div")
    blocks: List[str] = []
    for child in root:
        text = _extract_block_plain_text(child)
        if text.strip():
            blocks.append(text.rstrip())
    return "\n\n".join(blocks).strip() + ("\n" if blocks else "")


def _extract_block_plain_text(node) -> str:
    tag = getattr(node, "tag", "").lower()
    if tag in {"ul", "ol"}:
        lines = []
        ordered = tag == "ol"
        for index, li in enumerate(node.findall("./li"), start=1):
            prefix = f"{index}. " if ordered else "- "
            lines.append(prefix + _extract_inline_text(li).strip())
        return "\n".join(lines)
    if tag == "table":
        lines = []
        for row in node.xpath(".//tr"):
            cells = [("".join(cell.itertext())).strip() for cell in row.xpath("./th|./td")]
            if cells:
                lines.append("\t".join(cells))
        return "\n".join(lines)
    return _extract_inline_text(node)


def _extract_inline_text(node) -> str:
    parts: List[str] = []
    for item in node.itertext():
        text = str(item or "")
        if text:
            parts.append(text)
    text = "".join(parts)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def detect_default_editing_mode(file_ext: str) -> str:
    ext = (file_ext or "").lower()
    if ext == ".md":
        return "preserve"
    if ext == ".pdf":
        return "preserve"
    if ext == ".txt":
        return "plain"
    return "rich"


def serialize_html_to_markdown(html_content: str) -> str:
    root = lxml_html.fragment_fromstring(html_content or "<div></div>", create_parent="div")
    blocks = [_serialize_block_to_markdown(child, 0) for child in root if _serialize_block_to_markdown(child, 0).strip()]
    return "\n\n".join(blocks).strip() + ("\n" if blocks else "")


def export_markdown_with_patch(html_content: str, original_markdown: str) -> Dict[str, Any]:
    original_blocks = parse_markdown_source_blocks(original_markdown or "")
    current_root = lxml_html.fragment_fromstring(html_content or "<div></div>", create_parent="div")
    current_children = [child for child in current_root if _is_meaningful_block(child)]

    if len(original_blocks) != len(current_children):
        return {
            "content": serialize_html_to_markdown(html_content),
            "preserved": False,
            "reason": "block_count_changed",
            "preserved_blocks": 0,
            "rewritten_blocks": len(current_children),
            "conflict_count": 1,
            "conflicts": ["块数量已变化，已回退为语义化 Markdown 导出。"],
        }

    rebuilt: List[str] = []
    preserved_blocks = 0
    rewritten_blocks = 0
    conflicts: List[str] = []
    for original, current_node in zip(original_blocks, current_children):
        current_html = _canonicalize_fragment_html(lxml_html.tostring(current_node, encoding="unicode", with_tail=False))
        if current_html == original["canonical_html"]:
            rebuilt.append(original["raw"] + original["separator"])
            preserved_blocks += 1
            continue
        patched_block, block_warning = _patch_markdown_block(original["raw"], current_node)
        rebuilt.append(patched_block + original["separator"])
        rewritten_blocks += 1
        if block_warning:
            conflicts.append(block_warning)

    return {
        "content": "".join(rebuilt).rstrip() + detect_line_ending(original_markdown or ""),
        "preserved": not conflicts,
        "reason": "" if not conflicts else "partial_rewrite",
        "preserved_blocks": preserved_blocks,
        "rewritten_blocks": rewritten_blocks,
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
    }


def parse_markdown_source_blocks(source_text: str) -> List[Dict[str, str]]:
    text = source_text or ""
    line_ending = detect_line_ending(text)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    index = 0
    blocks: List[Dict[str, str]] = []

    while index < len(lines):
        separator_lines: List[str] = []
        while index < len(lines) and not lines[index].strip():
            separator_lines.append(lines[index])
            index += 1
        if index >= len(lines):
            if blocks:
                blocks[-1]["separator"] += line_ending.join(separator_lines)
            break

        start = index
        line = lines[index]
        stripped = line.strip()

        if re.match(r"^(```|~~~)", stripped):
            fence = stripped[:3]
            index += 1
            while index < len(lines) and not lines[index].strip().startswith(fence):
                index += 1
            if index < len(lines):
                index += 1
        elif stripped.startswith("|"):
            index += 1
            while index < len(lines) and lines[index].strip().startswith("|"):
                index += 1
        elif re.match(r"^#{1,6}\s+", stripped):
            index += 1
        elif re.match(r"^(>|\s*[-*+]\s+|\s*\d+\.\s+)", stripped):
            index += 1
            while index < len(lines):
                next_line = lines[index]
                next_stripped = next_line.strip()
                if not next_stripped:
                    break
                if re.match(r"^(>|\s*[-*+]\s+|\s*\d+\.\s+)", next_stripped) or next_line.startswith("  "):
                    index += 1
                    continue
                break
        else:
            index += 1
            while index < len(lines):
                next_line = lines[index]
                next_stripped = next_line.strip()
                if not next_stripped:
                    break
                if re.match(r"^#{1,6}\s+", next_stripped) or re.match(r"^(```|~~~)", next_stripped):
                    break
                if re.match(r"^(>|\s*[-*+]\s+|\s*\d+\.\s+)", next_stripped) and lines[index - 1].strip():
                    break
                if next_stripped.startswith("|") and lines[index - 1].strip():
                    break
                index += 1

        raw_lines = lines[start:index]
        separator_after: List[str] = []
        while index < len(lines) and not lines[index].strip():
            separator_after.append(lines[index])
            index += 1

        raw = line_ending.join(raw_lines)
        if separator_after:
            separator = line_ending * (len(separator_after) + (1 if index < len(lines) else 0))
        else:
            separator = ""
        canonical_html = _canonicalize_fragment_html(convert_markdown_to_editor_html(raw))
        blocks.append({"raw": raw, "separator": separator, "canonical_html": canonical_html})

    return blocks


def export_editor_html_to_pdf(html_content: str, output_path: str, title: str = "") -> None:
    document = fitz.open()
    rect = fitz.Rect(48, 56, 547, 790)
    text = html_to_plain_text(html_content or "<p></p>").strip() or " "
    remaining = text
    font_size = 11
    chars_per_page = 1600
    font_path = _find_pdf_font_file()
    font_name = "helv"

    while remaining:
        page = document.new_page()
        if font_path:
            page.insert_font(fontname="docfusioncjk", fontfile=font_path)
            font_name = "docfusioncjk"
        if len(remaining) <= chars_per_page:
            page.insert_textbox(rect, remaining, fontsize=font_size, fontname=font_name, lineheight=1.45)
            break
        split_at = remaining.rfind("\n", 0, chars_per_page)
        if split_at <= 0:
            split_at = chars_per_page
        chunk = remaining[:split_at].rstrip()
        page.insert_textbox(rect, chunk, fontsize=font_size, fontname=font_name, lineheight=1.45)
        remaining = remaining[split_at:].lstrip()
    if title:
        document.set_metadata({"title": title})
    document.save(output_path, garbage=3, deflate=True)
    document.close()


def export_pdf_with_annotations(source_pdf_path: str, output_path: str, annotations: Sequence[Dict[str, Any]] | None = None) -> Dict[str, Any]:
    annotations = list(annotations or [])
    shutil.copy2(source_pdf_path, output_path)
    document = fitz.open(output_path)
    note_offsets: Dict[int, float] = {}
    applied_count = 0
    warnings: List[str] = []

    for item in annotations:
        try:
            page_index = max(0, int(item.get("page", 1) or 1) - 1)
        except (TypeError, ValueError):
            page_index = 0
        if page_index >= len(document):
            page_index = len(document) - 1
        if page_index < 0:
            continue
        page = document[page_index]
        text = str(item.get("text") or "").strip()
        kind = str(item.get("kind") or "note").strip().lower()
        target_text = str(item.get("target_text") or "").strip()
        if kind == "highlight" and not target_text:
            warnings.append(f"第 {page_index + 1} 页高亮缺少目标文字")
            continue
        if kind != "highlight" and not text:
            continue
        y_offset = note_offsets.get(page_index, 0.0)
        anchor_y = 48 + y_offset
        note_offsets[page_index] = y_offset + 72
        if kind == "free_text":
            rect = fitz.Rect(36, anchor_y, min(page.rect.width - 36, 320), anchor_y + 56)
            annot = page.add_freetext_annot(rect, text, fontsize=9, text_color=(0.18, 0.27, 0.49), fill_color=(0.96, 0.98, 1.0))
        elif kind == "highlight":
            rects = page.search_for(target_text)
            if not rects:
                warnings.append(f"第 {page_index + 1} 页未找到要高亮的文字：{target_text[:24]}")
                continue
            annot = page.add_highlight_annot(rects)
            color = _parse_annotation_color(item.get("color"))
            if color:
                annot.set_colors(stroke=color)
            if text:
                annot.set_info(content=text)
        else:
            annot = page.add_text_annot(fitz.Point(48, anchor_y), text)
        annot.update()
        applied_count += 1

    if annotations:
        document.saveIncr()
    document.close()
    return {"applied_count": applied_count, "warning_count": len(warnings), "warnings": warnings}


def _parse_annotation_color(value: Any) -> tuple[float, float, float] | None:
    raw = str(value or "").strip().lstrip("#")
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", raw):
        return None
    return (
        int(raw[0:2], 16) / 255.0,
        int(raw[2:4], 16) / 255.0,
        int(raw[4:6], 16) / 255.0,
    )


def _patch_markdown_block(original_raw: str, current_node) -> tuple[str, str]:
    tag = getattr(current_node, "tag", "").lower()
    if tag in {"ul", "ol"}:
        original_items = _parse_original_list_items(original_raw)
        current_items = [_serialize_list_item(li, 1)[0] if _serialize_list_item(li, 1) else "" for li in current_node.findall("./li")]
        if original_items and len(original_items) == len(current_items):
            rebuilt_lines: List[str] = []
            changed = 0
            for original_item, current_text in zip(original_items, current_items):
                if original_item["text"].strip() == current_text.strip():
                    rebuilt_lines.append(original_item["raw"])
                else:
                    rebuilt_lines.append(f"{original_item['prefix']}{current_text}")
                    changed += 1
            return "\n".join(rebuilt_lines), "" if changed < len(current_items) else "列表块已整体重写为新的 Markdown 写法。"
        return _serialize_block_to_markdown(current_node, 0), "列表结构已变化，已按新结构重写该块。"
    return _serialize_block_to_markdown(current_node, 0), ""


def _parse_original_list_items(raw_block: str) -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    for line in (raw_block or "").splitlines():
        match = re.match(r"^(\s*(?:[-*+]\s+|\d+\.\s+))(.*)$", line)
        if not match:
            return []
        items.append({"prefix": match.group(1), "text": match.group(2), "raw": line})
    return items


def _serialize_block_to_markdown(node, depth: int) -> str:
    tag = getattr(node, "tag", "").lower()
    if tag == "p":
        return _serialize_inline_children(node).strip()
    if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        level = int(tag[1])
        return f"{'#' * level} {_serialize_inline_children(node).strip()}"
    if tag == "blockquote":
        inner_blocks = [_serialize_block_to_markdown(child, depth) for child in node if _serialize_block_to_markdown(child, depth).strip()]
        if not inner_blocks:
            return "> " + _serialize_inline_children(node).strip()
        return "\n".join("> " + line if line else ">" for block in inner_blocks for line in block.splitlines())
    if tag == "ul":
        return _serialize_list(node, ordered=False, depth=depth)
    if tag == "ol":
        return _serialize_list(node, ordered=True, depth=depth)
    if tag == "pre":
        code_node = node.find("./code")
        code_text = "".join(code_node.itertext()) if code_node is not None else "".join(node.itertext())
        language = ""
        if code_node is not None:
            class_name = code_node.attrib.get("class", "")
            match = re.search(r"language-([A-Za-z0-9_+-]+)", class_name)
            if match:
                language = match.group(1)
        return f"```{language}\n{code_text.rstrip()}\n```"
    if tag == "table":
        return _serialize_table(node)
    if tag == "hr":
        return "---"
    return _serialize_inline_children(node).strip()


def _serialize_list(node, ordered: bool, depth: int) -> str:
    lines: List[str] = []
    for index, li in enumerate(node.findall("./li"), start=1):
        prefix = f"{index}. " if ordered else "- "
        child_lines = _serialize_list_item(li, depth + 1)
        if not child_lines:
            lines.append(prefix.rstrip())
            continue
        first, *rest = child_lines
        lines.append(("  " * depth) + prefix + first)
        for line in rest:
            lines.append(("  " * (depth + 1)) + line)
    return "\n".join(lines)


def _serialize_list_item(node, depth: int) -> List[str]:
    lines: List[str] = []
    leading_parts: List[str] = []
    for child in node:
        tag = getattr(child, "tag", "").lower()
        if tag in {"ul", "ol"}:
            nested = _serialize_block_to_markdown(child, depth)
            if nested:
                lines.extend(nested.splitlines())
            continue
        if tag == "p":
            text = _serialize_inline_children(child).strip()
            if text:
                if not leading_parts:
                    leading_parts.append(text)
                else:
                    lines.append(text)
            continue
        block_text = _serialize_block_to_markdown(child, depth).strip()
        if block_text:
            if not leading_parts:
                leading_parts.append(block_text)
            else:
                lines.extend(block_text.splitlines())
    if not list(node):
        text = _serialize_inline_children(node).strip()
        if text:
            leading_parts.append(text)
    return leading_parts + lines


def _serialize_table(node) -> str:
    rows = []
    for tr in node.xpath("./thead/tr|./tbody/tr|./tr"):
        cells = [normalize_markdown_text(_serialize_inline_children(cell)) for cell in tr.xpath("./th|./td")]
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    header = rows[0]
    separator = ["---"] * len(header)
    body = rows[1:] if len(rows) > 1 else []
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(separator) + " |",
    ]
    for row in body:
        padded = row + [""] * (len(header) - len(row))
        lines.append("| " + " | ".join(padded[: len(header)]) + " |")
    return "\n".join(lines)


def _serialize_inline_children(node) -> str:
    parts: List[str] = []
    if node.text:
        parts.append(normalize_markdown_text(node.text))
    for child in node:
        parts.append(_serialize_inline_node(child))
        if child.tail:
            parts.append(normalize_markdown_text(child.tail))
    return "".join(parts)


def _serialize_inline_node(node) -> str:
    tag = getattr(node, "tag", "").lower()
    if tag in {"strong", "b"}:
        return f"**{_serialize_inline_children(node)}**"
    if tag in {"em", "i"}:
        return f"*{_serialize_inline_children(node)}*"
    if tag == "code":
        return f"`{_serialize_inline_children(node)}`"
    if tag == "a":
        href = node.attrib.get("href", "").strip()
        text = _serialize_inline_children(node) or href
        return f"[{text}]({href})" if href else text
    if tag == "br":
        return "  \n"
    if tag in {"span", "u", "mark", "s", "del"}:
        return _serialize_inline_children(node)
    if tag == "img":
        alt = node.attrib.get("alt", "").strip() or "image"
        src = node.attrib.get("src", "").strip()
        return f"![{alt}]({src})" if src else f"[{alt}]"
    return _serialize_inline_children(node)


def normalize_markdown_text(value: str) -> str:
    text = str(value or "")
    text = text.replace("\xa0", " ")
    return text


def _canonicalize_fragment_html(fragment_html: str) -> str:
    wrapper = lxml_html.fragment_fromstring(fragment_html or "<div></div>", create_parent="div")
    for element in wrapper.iter():
        if not isinstance(element.tag, str):
            continue
        for attr in list(element.attrib.keys()):
            if attr not in {"href", "src"}:
                element.attrib.pop(attr, None)
        if element.text:
            element.text = re.sub(r"\s+", " ", element.text)
        if element.tail:
            element.tail = re.sub(r"\s+", " ", element.tail)
    parts = []
    for child in wrapper:
        parts.append(lxml_html.tostring(child, encoding="unicode", with_tail=False, method="html"))
    return "".join(parts).strip()


def _is_meaningful_block(node) -> bool:
    if not isinstance(getattr(node, "tag", None), str):
        return False
    text = "".join(node.itertext()).strip()
    if text:
        return True
    return node.tag.lower() in {"table", "hr", "img", "pre", "ul", "ol", "blockquote"}
