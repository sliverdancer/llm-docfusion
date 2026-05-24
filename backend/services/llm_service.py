"""
LLM service layer for DeepSeek-compatible chat completions.
"""
import json
import logging
import re
from typing import Any, Dict, List, Optional

from openai import OpenAI

from config import (
    DOC_OP_LLM_MAX_RETRIES,
    DOC_OP_LLM_TIMEOUT_SECONDS,
    LLM_API_KEY,
    LLM_BASE_URL,
    LLM_MODEL,
    LLM_REASONER_MODEL,
    LLM_API_TIMEOUT_SECONDS,
    LLM_EXTRACT_API_KEY,
    LLM_EXTRACT_BASE_URL,
    LLM_EXTRACT_MODEL,
)

logger = logging.getLogger(__name__)


class LLMService:
    """Wrapper around the configured LLM provider."""

    def __init__(self):
        self.client = OpenAI(api_key=LLM_API_KEY, base_url=LLM_BASE_URL)
        # 提取专用快速模型（GLM-4-Flash），独立于主模型
        self.extract_client = OpenAI(api_key=LLM_EXTRACT_API_KEY, base_url=LLM_EXTRACT_BASE_URL)
        self.extract_model = LLM_EXTRACT_MODEL

    def _call(
        self,
        messages: list,
        max_tokens: int = 4096,
        model: str = None,
        timeout_seconds: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> str:
        """Invoke the LLM API and return plain text content."""
        try:
            timeout = timeout_seconds if timeout_seconds is not None else LLM_API_TIMEOUT_SECONDS
            client = self.client
            option_kwargs = {}
            if timeout is not None:
                option_kwargs["timeout"] = timeout
            if max_retries is not None:
                option_kwargs["max_retries"] = max_retries
            if option_kwargs:
                client = client.with_options(**option_kwargs)
            response = client.chat.completions.create(
                model=model or LLM_MODEL,
                messages=messages,
                max_tokens=max_tokens,
                temperature=0.1,
                stream=False,
            )
            return response.choices[0].message.content or ""
        except Exception as exc:
            logger.error(f"LLM API call failed: {exc}")
            raise

    def _call_with_fallback(
        self,
        messages: list,
        max_tokens: int = 4096,
        timeout_seconds: Optional[float] = None,
    ) -> str:
        """Try DeepSeek first; on timeout/error, fallback to Qwen3.5-Flash.

        This avoids blocking the pipeline when DeepSeek API is throttled
        while maintaining result quality on the primary path.
        """
        try:
            return self._call(
                messages,
                max_tokens=max_tokens,
                timeout_seconds=timeout_seconds,
                max_retries=0,
            )
        except Exception as primary_exc:
            logger.warning(
                "DeepSeek API failed (%s), falling back to Qwen3.5-Flash",
                primary_exc,
            )
            try:
                return self._call_extract(
                    messages,
                    max_tokens=max_tokens,
                    timeout_seconds=25,
                    max_retries=0,
                )
            except Exception as fallback_exc:
                logger.error("Qwen3.5-Flash fallback also failed: %s", fallback_exc)
                raise primary_exc

    def _strip_code_fence(self, text: str) -> str:
        text = str(text or "").strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
        return text.strip()

    def _parse_json_array(self, text: str) -> List[Dict]:
        text = self._strip_code_fence(text)
        try:
            data = json.loads(text)
            if isinstance(data, list):
                return data
            return []
        except json.JSONDecodeError:
            # Attempt 1: find a complete [...] block
            match = re.search(r"\[.*\]", text, re.DOTALL)
            if match:
                try:
                    data = json.loads(match.group())
                    if isinstance(data, list):
                        return data
                except Exception:
                    pass
            # Attempt 2: repair truncated JSON (max_tokens hit)
            # Find the last complete object "}", close the array
            last_brace = text.rfind("}")
            if last_brace > 0:
                bracket_start = text.find("[")
                if bracket_start >= 0:
                    repaired = text[bracket_start:last_brace + 1] + "]"
                    try:
                        data = json.loads(repaired)
                        if isinstance(data, list):
                            logger.info(f"Repaired truncated JSON array: {len(data)} items recovered")
                            return data
                    except Exception:
                        pass
            return []

    def _parse_json_object(self, text: str) -> Dict[str, Any]:
        text = self._strip_code_fence(text)
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
            return {}
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", text, re.DOTALL)
            if match:
                try:
                    data = json.loads(match.group())
                    if isinstance(data, dict):
                        return data
                except Exception:
                    pass
            return {}


    def _split_text_by_paragraphs(self, text: str, target_size: int = 5000) -> List[str]:
        """Split text into chunks at paragraph boundaries.

        Prefers splitting at double-newline (paragraph) boundaries.
        Falls back to single-newline boundaries, then hard-cuts
        only when no break point is found within *target_size* chars.
        """
        chunks: List[str] = []
        remaining = str(text or "").strip()
        while remaining:
            if len(remaining) <= target_size:
                chunks.append(remaining)
                break
            # Try to find a paragraph boundary within the target window.
            break_point = -1
            for sep in ("\n\n", "\n"):
                candidate = remaining.rfind(sep, target_size // 2, target_size)
                if candidate > 0:
                    break_point = candidate + len(sep)
                    break
            if break_point <= 0:
                break_point = target_size
            chunk = remaining[:break_point].strip()
            if chunk:
                chunks.append(chunk)
            remaining = remaining[break_point:].strip()
        return [c for c in chunks if c]

    def extract_key_info(
        self,
        text_chunk: str,
        filename: str = "",
        timeout_seconds: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> List[Dict]:
        """Extract generic key-value style info from a text chunk.

        For large texts (>3500 chars), splits into smaller chunks and processes
        each separately to avoid DeepSeek API timeouts.
        """
        text = str(text_chunk or "").strip()
        if not text:
            return []

        _CHUNK_SIZE = 2000
        if len(text) <= _CHUNK_SIZE + 500:
            # Small text: single-shot extraction
            return self._extract_key_info_single(text, filename, timeout_seconds, max_retries)

        # Large text: split into chunks and extract each IN PARALLEL
        chunks = self._split_text_by_paragraphs(text, target_size=_CHUNK_SIZE)
        all_items: List[Dict] = []
        seen_keys: set = set()

        import concurrent.futures
        import time as _time
        max_workers = min(len(chunks), 3)  # Qwen3.5-Flash supports 5-10 QPS

        def _extract_chunk(chunk_data):
            idx, chunk = chunk_data
            if idx > 0:
                _time.sleep(0.5)  # Stagger requests to avoid rate limiting
            try:
                return idx, self._extract_key_info_single(
                    chunk, filename,
                    timeout_seconds=timeout_seconds,
                    max_retries=max_retries,
                )
            except Exception as exc:
                logger.warning(f"Key info chunk {idx+1}/{len(chunks)} failed: {exc}")
                return idx, []

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = executor.map(_extract_chunk, enumerate(chunks))
            for idx, items in futures:
                for item in items:
                    key = (
                        str(item.get("field_name", "")).strip(),
                        str(item.get("field_value", "")).strip(),
                    )
                    if key[0] and key not in seen_keys:
                        seen_keys.add(key)
                        all_items.append(item)
        logger.info(f"Parallel chunked extraction: {len(all_items)} items from {len(chunks)} chunks ({max_workers} workers)")
        return all_items

    def _call_extract(
        self,
        messages: list,
        max_tokens: int = 2048,
        timeout_seconds: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> str:
        """Invoke the fast extraction LLM (Qwen3.5-Flash) for key-info extraction."""
        try:
            timeout = timeout_seconds if timeout_seconds is not None else 60.0
            client = self.extract_client
            option_kwargs = {}
            if timeout is not None:
                option_kwargs["timeout"] = timeout
            if max_retries is not None:
                option_kwargs["max_retries"] = max_retries
            if option_kwargs:
                client = client.with_options(**option_kwargs)
            response = client.chat.completions.create(
                model=self.extract_model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=0.1,
                stream=False,
                extra_body={"enable_thinking": False},
            )
            return response.choices[0].message.content or ""
        except Exception as exc:
            logger.error(f"Extract LLM API call failed: {exc}")
            raise

    def _extract_key_info_single(
        self,
        text_chunk: str,
        filename: str = "",
        timeout_seconds: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> List[Dict]:
        """Extract from a single (small) text chunk using the fast extraction model."""
        prompt = f"""从以下文档文本中提取所有结构化事实和统计数据。

文件名: {filename}
规则:
- 仅返回 JSON 数组。
- 每条记录必须包含: category, field_name, field_value, source_text。
- 只提取文本中明确存在的数据，不要推测或编造。
- 请尽可能多地提取所有数值型指标（如GDP、人口、面积、产量、增长率等）。
- 每个独立的"指标+数值"组合应作为一条单独的记录。

文本:
{text_chunk[:4000]}"""
        messages = [
            {"role": "system", "content": "你是一个精确的信息提取引擎。只返回JSON数组，不要返回其他内容。"},
            {"role": "user", "content": prompt},
        ]
        try:
            result = self._call_extract(messages, max_tokens=2048, timeout_seconds=timeout_seconds, max_retries=max_retries)
            parsed = self._parse_json_array(result)
            return [item for item in parsed if isinstance(item, dict)]
        except Exception as exc:
            logger.error(f"Key info extraction failed: {exc}")
            return []

    def extract_targeted_key_info(
        self,
        field_names: List[str],
        text: str,
        filename: str = "",
        timeout_seconds: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Extract template-related fields and convert them into extracted-data items."""
        cleaned_fields: List[str] = []
        seen_fields = set()
        for field_name in field_names or []:
            normalized = str(field_name or "").strip()
            if not normalized or normalized in seen_fields:
                continue
            seen_fields.add(normalized)
            cleaned_fields.append(normalized)

        if not cleaned_fields or not str(text or "").strip():
            return []

        # Paragraph-aware chunking: prefer splitting at paragraph
        # boundaries to avoid breaking sentences that contain both
        # field names and their values.
        max_text_len = 50000
        target_chunk_size = 5000
        usable_text = text[:min(len(text), max_text_len)]
        text_chunks = self._split_text_by_paragraphs(usable_text, target_chunk_size)
        if not text_chunks:
            return []

        records = self.extract_fields_batch(
            cleaned_fields,
            text_chunks,
            timeout_seconds=timeout_seconds,
            anchor_text=filename,
        )
        items: List[Dict[str, Any]] = []
        seen_items = set()

        for record in records:
            if not isinstance(record, dict):
                continue
            for field_name in cleaned_fields:
                field_value = str(record.get(field_name, "") or "").strip()
                if not field_value:
                    continue
                key = (field_name, field_value)
                if key in seen_items:
                    continue
                seen_items.add(key)
                items.append(
                    {
                        "category": "模板定向",
                        "field_name": field_name,
                        "field_value": field_value,
                        "source_text": f"{filename}: {field_name}",
                        "confidence": 0.96,
                    }
                )

        return items

    def match_and_fill_table(self, template_structure: Dict, all_extracted_data: List[Dict], doc_contents: str) -> Dict[str, Any]:
        """Use the LLM to map extracted facts to template rows."""
        data_summary = ""
        for item in all_extracted_data[:500]:
            data_summary += f"- [{item.get('category', '')}] {item.get('field_name', '')}: {item.get('field_value', '')}\n"

        sheets_info = []
        for sheet in template_structure.get("sheets", []):
            headers = [h["name"] for h in sheet.get("headers", [])]
            data_rows = sheet.get("data_rows_count", 0)
            sheets_info.append(
                f"Sheet: {sheet.get('name', 'Sheet1')}\nHeaders (in order): {headers}\nRows to fill: {data_rows}"
            )
        fields_desc = "\n".join(sheets_info)

        total_data_len = len(data_summary) + len(doc_contents)
        if total_data_len > 10000 or len(all_extracted_data) > 30:
            return self._batch_fill_table(fields_desc, data_summary, doc_contents, all_extracted_data)
        return self._single_fill_table(fields_desc, data_summary, doc_contents)

    def _single_fill_table(self, fields_desc: str, data_summary: str, doc_contents: str) -> Dict[str, Any]:
        prompt = self._build_fill_prompt(fields_desc, data_summary[:12000], doc_contents[:12000], None)
        messages = [
            {
                "role": "system",
                "content": "You fill spreadsheet rows from source data. Return JSON only. filled_rows must not be empty when the source supports filling.",
            },
            {"role": "user", "content": prompt},
        ]
        result = self._call_with_fallback(messages, max_tokens=8192)
        return self._parse_fill_result(result)

    def _batch_fill_table(self, fields_desc: str, data_summary: str, doc_contents: str, all_extracted_data: List[Dict]) -> Dict[str, Any]:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        batch_size = 200
        total = len(all_extracted_data)
        batches = []
        for i in range(0, total, batch_size):
            batch_items = all_extracted_data[i:i + batch_size]
            batch_summary = ""
            for item in batch_items:
                batch_summary += f"- [{item.get('category', '')}] {item.get('field_name', '')}: {item.get('field_value', '')}\n"
            batches.append((i // batch_size, batch_summary))

        logger.info(f"Table fill batching: total_items={total}, batches={len(batches)}")
        doc_slice = doc_contents[:20000]

        def process_batch(batch_idx, batch_data):
            prompt = self._build_fill_prompt(fields_desc, batch_data, doc_slice, 0)
            messages = [
                {
                    "role": "system",
                    "content": "You fill spreadsheet rows from source data. Return JSON only. filled_rows must not be empty when the source supports filling.",
                },
                {"role": "user", "content": prompt},
            ]
            try:
                result = self._call_with_fallback(messages, max_tokens=8192)
                return batch_idx, self._parse_fill_result(result)
            except Exception as exc:
                logger.error(f"Batch fill failed for batch {batch_idx}: {exc}")
                return batch_idx, {"sheets": []}

        all_filled_rows = []
        max_workers = min(5, len(batches)) if batches else 1
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(process_batch, idx, data): idx for idx, data in batches}
            for future in as_completed(futures):
                batch_idx, batch_result = future.result()
                for sheet in batch_result.get("sheets", []):
                    for row in sheet.get("filled_rows", []):
                        all_filled_rows.append((batch_idx, row))

        all_filled_rows.sort(key=lambda item: (item[0], item[1].get("row_index", 0)))
        final_rows = []
        for idx, (_, row) in enumerate(all_filled_rows):
            row["row_index"] = idx
            final_rows.append(row)

        if not final_rows:
            return {"sheets": []}

        sheet_name = "Sheet1"
        try:
            sheet_name = fields_desc.split("Sheet: ")[1].split("\n")[0]
        except Exception:
            pass

        return {"sheets": [{"sheet_name": sheet_name, "filled_rows": final_rows}]}

    def _build_fill_prompt(self, fields_desc: str, data_summary: str, doc_contents: str, row_offset: Optional[int]) -> str:
        offset_hint = ""
        if row_offset is not None:
            offset_hint = "\nNote: row_index for this batch should start from 0."

        return f"""Fill the spreadsheet using the source data below.

## Template structure
{fields_desc}

## Extracted facts
{data_summary}

## Source text
{doc_contents}

## Requirements
1. Map the source data to the correct columns.
2. Each filled row should represent one independent entity or record.
3. Merge attributes for the same entity into the same row whenever possible.
4. Fill every row that can be supported by the source data.{offset_hint}

## Return format (JSON only)
{{
  "sheets": [
    {{
      "sheet_name": "Sheet1",
      "filled_rows": [
        {{
          "row_index": 0,
          "cells": {{
            "0": "value in first column",
            "1": "value in second column"
          }}
        }}
      ]
    }}
  ]
}}"""

    def _parse_fill_result(self, text: str) -> Dict[str, Any]:
        parsed = self._parse_json_object(text)
        if isinstance(parsed, dict) and parsed:
            return parsed
        return {"sheets": []}

    def chat(self, user_message: str, history: list = None, doc_context: str = "") -> str:
        ctx_part = ""
        if doc_context:
            ctx_part = "\n\n## 文档数据\n" + doc_context[:30000]

        system_msg = (
            "你是 DocFusion 文档智能助手，专门帮助用户理解和查询已上传的文档内容。\n\n"
            "## 回答规则\n"
            "1. **严格基于文档**：只根据下方提供的文档数据回答问题，绝对不要编造、推测或补充任何文档中不存在的信息。\n"
            '2. **明确拒绝无据回答**：如果文档数据中没有相关信息，必须回复「根据已上传的文档，未找到相关信息」，不要尝试从常识推断。\n'
            '3. **标注数据来源**：回答时必须引用具体的文档名称（如「根据《XX文档》」），让用户能够追溯数据出处。\n'
            '4. **数值精确性**：给出精确数值并标注单位。如果文档中有年份、时间范围等限定，必须一并注明（如「2021年GDP为XX万亿元」）。\n'
            "5. **多源数据处理**：如果同一指标在不同文档中有不同数值，列出所有来源及对应数值，指出差异，让用户自行判断。\n"
            "6. **独立回答**：每个问题独立回答，不要重复前一个问题的回答内容，除非用户特别要求关联之前的对话。\n"
            "7. **不要混淆年份**：严格区分不同年份的数据，不要将2020年的数据当作2021年回答，反之亦然。\n"
            "8. **使用中文回答**。\n"
            "9. **回答前自检**：在输出答案前，确认引用的每个数值都能在提供的文档数据中找到原文依据。"
            + ctx_part
        )

        messages = [{"role": "system", "content": system_msg}]
        if history:
            # Keep recent context concise to avoid pollution from unrelated history
            for msg in history[-6:]:
                messages.append({"role": msg["role"], "content": msg["content"]})
        messages.append({"role": "user", "content": user_message})
        return self._call_with_fallback(messages, max_tokens=4096)


    def chat_messages(
        self,
        messages: List[Dict[str, str]],
        max_tokens: int = 4096,
        timeout_seconds: Optional[float] = None,
        model: str = None,
        max_retries: Optional[int] = None,
        prefer_fast: bool = False,
    ) -> str:
        """Run a caller-provided message list with the shared transport settings."""
        normalized_messages = []
        for msg in messages or []:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role", "") or "").strip()
            content = str(msg.get("content", "") or "")
            if not role:
                continue
            normalized_messages.append({"role": role, "content": content})
        if not normalized_messages:
            return ""
        if model:
            return self._call(
                normalized_messages,
                max_tokens=max_tokens,
                timeout_seconds=timeout_seconds,
                model=model,
                max_retries=max_retries,
            )
        if prefer_fast:
            return self._call_extract(
                normalized_messages,
                max_tokens=max_tokens,
                timeout_seconds=timeout_seconds if timeout_seconds is not None else DOC_OP_LLM_TIMEOUT_SECONDS,
                max_retries=max_retries,
            )
        return self._call_with_fallback(
            normalized_messages,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
        )

    def translate_items(
        self,
        items: List[Dict[str, str]],
        instruction: str = "",
        selection_text: str = "",
        target_language: str = "English",
        timeout_seconds: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> Dict[str, str]:
        normalized_items = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id", "") or "").strip()
            text = str(item.get("text", "") or "").strip()
            if item_id and text:
                normalized_items.append({"id": item_id, "text": text})
        if not normalized_items:
            return {}

        prompt = (
            f"Translate each item into natural {target_language}.\n\n"
            "Rules:\n"
            "- Return JSON only.\n"
            "- Keep every id exactly once.\n"
            "- Do not omit any item.\n"
            "- Translate only the text value, without explanations or markdown.\n"
            "- Preserve numbers, dates, names, and units accurately.\n"
            "- Keep a concise business-document tone.\n\n"
            f"Original instruction:\n{instruction.strip()}\n\n"
            f"Selected text reference:\n{selection_text[:400].strip()}\n\n"
            f"Items:\n{json.dumps(normalized_items, ensure_ascii=False)}\n\n"
            'Return JSON like: {"items":[{"id":"0-0","translation":"..."}, {"id":"0-1","translation":"..."}]}'
        )
        max_tokens = max(
            700,
            min(
                2600,
                int(sum(len(item["text"]) for item in normalized_items) * 0.8) + 200,
            ),
        )
        raw = self.chat_messages(
            messages=[
                {
                    "role": "system",
                    "content": "You are a professional Chinese-to-English translator. Return JSON only.",
                },
                {"role": "user", "content": prompt},
            ],
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds if timeout_seconds is not None else DOC_OP_LLM_TIMEOUT_SECONDS,
            max_retries=max_retries,
            prefer_fast=True,
        )
        parsed = self._parse_json_object(raw)
        payload = parsed.get("items", []) if isinstance(parsed, dict) else []
        result: Dict[str, str] = {}
        if isinstance(payload, list):
            for item in payload:
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("id", "") or "").strip()
                translation = str(item.get("translation", "") or "").strip()
                if item_id and translation:
                    result[item_id] = translation
        return result

    def classify_doc_operation_instruction(
        self,
        instruction: str,
        selection_text: str = "",
        html_token_estimate: int = 0,
        block_count: int = 0,
        timeout_seconds: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> Dict[str, Any]:
        prompt = f"""Classify the document editing instruction into a safe execution route.

Rules:
- Return JSON only.
- route must be one of: local_format, llm_patch, full_rewrite.
- scope should be one of: heading, first_paragraph, selected_text, numbers, images, tables, document_end, whole_document.
- semantic_action should be one of: summary, translate, rewrite, expand, shorten, extract, delete, or empty string.
- actions should only contain deterministic formatting actions from: bold, italic, underline, color, font_size, font_family, align, trim_whitespace.
- style should only contain explicit values mentioned in the instruction.
- requires_selection should be true only when the request is semantic and broad enough that selection would reduce risk.
- user_hint should be concise Chinese for the frontend.
- IMPORTANT: local_format is ONLY for pure deterministic formatting (no semantic understanding needed).
  If the instruction requires understanding content (e.g. identifying entities, translating, extracting info), use llm_patch.

Key examples:
1. "标题加粗居中" → route=local_format, actions=["bold","align"], scope=heading (pure formatting)
2. "全文标蓝" → route=local_format, actions=["color"], scope=whole_document (pure formatting)
3. "将地名标蓝" → route=llm_patch, semantic_action=extract, scope=whole_document (needs NER to identify place names)
4. "去掉所有图片" → route=llm_patch, semantic_action=delete, scope=images (content removal)
5. "翻译成英文" → route=llm_patch, semantic_action=translate, scope=whole_document (needs AI)
6. "提取文中所有金额" → route=llm_patch, semantic_action=extract, scope=whole_document (needs AI)

Instruction:
{instruction}

Selected text:
{selection_text[:300]}

Document stats:
- html_token_estimate: {html_token_estimate}
- block_count: {block_count}

Return JSON in this format:
{{
  "route": "local_format",
  "scope": "heading",
  "semantic_action": "",
  "actions": ["bold", "align"],
  "style": {{"text-align": "center", "font-weight": "700"}},
  "requires_selection": false,
  "user_hint": "本地格式化可直接执行。",
  "reason": "Instruction only changes formatting on headings."
}}"""
        messages = [
            {
                "role": "system",
                "content": "You classify HTML document editing instructions into safe execution routes. Return JSON only.",
            },
            {"role": "user", "content": prompt},
        ]
        result = self._call_extract(
            messages,
            max_tokens=512,
            timeout_seconds=timeout_seconds if timeout_seconds is not None else min(DOC_OP_LLM_TIMEOUT_SECONDS, 8),
            max_retries=DOC_OP_LLM_MAX_RETRIES if max_retries is None else max_retries,
        )
        return self._parse_json_object(result)

    def patch_doc_operation_blocks(
        self,
        instruction: str,
        blocks: List[Dict[str, Any]],
        selection_text: str = "",
        mode: str = "replace",
        semantic_action: str = "",
        timeout_seconds: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> Dict[str, Any]:
        if mode == "append_after":
            output_format = """{
  "mode": "append_after",
  "after_index": 3,
  "blocks": ["<p>...</p>", "<ul><li>...</li></ul>"]
}"""
            requirements = (
                "Generate 1-3 new HTML blocks to append after the target range. "
                "Do not rewrite untouched blocks."
            )
        else:
            output_format = """{
  "mode": "replace",
  "blocks": [
    {"index": 0, "html": "<p>...</p>"},
    {"index": 1, "html": "<p>...</p>"}
  ]
}"""
            requirements = (
                "Return one replacement block per provided block index. "
                "Keep the top-level structure stable and preserve placeholders such as __DOC_ASSET_N__."
            )

        prompt = f"""Edit the provided HTML blocks according to the instruction.

Rules:
- Return JSON only.
- Preserve placeholders such as __DOC_ASSET_N__ exactly.
- Preserve attachment metadata and data URLs unless the instruction explicitly removes them.
- {requirements}
- Keep tags semantically consistent with the input when possible.
- Do not invent extra commentary outside JSON.

Instruction:
{instruction}

Selection text:
{selection_text[:300]}

Semantic action:
{semantic_action or "generic_edit"}

Blocks:
{json.dumps(blocks, ensure_ascii=False)}

Return JSON like:
{output_format}"""
        messages = [
            {
                "role": "system",
                "content": "You apply targeted HTML block edits. Return JSON only.",
            },
            {"role": "user", "content": prompt},
        ]
        result = self._call_with_fallback(
            messages,
            max_tokens=1400,
            timeout_seconds=timeout_seconds if timeout_seconds is not None else DOC_OP_LLM_TIMEOUT_SECONDS,
        )
        return self._parse_json_object(result)

    def execute_doc_operation(self, instruction: str, doc_content: str) -> Dict[str, Any]:
        prompt = f"""Perform the requested document operation.

Instruction: {instruction}

Document content:
{doc_content[:10000]}

Return JSON only in the format:
{{
  "operation": "operation_type",
  "result": "summary of the operation",
  "changes": ["change 1", "change 2"]
}}"""

        messages = [
            {"role": "system", "content": "You execute document operations from natural-language instructions. Return JSON only."},
            {"role": "user", "content": prompt},
        ]

        result = self._call(messages, max_tokens=4096)
        parsed = self._parse_json_object(result)
        if parsed:
            return parsed
        return {"operation": "text_edit", "result": result, "changes": []}

    def extract_fields_from_text(
        self,
        field_names: List[str],
        text: str,
        multi_record: bool = True,
        timeout_seconds: Optional[float] = None,
        anchor_text: str = "",
    ) -> List[Dict[str, str]]:
        """Extract specific fields from text and return JSON-compatible records."""
        if not field_names or not text:
            return []

        fields_str = "、".join(field_names)
        text_truncated = text[:5000]
        anchor_hint = f"\n文档名称: {anchor_text[:400]}" if anchor_text else ""

        if multi_record:
            format_example = json.dumps([{field_names[0]: "示例值"}], ensure_ascii=False)
            instruction = "文本中可能包含多条记录，请返回 JSON 数组。"
        else:
            format_example = json.dumps({field_names[0]: "示例值"}, ensure_ascii=False)
            instruction = "请返回单个 JSON 对象。"

        prompt = f"""从以下文本中提取指定字段的值。

需要提取的字段: {fields_str}

提取规则:
1. 只提取文本中明确存在的值，找不到的字段返回空字符串，严禁编造或从其他字段凑值。
2. 提取值时必须保留原文中完整的数值表达式，包括前缀（如“增长”、“下降”、“约”）和单位（如“亿元”、“%”、“万人”、“微克/立方米”）。
   例如: 原文“增长16.2%”应返回“增长16.2%”而非“16.2”；原文“13507.69亿元”应返回“13507.69亿元”而非“13507.69”。
3. 区分绝对值和增长率：如“地区生产总值”应提取总量（如“13507.69亿元”），而非增速（如“增长5.8%”）。
4. 同一字段在文中出现多个数值时，优先选择全年/全市/合计值，而非分项、分季度或分行业的子值。
5. 优先提取与字段名距离最近且语义最匹配的数值。
6. {instruction}
7. 只返回 JSON，不要返回 markdown 或其他说明文字。
{anchor_hint}

返回格式示例:
{format_example}

待提取文本:
{text_truncated}"""

        messages = [
            {"role": "system", "content": "你是一个精确的信息提取引擎。只返回 JSON，严禁编造原文中不存在的值。提取值时必须忠实保留原文中的完整表述，包括数字、单位和修饰词。"},
            {"role": "user", "content": prompt},
        ]

        try:
            result = self._call_extract(messages, max_tokens=4096, timeout_seconds=timeout_seconds)
            parsed = self._parse_json_array(result)
            if isinstance(parsed, list):
                filtered = [r for r in parsed if isinstance(r, dict) and any(str(v).strip() for v in r.values() if isinstance(v, str))]
                if filtered:
                    return filtered
            parsed_obj = self._parse_json_object(result)
            if parsed_obj and any(str(v).strip() for v in parsed_obj.values() if isinstance(v, str)):
                return [parsed_obj]
            return []
        except Exception as exc:
            logger.error(f"LLM structured extraction failed: {exc}")
            return []

    def extract_field_candidates(
        self,
        field_name: str,
        text: str,
        anchor_text: str = "",
        max_candidates: int = 3,
        timeout_seconds: Optional[float] = None,
    ) -> List[str]:
        """Extract a small set of exact candidates for one field."""
        if not field_name or not text:
            return []

        prompt = f"""Find up to {max(1, int(max_candidates))} exact candidate values for the field \"{field_name}\" from the text below.

Rules:
- Only return values that appear explicitly in the source text.
- Use the anchor only to narrow context, not as an answer.
- If nothing is clearly supported, return an empty list.
- Return JSON only in the format {{"candidates": ["value1", "value2"]}}.

Known anchor:
{anchor_text[:400] if anchor_text else ""}

Text:
{text[:2400]}"""

        messages = [
            {"role": "system", "content": "You extract exact candidate values from text. Return JSON only."},
            {"role": "user", "content": prompt},
        ]

        try:
            result = self._call_extract(messages, max_tokens=512, timeout_seconds=timeout_seconds)
            parsed = self._parse_json_object(result)
            candidates = parsed.get("candidates", [])
            if not isinstance(candidates, list):
                return []
            cleaned: List[str] = []
            seen = set()
            for value in candidates:
                candidate = str(value or "").strip()
                if not candidate or candidate in seen:
                    continue
                seen.add(candidate)
                cleaned.append(candidate)
                if len(cleaned) >= max_candidates:
                    break
            return cleaned
        except Exception as exc:
            logger.error(f"LLM field candidate extraction failed: {exc}")
            return []

    def resolve_field_conflict(
        self,
        field_name: str,
        candidates: List[str],
        text: str,
        anchor_text: str = "",
        timeout_seconds: Optional[float] = None,
    ) -> str:
        """Choose the best value among conflicting candidates."""
        cleaned = [str(item or "").strip() for item in candidates if str(item or "").strip()]
        if not cleaned:
            return ""
        if len(cleaned) == 1:
            return cleaned[0]

        prompt = f"""Choose the best value for the field \"{field_name}\" from the candidate list below.

Rules:
- You must choose from the provided candidate list only.
- If the text does not support any choice clearly, return an empty string.
- Return JSON only in the format {{"value": "..."}}.

Candidates:
{json.dumps(cleaned, ensure_ascii=False)}

Known anchor:
{anchor_text[:400] if anchor_text else ""}

Text:
{text[:2400]}"""

        messages = [
            {"role": "system", "content": "You resolve conflicts between candidate values. Return JSON only and never invent new values."},
            {"role": "user", "content": prompt},
        ]
        try:
            result = self._call_extract(messages, max_tokens=256, timeout_seconds=timeout_seconds)
            parsed = self._parse_json_object(result)
            value = str(parsed.get("value", "") or "").strip()
            if value in cleaned:
                return value
            for candidate in cleaned:
                if value and value in candidate:
                    return candidate
            return ""
        except Exception as exc:
            logger.error(f"LLM field conflict resolution failed: {exc}")
            return ""

    def canonicalize_headers(
        self,
        source_headers: List[Dict[str, Any]],
        template_headers: List[str],
        timeout_seconds: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Map source headers to one of the allowed template headers."""
        if not source_headers or not template_headers:
            return []

        allowed_headers = [str(header or "").strip() for header in template_headers if str(header or "").strip()]
        if not allowed_headers:
            return []

        prompt = f"""Map each source column to at most one template header from the allowed list.

Rules:
- You must choose template_header from the allowed template header list only.
- If a source column does not clearly match any template header, return an empty string for template_header.
- Use both the source header text and the sample values to infer meaning.
- Do not invent new headers or rewrite the allowed headers.
- Return JSON only in the format {{"mappings": [{{"source_index": 0, "template_header": "Allowed Header", "confidence": 0.92}}]}}.

Allowed template headers:
{json.dumps(allowed_headers, ensure_ascii=False)}

Source columns:
{json.dumps(source_headers, ensure_ascii=False)}"""

        messages = [
            {
                "role": "system",
                "content": "You normalize spreadsheet headers. Return JSON only and only map to allowed template headers.",
            },
            {"role": "user", "content": prompt},
        ]

        try:
            result = self._call_with_fallback(messages, max_tokens=1024, timeout_seconds=timeout_seconds)
            parsed = self._parse_json_object(result)
            mappings = parsed.get("mappings", [])
            if not isinstance(mappings, list):
                return []

            allowed_by_normalized = {str(header).strip().lower(): header for header in allowed_headers}
            cleaned: List[Dict[str, Any]] = []
            for item in mappings:
                if not isinstance(item, dict):
                    continue
                try:
                    source_index = int(item.get("source_index"))
                except (TypeError, ValueError):
                    continue

                template_header = str(item.get("template_header", "") or "").strip()
                confidence_raw = item.get("confidence", 0.0)
                try:
                    confidence = float(confidence_raw)
                except (TypeError, ValueError):
                    confidence = 0.0

                resolved_header = ""
                if template_header:
                    resolved_header = allowed_by_normalized.get(template_header.lower(), "")
                    if not resolved_header:
                        for allowed_header in allowed_headers:
                            if template_header.lower() == allowed_header.strip().lower():
                                resolved_header = allowed_header
                                break

                cleaned.append(
                    {
                        "source_index": source_index,
                        "template_header": resolved_header,
                        "confidence": max(0.0, min(1.0, confidence)),
                    }
                )
            return cleaned
        except Exception as exc:
            logger.error(f"LLM header canonicalization failed: {exc}")
            return []

    def classify_document_type(
        self,
        title: str,
        summary: str,
        target_fields: Optional[List[str]] = None,
        hint_sentences: Optional[List[str]] = None,
        timeout_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Classify narrative text into a controlled document type."""
        allowed_types = [
            "statistical_bulletin",
            "industry_report",
            "city_ranking",
            "air_quality_or_epidemic",
            "unknown",
        ]
        prompt = f"""Classify the document into one allowed doc_type.

Rules:
- You must return JSON only.
- doc_type must be one of: {", ".join(allowed_types)}.
- confidence must be a number between 0 and 1.
- recommended_extract_mode must be one of:
  - template_guided
  - city_ranking_rows
  - region_metric_rows
  - generic_narrative
- reason must be short and based only on the provided evidence.

Return JSON only in this format:
{{
  "doc_type": "statistical_bulletin",
  "confidence": 0.87,
  "reason": "title and summary mention statistical bulletin indicators",
  "recommended_extract_mode": "template_guided"
}}

Title:
{title[:300]}

Summary:
{summary[:1800]}

Template fields:
{json.dumps(target_fields or [], ensure_ascii=False)}

Hint sentences:
{json.dumps(hint_sentences or [], ensure_ascii=False)}"""

        messages = [
            {
                "role": "system",
                "content": "You classify document types for extraction routing. Return JSON only and only use allowed values.",
            },
            {"role": "user", "content": prompt},
        ]

        try:
            result = self._call_extract(messages, max_tokens=512, timeout_seconds=timeout_seconds)
            parsed = self._parse_json_object(result)
            doc_type = str(parsed.get("doc_type", "") or "").strip()
            confidence_raw = parsed.get("confidence", 0.0)
            try:
                confidence = float(confidence_raw)
            except (TypeError, ValueError):
                confidence = 0.0
            if doc_type not in allowed_types:
                doc_type = "unknown"
            recommended_extract_mode = str(parsed.get("recommended_extract_mode", "") or "").strip()
            if recommended_extract_mode not in {
                "template_guided",
                "city_ranking_rows",
                "region_metric_rows",
                "generic_narrative",
            }:
                recommended_extract_mode = "template_guided"
            return {
                "doc_type": doc_type,
                "confidence": max(0.0, min(1.0, confidence)),
                "reason": str(parsed.get("reason", "") or "").strip(),
                "recommended_extract_mode": recommended_extract_mode,
            }
        except Exception as exc:
            logger.error(f"LLM document classification failed: {exc}")
            return {}

    def classify_template_section_role(
        self,
        sheet_name: str,
        orientation: str,
        core_fields: Optional[List[str]] = None,
        optional_fields: Optional[List[str]] = None,
        timeout_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        prompt = f"""Judge whether a template section is required for a useful filled result.

Rules:
- Return JSON only.
- required must be true or false.
- confidence must be between 0 and 1.
- reason must be short and based only on the provided section name and fields.
- Treat sections that look like remarks, notes, auxiliary explanations, or optional appendices as not required.

Return format:
{{
  "required": true,
  "confidence": 0.82,
  "reason": "section contains core business indicators"
}}

Section name:
{sheet_name[:200]}

Orientation:
{orientation[:50]}

Core fields:
{json.dumps(core_fields or [], ensure_ascii=False)}

Optional fields:
{json.dumps(optional_fields or [], ensure_ascii=False)}
"""
        messages = [
            {
                "role": "system",
                "content": "You judge whether a template section is required for a useful form-filling result. Return JSON only.",
            },
            {"role": "user", "content": prompt},
        ]
        try:
            result = self._call_extract(messages, max_tokens=256, timeout_seconds=timeout_seconds)
            parsed = self._parse_json_object(result)
            confidence_raw = parsed.get("confidence", 0.0)
            try:
                confidence = float(confidence_raw)
            except (TypeError, ValueError):
                confidence = 0.0
            return {
                "required": bool(parsed.get("required", False)),
                "confidence": max(0.0, min(1.0, confidence)),
                "reason": str(parsed.get("reason", "") or "").strip(),
            }
        except Exception as exc:
            logger.error(f"LLM section role classification failed: {exc}")
            return {}

    def rewrite_fill_strategy_copy(
        self,
        scene: str,
        template_headers: List[str],
        diagnostics: Dict[str, Any],
        preview: Dict[str, Any],
        timeout_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Rewrite strategy preview copy into concise user-facing Chinese."""
        options_payload = []
        for option in preview.get("options", []) or []:
            if not isinstance(option, dict):
                continue
            options_payload.append(
                {
                    "id": str(option.get("id", "") or "").strip(),
                    "current_label": str(option.get("label", "") or "").strip(),
                    "current_description": str(option.get("description", "") or "").strip(),
                }
            )
        if not options_payload:
            return {}

        prompt = f"""Rewrite the fill-strategy prompt for an end user in concise Simplified Chinese.

Rules:
- Return JSON only.
- Keep the same option ids.
- Do not mention internal terms like schema alignment, collapse, pipeline, heuristic, or LLM.
- Headline should be short.
- Reason should be 1-2 short sentences, easy to understand.
- Each option description should be one short sentence.
- Do not invent new options.

Return JSON only in this format:
{{
  "headline": "string",
  "reason": "string",
  "options": [
    {{"id": "auto", "label": "string", "description": "string"}}
  ]
}}

Scene:
{scene}

Template headers:
{json.dumps(template_headers, ensure_ascii=False)}

Diagnostics:
{json.dumps(diagnostics, ensure_ascii=False)}

Current preview:
{json.dumps({"headline": preview.get("headline", ""), "reason": preview.get("reason", ""), "options": options_payload}, ensure_ascii=False)}"""

        messages = [
            {
                "role": "system",
                "content": "You rewrite UI copy for table-fill strategy prompts. Return JSON only.",
            },
            {"role": "user", "content": prompt},
        ]

        try:
            result = self._call_extract(messages, max_tokens=768, timeout_seconds=timeout_seconds)
            parsed = self._parse_json_object(result)
            options = parsed.get("options", [])
            if not isinstance(options, list):
                options = []
            parsed["options"] = [item for item in options if isinstance(item, dict)]
            return parsed
        except Exception as exc:
            logger.error(f"LLM fill strategy copy rewrite failed: {exc}")
            return {}

    def normalize_fill_constraints(
        self,
        raw_text: str,
        existing_constraints: Dict[str, Any],
        template_summary: Dict[str, Any],
        source_summaries: List[Dict[str, Any]],
        timeout_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        prompt = f"""Normalize the user's fill constraints into strict JSON.

Rules:
- Return JSON only.
- Do not invent unsupported dates, entities, or policies.
- Keep values empty if uncertain.
- merge_policy must be one of: auto, latest_snapshot, detail_first, combine_all_matching.
- preserve_matches must be one of: all_matching, latest_snapshot, auto.
- preferred_granularity.entity must be one of: country, province, city, site, product, person, "".
- preferred_granularity.time must be one of: snapshot, daily, monthly, yearly, none, "".
- source_priority items must be chosen from: structured, narrative.

Return JSON only in this format:
{{
  "date_range": {{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}},
  "entity_scope": {{"level": "country", "include": [], "exclude": []}},
  "row_filter": {{
    "date_range": {{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}},
    "entity_scope": {{"level": "country", "include": [], "exclude": []}}
  }},
  "preferred_granularity": {{"entity": "country", "time": "daily"}},
  "preserve_matches": "all_matching",
  "required_dimensions": ["date", "entity"],
  "merge_policy": "combine_all_matching",
  "source_priority": ["structured", "narrative"],
  "source_preference": ["structured", "narrative"],
  "must_include_fields": [],
  "notes": "string",
  "confidence": 0.0
}}

User constraint text:
{raw_text}

Already extracted local hints:
{json.dumps(existing_constraints, ensure_ascii=False)}

Template summary:
{json.dumps(template_summary, ensure_ascii=False)}

Source summaries:
{json.dumps(source_summaries, ensure_ascii=False)}
"""
        messages = [
            {
                "role": "system",
                "content": "You normalize fill constraints for a table-filling system. Return JSON only.",
            },
            {"role": "user", "content": prompt},
        ]
        try:
            result = self._call_with_fallback(messages, max_tokens=1024, timeout_seconds=timeout_seconds)
            parsed = self._parse_json_object(result)
            if not isinstance(parsed.get("source_priority", []), list):
                parsed["source_priority"] = []
            return parsed
        except Exception as exc:
            logger.error(f"LLM fill constraint normalization failed: {exc}")
            return {}

    def rewrite_constraint_conflict_copy(
        self,
        conflict: Dict[str, Any],
        timeout_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        prompt = f"""Rewrite this conflict prompt for an end user in concise Simplified Chinese.

Rules:
- Return JSON only.
- Do not change option ids.
- Keep the meaning unchanged.
- Headline must be short.
- Reason must be 1-2 short sentences.
- Do not mention internal terms like schema, pipeline, heuristic, collapse, or merge policy.

Return JSON only in this format:
{{
  "headline": "string",
  "reason": "string",
  "options": [
    {{"id": "latest_snapshot", "label": "string", "description": "string"}}
  ]
}}

Conflict:
{json.dumps(conflict, ensure_ascii=False)}
"""
        messages = [
            {
                "role": "system",
                "content": "You rewrite constraint conflict UI copy. Return JSON only.",
            },
            {"role": "user", "content": prompt},
        ]
        try:
            result = self._call_extract(messages, max_tokens=768, timeout_seconds=timeout_seconds)
            parsed = self._parse_json_object(result)
            options = parsed.get("options", [])
            if not isinstance(options, list):
                options = []
            parsed["options"] = [item for item in options if isinstance(item, dict)]
            return parsed
        except Exception as exc:
            logger.error(f"LLM constraint conflict rewrite failed: {exc}")
            return {}

    def regroup_grouped_city_lines(
        self,
        line_texts: List[str],
        template_headers: List[str],
        candidate_cities: List[str],
        structural_hint: Optional[Dict[str, List[str]]] = None,
        timeout_seconds: Optional[float] = None,
    ) -> Dict[str, List[str]]:
        """Regroup OCR city lines into allowed grouped headers using only known cities."""
        if not line_texts or not template_headers or not candidate_cities:
            return {}

        allowed_headers = [str(header or "").strip() for header in template_headers if str(header or "").strip()]
        allowed_cities = [str(city or "").strip() for city in candidate_cities if str(city or "").strip()]
        if not allowed_headers or not allowed_cities:
            return {}

        prompt = f"""Re-group the OCR city ranking lines into the allowed header groups.

Rules:
- You must use header names from the allowed header list only.
- You may use city names from the allowed city pool only.
- Do not invent new city names, new headers, or explanatory text.
- If a city does not clearly belong to any allowed group, omit it.
- Return JSON only in the format {{"groups": {{"一线城市": ["上海", "北京"]}}}}.

Allowed headers:
{json.dumps(allowed_headers, ensure_ascii=False)}

Allowed cities:
{json.dumps(allowed_cities, ensure_ascii=False)}

Current structural hint:
{json.dumps(structural_hint or {}, ensure_ascii=False)}

OCR lines:
{json.dumps(line_texts[:40], ensure_ascii=False)}"""

        messages = [
            {
                "role": "system",
                "content": "You regroup OCR city ranking lines. Return JSON only and only use the allowed headers and allowed cities.",
            },
            {"role": "user", "content": prompt},
        ]

        try:
            result = self._call_with_fallback(messages, max_tokens=1536, timeout_seconds=timeout_seconds)
            parsed = self._parse_json_object(result)
            groups = parsed.get("groups", {})
            if not isinstance(groups, dict):
                return {}

            allowed_header_lookup = {header.lower(): header for header in allowed_headers}
            allowed_city_lookup = {city: city for city in allowed_cities}
            cleaned: Dict[str, List[str]] = {}
            for raw_header, raw_values in groups.items():
                header = allowed_header_lookup.get(str(raw_header or "").strip().lower(), "")
                if not header or not isinstance(raw_values, list):
                    continue

                picked: List[str] = []
                seen = set()
                for raw_value in raw_values:
                    city = str(raw_value or "").strip()
                    if not city or city in seen or city not in allowed_city_lookup:
                        continue
                    seen.add(city)
                    picked.append(city)
                if picked:
                    cleaned[header] = picked
            return cleaned
        except Exception as exc:
            logger.error(f"LLM grouped city regroup failed: {exc}")
            return {}

    def extract_fields_batch(
        self,
        field_names: List[str],
        text_chunks: List[str],
        timeout_seconds: Optional[float] = None,
        anchor_text: str = "",
    ) -> List[Dict[str, str]]:
        """Extract structured fields from multiple text chunks concurrently."""
        from concurrent.futures import ThreadPoolExecutor, as_completed

        all_records = []

        def _extract_chunk(chunk: str) -> List[Dict[str, str]]:
            return self.extract_fields_from_text(
                field_names,
                chunk,
                multi_record=True,
                timeout_seconds=timeout_seconds,
                anchor_text=anchor_text,
            )

        with ThreadPoolExecutor(max_workers=min(len(text_chunks), 5)) as executor:
            futures = {executor.submit(_extract_chunk, chunk): i for i, chunk in enumerate(text_chunks)}
            for future in as_completed(futures):
                try:
                    records = future.result()
                    all_records.extend(records)
                except Exception as exc:
                    logger.error(f"LLM batch extraction failed: {exc}")

        return all_records


llm_service = LLMService()
