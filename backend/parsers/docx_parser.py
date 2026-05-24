"""
DOCX parser.
"""
import io
import os
import posixpath
import tempfile
import zipfile
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET

from docx import Document
from docx.oxml.ns import qn
from services.fill_target_service import build_section_context_model


class DocxParser:
    """Parse Word documents: paragraphs, tables, headings, and embedded images."""

    _REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

    def _resolve_relationship_target(self, rels_name: str, target: str) -> str:
        if rels_name == "_rels/.rels":
            return target.lstrip("/")

        parts = rels_name.split("/")
        if len(parts) < 2 or parts[-2] != "_rels":
            return target.lstrip("/")

        source_name = parts[-1][:-5]
        owner = "/".join(parts[:-2] + [source_name])
        base_dir = posixpath.dirname(owner)
        normalized = posixpath.normpath(posixpath.join(base_dir, target))
        return normalized.lstrip("/")

    def _repair_missing_relationship_parts(self, file_path: str) -> Optional[str]:
        try:
            archive = zipfile.ZipFile(file_path, "r")
        except Exception:
            return None

        with archive:
            members = archive.infolist()
            names = {info.filename for info in members}
            replacements: Dict[str, bytes] = {}
            repaired = False

            for info in members:
                if not info.filename.endswith(".rels"):
                    continue
                try:
                    root = ET.fromstring(archive.read(info.filename))
                except Exception:
                    continue

                changed = False
                for rel in list(root):
                    if not rel.tag.endswith("Relationship"):
                        continue
                    if rel.attrib.get("TargetMode") == "External":
                        continue
                    target = rel.attrib.get("Target", "")
                    if not target:
                        continue
                    target_name = self._resolve_relationship_target(info.filename, target)
                    if target_name not in names:
                        root.remove(rel)
                        changed = True

                if changed:
                    replacements[info.filename] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                    repaired = True

            if not repaired:
                return None

            temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".docx")
            temp_path = temp_file.name
            temp_file.close()

            with zipfile.ZipFile(temp_path, "w") as repaired_zip:
                repaired_zip.comment = archive.comment
                for info in members:
                    payload = replacements.get(info.filename, archive.read(info.filename))
                    cloned = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                    cloned.compress_type = info.compress_type
                    cloned.comment = info.comment
                    cloned.create_system = info.create_system
                    cloned.create_version = info.create_version
                    cloned.extract_version = info.extract_version
                    cloned.flag_bits = info.flag_bits
                    cloned.volume = info.volume
                    cloned.internal_attr = info.internal_attr
                    cloned.external_attr = info.external_attr
                    cloned.extra = info.extra
                    repaired_zip.writestr(cloned, payload)

            return temp_path

    def _open_document_with_repair(self, file_path: str):
        repaired_path = None
        try:
            return Document(file_path), repaired_path
        except KeyError as exc:
            if "There is no item named" not in str(exc):
                raise
            repaired_path = self._repair_missing_relationship_parts(file_path)
            if not repaired_path:
                raise
            return Document(repaired_path), repaired_path

    def _max_images_to_process(self, profile: str, candidate_count: int = 0) -> int:
        if profile == "fast":
            return 3
        if profile == "accurate":
            return max(24, candidate_count)
        # balanced: cover all candidates, capped at 20
        return max(10, min(candidate_count, 20))

    def _max_image_ocr_attempts(self, profile: str, candidate_count: int = 0) -> int:
        base = self._max_images_to_process(profile, candidate_count)
        if profile == "fast":
            return base
        if profile == "accurate":
            return max(base * 3, 48)
        return max(base * 2, 20)

    def _max_heavy_image_upgrades(self, profile: str, selected_images: int) -> int:
        if selected_images <= 0 or profile == "fast":
            return 0
        if profile == "accurate":
            return min(8, max(2, (selected_images + 1) // 2))
        if selected_images <= 4:
            return 1
        if selected_images <= 8:
            return 2
        return min(4, max(2, selected_images // 3))

    def _adjust_image_budget_for_native_tables(
        self,
        profile: str,
        native_table_count: int,
        max_images: int,
        max_ocr_attempts: int,
    ) -> Tuple[int, int]:
        if native_table_count < 8:
            return max_images, max_ocr_attempts

        if native_table_count >= 15:
            if profile == "accurate":
                return min(max_images, 6), min(max_ocr_attempts, 10)
            return min(max_images, 4), min(max_ocr_attempts, 6)

        if profile == "accurate":
            return min(max_images, 10), min(max_ocr_attempts, 16)
        return min(max_images, 6), min(max_ocr_attempts, 10)

    def _adjust_heavy_budget_for_native_tables(self, native_table_count: int, heavy_budget: int) -> int:
        if native_table_count >= 15:
            return min(1, heavy_budget)
        if native_table_count >= 8:
            return min(2, heavy_budget)
        return heavy_budget

    def _extract_image_rel_ids_from_paragraph(self, para) -> List[str]:
        rel_ids: List[str] = []
        try:
            blips = para._element.xpath(".//*[local-name()='blip']")
            for blip in blips:
                rid = blip.get(qn("r:embed")) or blip.get(qn("r:link"))
                if rid:
                    rel_ids.append(rid)
        except Exception:
            pass
        return rel_ids

    def _extract_image_rel_ids_from_body(self, doc) -> List[str]:
        rel_ids: List[str] = []
        try:
            blips = doc.element.body.xpath(".//*[local-name()='blip']")
            for blip in blips:
                rid = blip.get(qn("r:embed")) or blip.get(qn("r:link"))
                if rid:
                    rel_ids.append(rid)
        except Exception:
            pass
        return rel_ids

    def _extract_image_dimensions(self, image_blob: bytes) -> Optional[Tuple[int, int]]:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(image_blob)) as im:
                return int(im.width), int(im.height)
        except Exception:
            return None

    def _should_ocr_dimensions(self, width: int, height: int, profile: str) -> bool:
        area = width * height
        if profile == "fast":
            return width >= 260 and height >= 160 and area >= 60000
        if profile == "balanced":
            # Keep modest-sized chart images while filtering tiny icons.
            return width >= 96 and height >= 64 and area >= 10000
        return width >= 72 and height >= 45 and area >= 6000

    def _should_ocr_image(self, image_blob: bytes, profile: str) -> bool:
        """
        Filter tiny icons to avoid wasting OCR time in mixed-content documents.
        """
        dims = self._extract_image_dimensions(image_blob)
        if not dims:
            return False

        w, h = dims
        return self._should_ocr_dimensions(w, h, profile)

    def _part_key(self, part) -> str:
        partname = getattr(part, "partname", None)
        if partname:
            return str(partname)
        return f"part:{id(part)}"

    def _iter_image_relationships(self, root_part):
        queue = [root_part]
        visited_parts = set()

        while queue:
            part = queue.pop(0)
            part_key = self._part_key(part)
            if part_key in visited_parts:
                continue
            visited_parts.add(part_key)

            rels = getattr(part, "rels", {}) or {}
            for rid, rel in rels.items():
                reltype = getattr(rel, "reltype", "") or ""
                if "image" in reltype:
                    yield part_key, rid, rel

                try:
                    target_part = rel.target_part
                except Exception:
                    target_part = None
                if target_part is not None and hasattr(target_part, "rels"):
                    queue.append(target_part)

    def _image_candidate_score(self, width: int, height: int, hinted: bool) -> float:
        area = width * height
        short_edge = min(width, height)
        long_edge = max(width, height)
        aspect = long_edge / max(short_edge, 1)

        score = 0.0
        score += min(area, 2_500_000) / 75000.0
        score += min(short_edge, 1200) / 90.0
        if 0.45 <= aspect <= 4.2:
            score += 3.5
        elif aspect <= 6.0:
            score += 1.0
        else:
            score -= 2.0
        if hinted:
            score += 2.5
        return score

    def _collect_image_candidates(self, doc, profile: str) -> List[Dict[str, Any]]:
        main_part_key = self._part_key(doc.part)
        body_rel_ids = self._extract_image_rel_ids_from_body(doc)
        body_rel_order: Dict[str, int] = {}
        for idx, rid in enumerate(body_rel_ids):
            if rid not in body_rel_order:
                body_rel_order[rid] = idx

        candidates_by_key: Dict[str, Dict[str, Any]] = {}
        for part_key, rid, rel in self._iter_image_relationships(doc.part):
            try:
                image_blob = rel.target_part.blob
            except Exception:
                continue

            dims = self._extract_image_dimensions(image_blob)
            if not dims:
                continue
            width, height = dims
            if not self._should_ocr_dimensions(width, height, profile):
                continue

            hinted = part_key == main_part_key and rid in body_rel_order
            order = body_rel_order.get(rid, 10**9)

            try:
                target_partname = str(getattr(rel.target_part, "partname", "") or "")
            except Exception:
                target_partname = ""
            key = target_partname or f"{part_key}:{rid}"

            score = self._image_candidate_score(width, height, hinted)
            candidate = {
                "key": key,
                "rel": rel,
                "width": width,
                "height": height,
                "area": width * height,
                "hinted": hinted,
                "order": order,
                "score": score,
            }

            existing = candidates_by_key.get(key)
            if not existing:
                candidates_by_key[key] = candidate
                continue

            if hinted and not existing.get("hinted"):
                existing["hinted"] = True
                existing["order"] = order
            elif hinted:
                existing["order"] = min(existing.get("order", order), order)

            if score > existing.get("score", 0.0):
                candidates_by_key[key] = candidate
            else:
                existing["score"] = self._image_candidate_score(
                    int(existing.get("width", width)),
                    int(existing.get("height", height)),
                    bool(existing.get("hinted", False)),
                )

        return list(candidates_by_key.values())

    def _pick_coverage_candidates(self, ordered_candidates: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
        if limit <= 0 or not ordered_candidates:
            return []
        if len(ordered_candidates) <= limit:
            return list(ordered_candidates)

        n = len(ordered_candidates)
        picked: List[Dict[str, Any]] = []
        for i in range(limit):
            start = int(i * n / limit)
            end = int((i + 1) * n / limit)
            if end <= start:
                end = start + 1
            bucket = ordered_candidates[start:end]
            if not bucket:
                continue
            # Keep coverage across the full document instead of only early relationships.
            best = max(bucket, key=lambda c: (c.get("score", 0.0), -c.get("order", 10**9)))
            picked.append(best)

        picked.sort(key=lambda c: c.get("order", 10**9))
        return picked

    def _prioritize_image_candidates(self, candidates: List[Dict[str, Any]], target_images: int) -> List[Dict[str, Any]]:
        if not candidates:
            return []

        hinted = [c for c in candidates if c.get("hinted")]
        hinted.sort(key=lambda c: c.get("order", 10**9))
        non_hinted = [c for c in candidates if not c.get("hinted")]
        non_hinted.sort(key=lambda c: (-c.get("score", 0.0), c.get("order", 10**9)))

        primary = self._pick_coverage_candidates(hinted, min(target_images, len(hinted)))
        selected_keys = {c.get("key") for c in primary}

        remaining_hinted = [c for c in hinted if c.get("key") not in selected_keys]
        remaining_hinted.sort(key=lambda c: (-c.get("score", 0.0), c.get("order", 10**9)))

        return primary + remaining_hinted + non_hinted

    def _heavy_upgrade_priority(self, image_result: Dict[str, Any]) -> float:
        metadata = image_result.get("metadata", {}) or {}
        reasons = str(metadata.get("ocr_stage2_candidate_reason", "") or "").split(",")
        weights = {
            "missing_structured_table": 3.2,
            "weak_structure_score": 2.7,
            "grid_only_layout": 1.4,
            "low_confidence": 2.2,
            "many_low_conf_boxes": 1.8,
            "too_few_boxes": 1.3,
        }

        score = 0.0
        for reason in reasons:
            reason = reason.strip()
            if reason:
                score += weights.get(reason, 0.6)

        image_type = str(metadata.get("image_type", "") or "")
        if image_type == "chart":
            # Chart images (statistical graphs): heavy OCR upgrade provides
            # almost zero marginal value — skip entirely to save ~8-12s each
            return 0.0
        elif image_type == "table":
            score += 1.1
        elif image_type == "other":
            score += 0.5

        if not metadata.get("has_preferred_structure"):
            score += 1.4

        score += max(0.0, 4.2 - float(metadata.get("structured_table_score", 0.0) or 0.0)) * 1.1
        score += max(0.0, 0.88 - float(metadata.get("ocr_confidence", 0.0) or 0.0)) * 4.0
        score += max(0.0, float(metadata.get("ocr_low_conf_ratio", 0.0) or 0.0) - 0.08) * 2.5
        score += max(0, 12 - len(image_result.get("ocr_items", []) or [])) * 0.08
        return score

    def _parse_image_rel(self, rel, profile: str, allow_heavy: bool = True) -> Dict[str, Any]:
        if "image" not in (rel.reltype or ""):
            return {}

        try:
            image_blob = rel.target_part.blob
        except Exception:
            return {}

        if not self._should_ocr_image(image_blob, profile):
            return {}

        suffix = os.path.splitext(getattr(rel, "target_ref", "") or "")[-1] or ".png"

        from .image_parser import ImageParser

        parser = ImageParser()
        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(image_blob)
                tmp_path = tmp.name
            return parser.parse(tmp_path, profile=profile, allow_heavy=allow_heavy)
        except Exception:
            return {}
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    def _append_image_result(
        self,
        image_index: int,
        image_result: Dict[str, Any],
        result: Dict[str, Any],
        full_text_parts: List[str],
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
            "type": image_type,
            "text_content": image_text,
            "tables": image_tables,
            "ocr_items": image_result.get("ocr_items", []) or [],
            "metadata": metadata,
        })

        full_text_parts.append(f"\n[图片{image_index}] 类型: {image_type}")
        if image_text:
            full_text_parts.append(image_text)

        for t in image_tables:
            headers = t.get("headers", []) or []
            rows = t.get("rows", []) or []
            if not headers and not rows:
                continue

            table_index = len(result["tables"])
            result["tables"].append({
                "index": table_index,
                "headers": headers,
                "rows": rows,
                "raw": [headers] + rows if headers else rows,
                "from_image": True,
                "image_index": image_index,
                "image_type": image_type,
                "source": t.get("source", "image_ocr"),
            })

            full_text_parts.append(f"[图片表格{image_index}-{table_index}]")
            if headers:
                full_text_parts.append(" | ".join(str(x) for x in headers))
            for row in rows:
                full_text_parts.append(" | ".join(str(x) for x in row))

        return True

    def parse(self, file_path: str, profile: str = "balanced", skip_images: bool = False) -> Dict[str, Any]:
        """Parse a DOCX file.

        Args:
            file_path: Path to the .docx file.
            profile: OCR profile — 'fast', 'balanced', or 'accurate'.
            skip_images: If True, skip image OCR entirely (text + native tables only).
                         Used by the pipeline to get quick text for parallel LLM extraction.
        """
        doc, repaired_path = self._open_document_with_repair(file_path)
        try:
            result = {
                "type": "docx",
                "paragraphs": [],
                "tables": [],
                "full_text": "",
                "structure": [],
                "images": [],
            }

            full_text_parts: List[str] = []

            # Paragraphs.
            for para in doc.paragraphs:
                text = para.text.strip()
                if text:
                    style_name = para.style.name if para.style else ""
                    is_heading = style_name.startswith("Heading") or style_name.startswith("标题")
                    level = 0
                    if is_heading:
                        try:
                            level = int(style_name.split()[-1]) if any(c.isdigit() for c in style_name) else 1
                        except Exception:
                            level = 1

                    para_info = {
                        "text": text,
                        "style": style_name,
                        "is_heading": is_heading,
                        "level": level
                    }
                    result["paragraphs"].append(para_info)

                    if is_heading:
                        prefix = "#" * level + " " if level > 0 else "# "
                        full_text_parts.append(f"\n{prefix}{text}\n")
                        result["structure"].append({"level": level, "title": text})
                    else:
                        full_text_parts.append(text)

            # Native Word tables.
            for table in doc.tables:
                table_data = []
                for row in table.rows:
                    row_data = [cell.text.strip() for cell in row.cells]
                    table_data.append(row_data)

                if table_data:
                    table_index = len(result["tables"])
                    result["tables"].append({
                        "index": table_index,
                        "headers": table_data[0] if table_data else [],
                        "rows": table_data[1:] if len(table_data) > 1 else [],
                        "raw": table_data
                    })
                    full_text_parts.append(f"\n[表格{table_index + 1}]")
                    for row in table_data:
                        full_text_parts.append(" | ".join(row))

            # Early return for skip_images mode (方案 F pipeline support)
            if skip_images:
                result["full_text"] = "\n".join(full_text_parts)
                return result

            native_table_count = len(result["tables"])

            # Collect image candidates from the full relationship graph (body/header/footer/textbox...),
            # then OCR with coverage-priority to reduce misses caused by relation-order truncation.
            image_candidates = self._collect_image_candidates(doc, profile=profile)
            candidate_count = len(image_candidates)

            # Adaptive budget: ensure balanced mode covers ALL images (方案 E)
            max_images = self._max_images_to_process(profile, candidate_count)
            max_ocr_attempts = self._max_image_ocr_attempts(profile, candidate_count)
            max_images, max_ocr_attempts = self._adjust_image_budget_for_native_tables(
                profile,
                native_table_count,
                max_images,
                max_ocr_attempts,
            )

            prioritized_candidates = self._prioritize_image_candidates(image_candidates, target_images=max_images)

            # Serial light-OCR pass (CPU-bound via RapidOCR — threading ineffective due to GIL)
            ocr_attempts = 0
            parsed_image_entries: List[Dict[str, Any]] = []
            for candidate in prioritized_candidates:
                if len(parsed_image_entries) >= max_images or ocr_attempts >= max_ocr_attempts:
                    break
                rel = candidate.get("rel")
                if not rel:
                    continue

                ocr_attempts += 1
                image_result = self._parse_image_rel(rel, profile=profile, allow_heavy=False)
                if not image_result:
                    continue
                parsed_image_entries.append({"candidate": candidate, "image_result": image_result})

            heavy_budget = self._max_heavy_image_upgrades(profile, len(parsed_image_entries))
            heavy_budget = self._adjust_heavy_budget_for_native_tables(native_table_count, heavy_budget)
            if heavy_budget > 0:
                upgrade_targets: List[Tuple[float, int]] = []
                for idx, entry in enumerate(parsed_image_entries):
                    image_result = entry.get("image_result", {}) or {}
                    metadata = image_result.get("metadata", {}) or {}
                    if not metadata.get("ocr_stage2_candidate_triggered"):
                        continue
                    priority = self._heavy_upgrade_priority(image_result)
                    if priority <= 0:
                        continue
                    upgrade_targets.append((priority, idx))

                upgrade_targets.sort(key=lambda item: item[0], reverse=True)
                for _, idx in upgrade_targets[:heavy_budget]:
                    entry = parsed_image_entries[idx]
                    rel = (entry.get("candidate", {}) or {}).get("rel")
                    if not rel:
                        continue
                    upgraded_result = self._parse_image_rel(rel, profile=profile, allow_heavy=True)
                    if upgraded_result:
                        parsed_image_entries[idx]["image_result"] = upgraded_result

            for entry in parsed_image_entries:
                image_result = entry.get("image_result", {}) or {}
                image_index = len(result["images"]) + 1
                self._append_image_result(image_index, image_result, result, full_text_parts)

            result["full_text"] = "\n".join(full_text_parts)
            return result
        finally:
            if repaired_path and os.path.exists(repaired_path):
                try:
                    os.remove(repaired_path)
                except OSError:
                    pass

    def _detect_orientation(self, table) -> str:
        """Detect Word table orientation."""
        rows_data = []
        for row in table.rows:
            row_data = [cell.text.strip() for cell in row.cells]
            if any(cell for cell in row_data):
                rows_data.append(row_data)

        if not rows_data:
            return "horizontal"

        num_rows = len(rows_data)
        num_cols = max(len(r) for r in rows_data) if rows_data else 0

        if num_rows <= 1:
            return "horizontal"

        first_col_all_text = True
        first_col_count = 0
        for row in rows_data:
            if row and row[0].strip():
                first_col_count += 1
                try:
                    float(row[0].strip())
                    first_col_all_text = False
                except ValueError:
                    pass

        if num_cols <= 3 and num_rows >= 3 and first_col_all_text and first_col_count >= num_rows * 0.8:
            return "vertical"

        return "horizontal"

    def get_template_structure(self, file_path: str) -> Dict[str, Any]:
        """Parse Word template table structure (horizontal/vertical)."""
        doc, repaired_path = self._open_document_with_repair(file_path)
        try:
            template = {
                "type": "docx_template",
                "tables": [],
                "fields": [],
                "sheets": []
            }

            table_contexts: List[Dict[str, Any]] = []
            pending_paragraphs: List[str] = []
            for child in doc.element.body.iterchildren():
                local_tag = str(child.tag).split("}")[-1]
                if local_tag == "p":
                    text = "".join(child.itertext()).strip()
                    if text:
                        pending_paragraphs.append(text)
                        pending_paragraphs = pending_paragraphs[-4:]
                elif local_tag == "tbl":
                    table_contexts.append(
                        {
                            "paragraphs": list(pending_paragraphs),
                            "text": "\n".join(pending_paragraphs).strip(),
                        }
                    )
                    pending_paragraphs = []

            for i, table in enumerate(doc.tables):
                orientation = self._detect_orientation(table)
                raw_context = table_contexts[i] if i < len(table_contexts) else {"paragraphs": [], "text": ""}

                table_info = {
                    "index": i,
                    "name": str(i),
                    "headers": [],
                    "empty_cells": [],
                    "rows": [],
                    "orientation": orientation,
                    "context_paragraphs": list(raw_context.get("paragraphs", []) or []),
                    "context_text": str(raw_context.get("text", "") or "").strip(),
                }

                if orientation == "vertical":
                    for r_idx, row in enumerate(table.rows):
                        row_data = [cell.text.strip() for cell in row.cells]
                        if row_data and row_data[0].strip():
                            table_info["headers"].append({
                                "row": r_idx,
                                "col": 0,
                                "name": row_data[0].strip()
                            })
                        table_info["rows"].append(row_data)
                else:
                    for r_idx, row in enumerate(table.rows):
                        row_data = [cell.text.strip() for cell in row.cells]
                        table_info["rows"].append(row_data)
                        if r_idx == 0:
                            for c_idx, cell_text in enumerate(row_data):
                                if cell_text:
                                    table_info["headers"].append({"col": c_idx, "name": cell_text})
                        elif r_idx > 0:
                            for c_idx, cell_text in enumerate(row_data):
                                if not cell_text:
                                    table_info["empty_cells"].append({"row": r_idx, "col": c_idx})

                header_names = [str(header.get("name", "") or "").strip() for header in table_info["headers"]]
                table_info["section_context"] = build_section_context_model(
                    table_info.get("context_text", ""),
                    header_names,
                    orientation=orientation,
                )

                template["tables"].append(table_info)
                template["sheets"].append(table_info)
                for h in table_info["headers"]:
                    template["fields"].append(h["name"])

            return template
        finally:
            if repaired_path and os.path.exists(repaired_path):
                try:
                    os.remove(repaired_path)
                except OSError:
                    pass
