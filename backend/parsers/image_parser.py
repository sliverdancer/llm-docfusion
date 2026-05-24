"""
图片文档解析器 — 使用 RapidOCR（纯 Python，无需 Tesseract）
支持格式: .png, .jpg, .jpeg, .bmp, .tiff, .webp
"""
import logging
import re
from threading import Lock
from typing import Dict, Any, List, Tuple

logger = logging.getLogger(__name__)

# 复用 RapidOCR 全局实例（线程安全）
_ocr_engine = None
_ocr_lock = Lock()

# 复用 PaddleOCR 全局实例（线程安全）
_paddle_ocr = None
_paddle_ocr_lock = Lock()


def _get_rapidocr():
    global _ocr_engine
    if _ocr_engine is None:
        with _ocr_lock:
            if _ocr_engine is None:
                from rapidocr_onnxruntime import RapidOCR
                import onnxruntime as ort

                available = ort.get_available_providers()
                gpu_providers = None
                if "DmlExecutionProvider" in available:
                    gpu_providers = ["DmlExecutionProvider", "CPUExecutionProvider"]
                    logger.info("RapidOCR: using DirectML GPU acceleration")
                elif "CUDAExecutionProvider" in available:
                    gpu_providers = ["CUDAExecutionProvider", "CPUExecutionProvider"]
                    logger.info("RapidOCR: using CUDA GPU acceleration")
                else:
                    logger.info("RapidOCR: using CPU (no GPU provider available)")

                if gpu_providers:
                    try:
                        _ocr_engine = RapidOCR(
                            det_onnx_providers=gpu_providers,
                            rec_onnx_providers=gpu_providers,
                            cls_onnx_providers=gpu_providers,
                        )
                    except (TypeError, Exception) as gpu_exc:
                        logger.warning("RapidOCR GPU init failed (%s), falling back to CPU", gpu_exc)
                        _ocr_engine = RapidOCR()
                else:
                    _ocr_engine = RapidOCR()
    return _ocr_engine


def _get_paddleocr():
    global _paddle_ocr
    if _paddle_ocr is None:
        with _paddle_ocr_lock:
            if _paddle_ocr is None:
                from paddleocr import PaddleOCR

                _paddle_ocr = PaddleOCR(use_angle_cls=True, lang="ch")
    return _paddle_ocr


def _normalize_bbox(bbox):
    """归一化 bbox 为 (x1, y1, x2, y2)。"""
    if not bbox:
        return 0.0, 0.0, 0.0, 0.0

    try:
        if len(bbox) == 4 and hasattr(bbox[0], "__iter__") and not isinstance(bbox[0], (str, bytes)):
            xs = [float(pt[0]) for pt in bbox]
            ys = [float(pt[1]) for pt in bbox]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
        elif len(bbox) == 4:
            x1, y1, x2, y2 = [float(c) for c in bbox]
        elif len(bbox) == 8:
            xs = bbox[0::2]
            ys = bbox[1::2]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
        else:
            coords = [float(c) for c in bbox]
            x1, y1 = min(coords[0::2]), min(coords[1::2])
            x2, y2 = max(coords[0::2]), max(coords[1::2])
        return float(x1), float(y1), float(x2), float(y2)
    except Exception:
        return 0.0, 0.0, 0.0, 0.0


def _deskew_image(img):
    """尝试矫正图片倾斜（deskew）。"""
    try:
        import cv2
        import numpy as np
        from PIL import Image

        arr = np.array(img)
        if len(arr.shape) == 3:
            arr = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)

        _, bw = cv2.threshold(arr, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        coords = np.column_stack(np.where(bw < 255))
        if coords.size == 0:
            return img

        rect = cv2.minAreaRect(coords)
        angle = rect[-1]
        if angle < -45:
            angle += 90

        if abs(angle) < 0.1:
            return img

        (h, w) = arr.shape
        center = (w // 2, h // 2)
        M = cv2.getRotationMatrix2D(center, angle, 1.0)
        rotated = cv2.warpAffine(arr, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        return Image.fromarray(rotated)
    except Exception:
        return img


def _perspective_correct(img):
    """尝试透视矫正（如果能识别到文档四角）。"""
    try:
        import cv2
        import numpy as np
        from PIL import Image

        arr = np.array(img)
        if len(arr.shape) == 3:
            gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        else:
            gray = arr

        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        edged = cv2.Canny(blur, 50, 150)

        contours, _ = cv2.findContours(edged, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return img

        best = None
        best_area = 0
        for c in contours:
            peri = cv2.arcLength(c, True)
            approx = cv2.approxPolyDP(c, 0.02 * peri, True)
            if len(approx) != 4:
                continue

            pts = approx.reshape(4, 2)
            rect = cv2.boundingRect(pts)
            (x, y, w, h) = rect
            if w < 100 or h < 100:
                continue

            area = w * h
            ratio = w / (h + 1e-6)
            if area < 10000 or ratio < 0.4 or ratio > 3:
                continue

            if area > best_area:
                best_area = area
                best = pts

        if best is None:
            return img

        def order_pts(pts_arr):
            s = pts_arr.sum(axis=1)
            diff = np.diff(pts_arr, axis=1)
            tl = pts_arr[np.argmin(s)]
            br = pts_arr[np.argmax(s)]
            tr = pts_arr[np.argmin(diff)]
            bl = pts_arr[np.argmax(diff)]
            return np.array([tl, tr, br, bl], dtype="float32")

        rect_pts = order_pts(best)
        (tl, tr, br, bl) = rect_pts

        widthA = np.linalg.norm(br - bl)
        widthB = np.linalg.norm(tr - tl)
        maxWidth = int(max(widthA, widthB))

        heightA = np.linalg.norm(tr - br)
        heightB = np.linalg.norm(tl - bl)
        maxHeight = int(max(heightA, heightB))

        if maxWidth < 50 or maxHeight < 50:
            return img

        dst = np.array([
            [0, 0],
            [maxWidth - 1, 0],
            [maxWidth - 1, maxHeight - 1],
            [0, maxHeight - 1]
        ], dtype="float32")

        M = cv2.getPerspectiveTransform(rect_pts, dst)
        warped = cv2.warpPerspective(arr, M, (maxWidth, maxHeight))
        return Image.fromarray(warped)
    except Exception:
        return img


def _preprocess_image(img):
    """对图片做简单的预处理以提高 OCR 识别率"""
    from PIL import Image, ImageEnhance
    import numpy as np

    if img.mode not in ("L", "RGB"):
        img = img.convert("RGB")
    if img.mode == "RGB":
        img = img.convert("L")

    try:
        enhancer = ImageEnhance.Contrast(img)
        img = enhancer.enhance(1.3)
    except Exception:
        pass

    try:
        import cv2
        arr = np.array(img)
        if len(arr.shape) == 3:
            arr = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        arr = cv2.GaussianBlur(arr, (3, 3), 0)
        arr = cv2.adaptiveThreshold(arr, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                    cv2.THRESH_BINARY, 15, 8)
        img = Image.fromarray(arr)
    except Exception:
        try:
            arr = np.array(img)
            thresh = arr.mean()
            arr = (arr > thresh).astype("uint8") * 255
            img = Image.fromarray(arr)
        except Exception:
            pass

    img = _perspective_correct(img)
    img = _deskew_image(img)

    return img


def _parse_rapidocr_result(result) -> List[Dict[str, Any]]:
    """把 RapidOCR 返回结果解析为标准结构。"""
    items: List[Dict[str, Any]] = []

    for r in result:
        if not isinstance(r, (list, tuple)) or len(r) < 2:
            continue
        bbox = r[0]
        text = str(r[1])
        score = float(r[2]) if len(r) > 2 and isinstance(r[2], (int, float)) else 0.0
        x1, y1, x2, y2 = _normalize_bbox(bbox)
        items.append({
            "x1": x1,
            "y1": y1,
            "x2": x2,
            "y2": y2,
            "x_center": (x1 + x2) / 2,
            "y_center": (y1 + y2) / 2,
            "height": max(y2 - y1, 1),
            "text": text,
            "score": score,
        })
    return items


def _parse_paddleocr_result(result) -> List[Dict[str, Any]]:
    """把 PaddleOCR 返回结果解析为标准结构。"""
    items: List[Dict[str, Any]] = []
    for line in result:
        for word in line:
            if not isinstance(word, (list, tuple)) or len(word) < 2:
                continue
            bbox = word[0]
            if isinstance(word[1], dict):
                text = word[1].get("text", "")
                score = float(word[1].get("confidence", 0.0))
            else:
                text = str(word[1])
                score = float(word[2]) if len(word) >= 3 and isinstance(word[2], (int, float)) else 0.0
            x1, y1, x2, y2 = _normalize_bbox(bbox)
            items.append({
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "x_center": (x1 + x2) / 2,
                "y_center": (y1 + y2) / 2,
                "height": max(y2 - y1, 1),
                "text": text,
                "score": score,
            })
    return items


def _cluster_columns(ocr_items: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """按 x 轴聚类列，支持多列布局。"""
    if not ocr_items:
        return []

    items = sorted(ocr_items, key=lambda i: (i["x_center"], i["y_center"]))
    x_centers = [i["x_center"] for i in items]
    gaps = [x_centers[i + 1] - x_centers[i] for i in range(len(x_centers) - 1)]
    if not gaps:
        return [items]

    median_gap = sorted(gaps)[len(gaps) // 2]
    threshold = max(median_gap * 1.8, 80)

    columns: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = [items[0]]
    for i in range(1, len(items)):
        if x_centers[i] - x_centers[i - 1] > threshold:
            columns.append(current)
            current = [items[i]]
        else:
            current.append(items[i])
    if current:
        columns.append(current)

    if len(columns) > 4:
        return [items]

    return columns


def _sort_items_along_line(line_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按行方向对 OCR 项排序（支持斜行）。"""
    if not line_items:
        return []

    # 使用线性回归拟合行趋势：y = a*x + b
    try:
        import numpy as np
        from sklearn.linear_model import LinearRegression

        xs = np.array([item["x_center"] for item in line_items]).reshape(-1, 1)
        ys = np.array([item["y_center"] for item in line_items])
        if len(xs) > 1:
            reg = LinearRegression().fit(xs, ys)
            a = reg.coef_[0]
            # 方向向量 (dx, dy)
            dx, dy = 1.0, float(a)
        else:
            dx, dy = 1.0, 0.0

        norm = (dx * dx + dy * dy) ** 0.5
        if norm > 0:
            dx /= norm
            dy /= norm

        def proj(item: Dict[str, Any]) -> float:
            return item["x_center"] * dx + item["y_center"] * dy

        return sorted(line_items, key=proj)
    except Exception:
        # 回退到按 x 排序
        return sorted(line_items, key=lambda i: i["x1"])


def _group_lines_in_column(column_items: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """在单列内按 y 聚类成行，并按 x 方向排序（支持斜行）。"""
    if not column_items:
        return []

    # 尝试使用 DBSCAN 自动聚类行（无需手动阈值）
    try:
        import numpy as np
        from sklearn.cluster import DBSCAN

        pts = np.array([[item["y_center"], item["x_center"]] for item in column_items])
        heights = np.array([item["height"] for item in column_items])
        median_height = float(np.median(heights)) if len(heights) > 0 else 20.0
        eps = max(median_height * 1.2, 10.0)

        # 缩放 x 方向，使得倾斜行也能被聚为同一类
        X = np.vstack([pts[:, 0], pts[:, 1] * 0.5]).T
        db = DBSCAN(eps=eps, min_samples=1).fit(X)
        labels = db.labels_

        clusters: Dict[int, List[Dict[str, Any]]] = {}
        for idx, label in enumerate(labels):
            clusters.setdefault(int(label), []).append(column_items[idx])

        lines = []
        for label in sorted(clusters.keys()):
            line = clusters[label]
            line_sorted = _sort_items_along_line(line)
            lines.append(line_sorted)

        # 按行的垂直位置排序（取中值 y_center）
        lines.sort(key=lambda line: float(np.median([it["y_center"] for it in line]) if line else 0))
        return lines
    except Exception:
        # 无法使用 sklearn 时，退回到基于阈值的聚类
        items = sorted(column_items, key=lambda i: (i["y_center"], i["x1"]))
        heights = [i["height"] for i in items if i["height"] > 0]
        median_height = sorted(heights)[len(heights) // 2] if heights else 20
        y_thresh = max(10, min(40, median_height * 0.6))

        lines: List[List[Dict[str, Any]]] = []
        current: List[Dict[str, Any]] = [items[0]]
        current_y = items[0]["y_center"]

        for it in items[1:]:
            if abs(it["y_center"] - current_y) <= y_thresh:
                current.append(it)
                current_y = (current_y * (len(current) - 1) + it["y_center"]) / len(current)
            else:
                lines.append(_sort_items_along_line(current))
                current = [it]
                current_y = it["y_center"]

        if current:
            lines.append(_sort_items_along_line(current))

        return lines


def _build_text_from_columns(columns: List[List[Dict[str, Any]]]) -> str:
    """按多列排版构造文本输出，每列之间使用空行隔开。"""
    blocks: List[str] = []
    for col in columns:
        lines = _group_lines_in_column(col)
        col_lines: List[str] = []
        last_y = None
        for line in lines:
            row = ""
            last_x = None
            for item in line:
                if last_x is not None:
                    gap = item["x1"] - last_x
                    if gap > item["height"] * 1.5:
                        row += "\t"
                    elif gap > item["height"] * 0.3:
                        row += " "
                row += item["text"].strip()
                last_x = item["x2"]

            if last_y is not None and line:
                if (line[0]["y_center"] - last_y) > (line[0]["height"] * 2.5):
                    col_lines.append("")
            col_lines.append(row)
            last_y = line[0]["y_center"]

        blocks.append("\n".join(col_lines))

    return "\n\n".join([b for b in blocks if b.strip()]).strip()


def _extract_table_from_column(column_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """从单列内尝试恢复表格（基于 x 位置划分列）。"""
    lines = _group_lines_in_column(column_items)
    if len(lines) < 2:
        return []

    x_pos = []
    for line in lines[:4]:
        for item in line:
            x_pos.append(item["x1"])
    x_pos = sorted(set(x_pos))
    if len(x_pos) < 2:
        return []

    gaps = [x_pos[i + 1] - x_pos[i] for i in range(len(x_pos) - 1)]
    gap_thresh = max(30, (sum(gaps) / len(gaps)) * 0.8)

    boundaries = [x_pos[0]]
    for i, g in enumerate(gaps):
        if g > gap_thresh:
            boundaries.append(x_pos[i + 1])
    boundaries.append(x_pos[-1] + 1)

    def col_index(x: float) -> int:
        for idx in range(len(boundaries) - 1):
            if boundaries[idx] <= x < boundaries[idx + 1]:
                return idx
        return len(boundaries) - 2

    rows: List[List[str]] = []
    for line in lines:
        cols = ["" for _ in range(len(boundaries) - 1)]
        for item in line:
            idx = col_index(item["x1"])
            cols[idx] = (cols[idx] + " " + item["text"]).strip()
        if any(c.strip() for c in cols):
            rows.append(cols)

    if len(rows) < 2:
        return []

    max_cols = max(len(r) for r in rows)
    for r in rows:
        while len(r) < max_cols:
            r.append("")

    return [{"headers": rows[0], "rows": rows[1:]}]


def _cluster_boundaries(coords: List[float], min_gap: float = 10.0, merge_factor: float = 0.7) -> List[float]:
    """根据间距聚类边界点，减少噪声并生成稳定的网格边界。"""
    if not coords:
        return []
    coords = sorted(set(coords))
    if len(coords) < 2:
        return coords

    gaps = [coords[i + 1] - coords[i] for i in range(len(coords) - 1)]
    if not gaps:
        return coords

    avg_gap = sum(gaps) / len(gaps)
    thresh = max(min_gap, avg_gap * merge_factor)

    boundaries = [coords[0]]
    for i, g in enumerate(gaps):
        if g > thresh:
            boundaries.append(coords[i + 1])
    boundaries.append(coords[-1] + 1)
    return boundaries


def _extract_grid_table_from_items(ocr_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """从 OCR 结构化项尝试构建行列交叉的网格表格（支持跨行/跨列合并）。"""
    if not ocr_items:
        return []

    xs = [item["x1"] for item in ocr_items] + [item["x2"] for item in ocr_items]
    ys = [item["y1"] for item in ocr_items] + [item["y2"] for item in ocr_items]
    if len(xs) < 2 or len(ys) < 2:
        return []

    x_bounds = _cluster_boundaries(xs)
    y_bounds = _cluster_boundaries(ys)

    def find_index(val: float, bounds: List[float]) -> int:
        for i in range(len(bounds) - 1):
            if bounds[i] <= val < bounds[i + 1]:
                return i
        return len(bounds) - 2

    # 建立空的网格结构
    nrows = len(y_bounds) - 1
    ncols = len(x_bounds) - 1
    if nrows <= 0 or ncols <= 0:
        return []

    cells: List[List[Dict[str, Any]]] = [
        [{"text": "", "row": r, "col": c, "rowspan": 1, "colspan": 1} for c in range(ncols)]
        for r in range(nrows)
    ]

    # 将文本分配到对应网格单元格，若跨行/跨列则合并
    for item in ocr_items:
        c0 = find_index(item["x1"], x_bounds)
        c1 = find_index(item["x2"], x_bounds)
        r0 = find_index(item["y1"], y_bounds)
        r1 = find_index(item["y2"], y_bounds)
        c0 = max(0, min(c0, ncols - 1))
        c1 = min(c1, ncols - 1)
        r0 = max(0, min(r0, nrows - 1))
        r1 = min(r1, nrows - 1)

        rowspan = max(1, r1 - r0 + 1)
        colspan = max(1, c1 - c0 + 1)

        main_cell = cells[r0][c0]
        if main_cell["text"]:
            main_cell["text"] += " "
        main_cell["text"] += item["text"].strip()
        main_cell["rowspan"] = max(main_cell["rowspan"], rowspan)
        main_cell["colspan"] = max(main_cell["colspan"], colspan)

    # 输出结构：包含网格尺寸 + 单元格列表
    grid_cells = []
    for r in range(nrows):
        for c in range(ncols):
            cell = cells[r][c]
            # 仅输出主单元（避免重复输出跨行/跨列的复用单元）
            if cell["text"] or cell["rowspan"] > 1 or cell["colspan"] > 1:
                grid_cells.append(cell)

    if not grid_cells:
        return []

    return [{
        "grid": {
            "nrows": nrows,
            "ncols": ncols,
            "cells": grid_cells,
        }
    }]


def _detect_layout_blocks(text: str, ocr_items: List[Dict[str, Any]], tables: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """基于文本和 OCR 结构信息进行简单的版面类型识别。"""
    blocks: List[Dict[str, Any]] = []

    # 表格块
    if tables:
        for t in tables:
            blocks.append({"type": "table", "table": t})

    # 基于 OCR bbox 大小 / 位置判断标题/章节/脚注
    heights = [item["height"] for item in ocr_items if item.get("height")]
    median_height = float(sorted(heights)[len(heights) // 2]) if heights else 0.0
    img_bottom = max((item["y2"] for item in ocr_items), default=0)

    # 标题：高度明显大于中位数，且位置靠上
    title_candidates = [
        item for item in ocr_items
        if item.get("height", 0) > max(median_height * 1.6, 18)
        and item.get("y_center", 0) < img_bottom * 0.3
    ]
    title_candidates = sorted(title_candidates, key=lambda it: it["y_center"])[:3]
    for t in title_candidates:
        blocks.append({
            "type": "title",
            "text": t.get("text", ""),
            "bbox": [t.get("x1"), t.get("y1"), t.get("x2"), t.get("y2")],
        })

    # 脚注：文本位于底部区域且高度较小
    footnote_candidates = [
        item for item in ocr_items
        if item.get("y_center", 0) > img_bottom * 0.75
        and item.get("height", 0) < median_height * 0.8
    ]
    if footnote_candidates:
        footnote_text = " ".join([it.get("text", "") for it in sorted(footnote_candidates, key=lambda it: it.get("x_center", 0))])
        blocks.append({"type": "footnote", "text": footnote_text})

    # 简单分段：按双换行拆分其余内容
    for part in [p.strip() for p in text.split("\n\n") if p.strip()]:
        if len(part) < 80 and ("图" in part or "表" in part):
            blocks.append({"type": "caption", "text": part})
            continue
        if len(part) < 80 and len(part.split()) < 10:
            blocks.append({"type": "subtitle", "text": part})
            continue
        blocks.append({"type": "paragraph", "text": part})

    return blocks


def _extract_tables_from_text(text: str) -> List[Dict[str, Any]]:
    """从纯文本提取表格（基于 |、\t 或空格对齐）。"""
    lines = [l.rstrip() for l in text.splitlines() if l.strip()]
    tables: List[Dict[str, Any]] = []

    md_rows: List[List[str]] = []
    for line in lines:
        if "|" in line:
            cols = [c.strip() for c in line.split("|") if c.strip() != ""]
            if len(cols) >= 2:
                md_rows.append(cols)
    if len(md_rows) >= 2:
        tables.append({"headers": md_rows[0], "rows": md_rows[1:]})
        return tables

    tab_rows: List[List[str]] = []
    for line in lines:
        if "\t" in line:
            cols = [c.strip() for c in line.split("\t") if c.strip() != ""]
            if len(cols) >= 2:
                tab_rows.append(cols)
    if len(tab_rows) >= 2:
        tables.append({"headers": tab_rows[0], "rows": tab_rows[1:]})
        return tables

    spaced: List[List[str]] = []
    for line in lines:
        parts = [p for p in line.split("  ") if p.strip()]
        if len(parts) >= 2:
            spaced.append([p.strip() for p in parts])
    if len(spaced) >= 2 and len({len(r) for r in spaced}) == 1:
        tables.append({"headers": spaced[0], "rows": spaced[1:]})

    return tables


def _ocr_with_rapidocr(img) -> Tuple[str, float, float, List[Dict[str, Any]]]:
    """使用 RapidOCR 进行 OCR，返回文本、平均置信度、低置信比例，以及结构化 OCR 项。"""
    try:
        ocr = _get_rapidocr()
        import numpy as np

        arr = np.array(img)
        result, _ = ocr(arr)
        if not result:
            return "", 0.0, 1.0, []

        ocr_items = _parse_rapidocr_result(result)
        confidences = [i.get("score", 0.0) for i in ocr_items]
        avg_conf = float(sum(confidences) / len(confidences)) if confidences else 0.0
        low_conf_ratio = float(sum(1 for c in confidences if c < 0.55) / len(confidences)) if confidences else 1.0
        text_content = _build_text_from_columns(_cluster_columns(ocr_items))
        return text_content, avg_conf, low_conf_ratio, ocr_items
    except Exception as e:
        logger.warning(f"RapidOCR 识别失败: {e}")
        return "", 0.0, 1.0, []


def _ocr_with_paddleocr(img) -> Tuple[str, float, float, List[Dict[str, Any]]]:
    """使用 PaddleOCR 作为备选 OCR 引擎（可选），返回文本、平均置信度、低置信比例，以及结构化 OCR 项。"""
    try:
        ocr = _get_paddleocr()
        import numpy as np

        arr = np.array(img)
        result = ocr.ocr(arr, det=True, rec=True)
        ocr_items = _parse_paddleocr_result(result)
        confidences = [i.get("score", 0.0) for i in ocr_items]
        avg_conf = float(sum(confidences) / len(confidences)) if confidences else 0.0
        low_conf_ratio = float(sum(1 for c in confidences if c < 0.55) / len(confidences)) if confidences else 1.0
        text_content = _build_text_from_columns(_cluster_columns(ocr_items))
        return text_content, avg_conf, low_conf_ratio, ocr_items
    except Exception as e:
        logger.debug(f"PaddleOCR 不可用或识别失败: {e}")
        return "", 0.0, 1.0, []


def _ocr_quality_score(text: str, confidence: float, low_conf_ratio: float, ocr_items: List[Dict[str, Any]]) -> float:
    """综合文本质量、置信度和识别覆盖率，给 OCR 结果打分。"""
    text = (text or "").strip()
    if not text:
        return -1.0

    total_len = len(text)
    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    digit_count = sum(1 for ch in text if ch.isdigit())
    useful_ratio = (cjk_count + digit_count) / max(total_len, 1)

    score = 0.0
    score += confidence * 2.0
    score += (1.0 - low_conf_ratio) * 1.2
    score += min(len(ocr_items), 220) / 150.0
    score += useful_ratio
    return score


def _build_ocr_variants(img, profile: str, stage: str = "light"):
    """按 OCR 阶段构建图像变体。"""
    from PIL import Image

    variants: List[Tuple[str, Any]] = [("raw", img)]
    if profile in ("balanced", "accurate") or stage == "heavy":
        variants.append(("preprocessed", _preprocess_image(img.copy())))

    upscaled_raw = None
    should_upscale = stage == "heavy" and (img.width < 1600 or img.height < 1200)
    if should_upscale:
        min_w = 1400 if profile == "balanced" else 1600
        min_h = 1000 if profile == "balanced" else 1200
        scale = max(min_w / max(img.width, 1), min_h / max(img.height, 1), 1.35 if profile == "balanced" else 1.5)
        upscaled_raw = img.resize((int(img.width * scale), int(img.height * scale)), Image.Resampling.LANCZOS)
        variants.append(("upscaled_raw", upscaled_raw))

    if stage == "heavy":
        base = upscaled_raw if upscaled_raw is not None else img
        variants.append(("upscaled_preprocessed", _preprocess_image(base.copy())))

    # 去重，避免重复计算
    seen = set()
    unique_variants = []
    for name, im in variants:
        key = (name, im.width, im.height, im.mode)
        if key in seen:
            continue
        seen.add(key)
        unique_variants.append((name, im))
    return unique_variants


def _run_ocr_with_profile(img, profile: str, stage: str = "light"):
    """执行 OCR，并在需要时进入重型引擎/更强预处理。"""
    def _pack_result(text, conf, low, items, engine, variant_name, score):
        return {
            "text_content": text,
            "confidence": conf,
            "low_conf_ratio": low,
            "ocr_items": items,
            "engine": engine,
            "variant": variant_name,
            "stage": stage,
            "quality_score": score,
        }

    def _needs_paddle_review(text, conf, low, items, score):
        if stage == "heavy":
            if profile == "accurate":
                return (
                    not text.strip()
                    or conf < 0.82
                    or low > 0.22
                    or len(items) < 12
                    or score < 3.7
                )
            return (
                not text.strip()
                or conf < 0.76
                or low > 0.28
                or len(items) < 10
                or score < 3.2
            )

        return (
            profile == "accurate"
            and (
                not text.strip()
                or conf < 0.58
                or low > 0.45
                or len(items) < 8
            )
        )

    variants = _build_ocr_variants(img, profile, stage=stage)
    best = _pack_result("", 0.0, 1.0, [], "rapidocr", "raw", -1.0)

    # Light stage keeps the existing lightweight behavior: only accurate mode
    # may ask PaddleOCR to rescue obviously weak RapidOCR output.
    if stage != "heavy":
        for variant_name, variant_img in variants:
            rapid_text, rapid_conf, rapid_low, rapid_items = _ocr_with_rapidocr(variant_img)
            rapid_score = _ocr_quality_score(rapid_text, rapid_conf, rapid_low, rapid_items)
            chosen = _pack_result(rapid_text, rapid_conf, rapid_low, rapid_items, "rapidocr", variant_name, rapid_score)

            if _needs_paddle_review(rapid_text, rapid_conf, rapid_low, rapid_items, rapid_score):
                paddle_text, paddle_conf, paddle_low, paddle_items = _ocr_with_paddleocr(variant_img)
                paddle_score = _ocr_quality_score(paddle_text, paddle_conf, paddle_low, paddle_items)
                if paddle_score > rapid_score:
                    chosen = _pack_result(
                        paddle_text, paddle_conf, paddle_low, paddle_items, "paddleocr", variant_name, paddle_score
                    )

            if chosen["quality_score"] > best["quality_score"]:
                best = chosen
        return best

    # Heavy stage is optimized for image-dense documents: run all stronger RapidOCR
    # variants first, then only compare PaddleOCR on the weakest/most valuable
    # candidate variants instead of every heavy variant.
    rapid_candidates = []
    variant_map = {}
    for variant_name, variant_img in variants:
        variant_map[variant_name] = variant_img
        rapid_text, rapid_conf, rapid_low, rapid_items = _ocr_with_rapidocr(variant_img)
        rapid_score = _ocr_quality_score(rapid_text, rapid_conf, rapid_low, rapid_items)
        rapid_candidates.append(
            _pack_result(rapid_text, rapid_conf, rapid_low, rapid_items, "rapidocr", variant_name, rapid_score)
        )

    if not rapid_candidates:
        return best

    rapid_candidates.sort(key=lambda item: item["quality_score"], reverse=True)
    best = rapid_candidates[0]

    paddle_variants = []
    if _needs_paddle_review(
        best["text_content"], best["confidence"], best["low_conf_ratio"], best["ocr_items"], best["quality_score"]
    ):
        paddle_variants.append(best["variant"])

        if profile == "accurate":
            for candidate in rapid_candidates[1:]:
                close_in_score = candidate["quality_score"] >= best["quality_score"] - 0.45
                if close_in_score and _needs_paddle_review(
                    candidate["text_content"],
                    candidate["confidence"],
                    candidate["low_conf_ratio"],
                    candidate["ocr_items"],
                    candidate["quality_score"],
                ):
                    paddle_variants.append(candidate["variant"])
                    break

    seen_variants = set()
    for variant_name in paddle_variants:
        if variant_name in seen_variants:
            continue
        seen_variants.add(variant_name)
        variant_img = variant_map.get(variant_name)
        if variant_img is None:
            continue

        paddle_text, paddle_conf, paddle_low, paddle_items = _ocr_with_paddleocr(variant_img)
        paddle_score = _ocr_quality_score(paddle_text, paddle_conf, paddle_low, paddle_items)
        paddle_result = _pack_result(
            paddle_text, paddle_conf, paddle_low, paddle_items, "paddleocr", variant_name, paddle_score
        )
        if paddle_result["quality_score"] > best["quality_score"]:
            best = paddle_result

    return best


def _normalize_grid_table(table: Dict[str, Any]) -> Dict[str, Any]:
    """把 grid 表格结构尽量转为 headers/rows 结构，便于后续统一处理。"""
    grid = table.get("grid")
    if not isinstance(grid, dict):
        return table

    nrows = int(grid.get("nrows", 0) or 0)
    ncols = int(grid.get("ncols", 0) or 0)
    cells = grid.get("cells", []) or []
    if nrows < 2 or ncols < 1:
        return table

    matrix = [["" for _ in range(ncols)] for _ in range(nrows)]
    for cell in cells:
        r = int(cell.get("row", 0) or 0)
        c = int(cell.get("col", 0) or 0)
        txt = str(cell.get("text", "") or "").strip()
        if 0 <= r < nrows and 0 <= c < ncols and txt:
            matrix[r][c] = (matrix[r][c] + " " + txt).strip() if matrix[r][c] else txt

    headers = matrix[0]
    rows = [row for row in matrix[1:] if any(str(x).strip() for x in row)]
    return {
        "headers": headers,
        "rows": rows,
        "source": "grid_ocr",
    }


def _parse_metric_token(token: str) -> str:
    clean = str(token or "").strip().replace(",", "").replace("，", "")
    match = re.search(r"(\d+(?:\.\d+)?)(亿元|万元|万|元|万人|人|户|家|次|吨|公斤|千克)", clean)
    if not match:
        return ""
    return f"{match.group(1)}{match.group(2)}"


def _parse_pct_token(token: str) -> str:
    clean = str(token or "").strip().replace("％", "%")
    m = re.search(r"(?<!\d)(\d{1,3}(?:\.\d+)?)\s*(%|[gGqQ])", clean)
    if not m:
        return ""
    try:
        v = float(m.group(1))
    except Exception:
        return ""
    if m.group(2) in {"g", "G", "q", "Q"} and "占" not in clean:
        return ""
    if 0 <= v <= 100:
        return f"{v:.1f}%"
    return ""


def _is_metric_label_token(token: str) -> bool:
    text = str(token or "").strip()
    if len(text) < 2 or len(text) > 20:
        return False
    if re.search(r"\d", text):
        return False
    if re.search(r"[元%％]", text):
        return False
    return bool(re.fullmatch(r"[\u4e00-\u9fffA-Za-z（）()、·]{2,20}", text))


def _cluster_ocr_items_into_lines(ocr_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 y 轴把 OCR 结果聚成文本行，便于从信息图中恢复行式结构。"""
    normalized_items: List[Dict[str, Any]] = []
    for item in ocr_items or []:
        text = str(item.get("text", "") or "").strip()
        if not text:
            continue

        try:
            x1 = float(item.get("x1", item.get("x_center", 0.0)) or 0.0)
            y_center = float(item.get("y_center", 0.0) or 0.0)
            height = max(float(item.get("height", 0.0) or 0.0), 1.0)
        except Exception:
            continue

        normalized_items.append({
            "text": text,
            "x1": x1,
            "y_center": y_center,
            "height": height,
        })

    if len(normalized_items) < 4:
        return []

    normalized_items.sort(key=lambda item: (item["y_center"], item["x1"]))
    lines: List[Dict[str, Any]] = []
    for item in normalized_items:
        if not lines:
            lines.append({"y_center": item["y_center"], "items": [item]})
            continue

        current = lines[-1]
        current_items = current.get("items", []) or []
        avg_height = sum(cell["height"] for cell in current_items) / max(len(current_items), 1)
        tolerance = max(10.0, avg_height * 0.72)
        if abs(item["y_center"] - float(current.get("y_center", 0.0))) <= tolerance:
            current_items.append(item)
            current["items"] = current_items
            current["y_center"] = sum(cell["y_center"] for cell in current_items) / len(current_items)
        else:
            lines.append({"y_center": item["y_center"], "items": [item]})

    grouped_lines: List[Dict[str, Any]] = []
    for line in lines:
        line_items = sorted(line.get("items", []) or [], key=lambda item: item["x1"])
        if not line_items:
            continue
        grouped_lines.append({
            "y_center": float(line.get("y_center", 0.0)),
            "items": line_items,
            "text": " ".join(item["text"] for item in line_items if item["text"]),
        })
    return grouped_lines


def _build_metric_table_rows(rows: List[List[str]], source: str) -> List[Dict[str, Any]]:
    rows = [row for row in rows if row and row[0] and (row[1] or row[2])]
    if len(rows) < 3:
        return []

    value_hits = sum(1 for _, metric, _ in rows if metric)
    pct_hits = sum(1 for _, _, pct in rows if pct)
    if value_hits < 2 and pct_hits < 2:
        return []

    headers = ["项目"]
    include_metric = value_hits >= max(2, len(rows) // 3)
    include_pct = pct_hits >= max(2, len(rows) // 3)
    if include_metric:
        headers.append("数值")
    if include_pct:
        headers.append("占比")

    table_rows = []
    for label, metric, pct in rows:
        row = [label]
        if include_metric:
            row.append(metric)
        if include_pct:
            row.append(pct)
        if any(str(cell).strip() for cell in row[1:]):
            table_rows.append(row)

    if len(table_rows) < 3:
        return []

    return [{
        "headers": headers,
        "rows": table_rows,
        "source": source,
    }]


def _extract_metric_sequence_tables_from_ocr_items(ocr_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """从“项目 + 数值 + 占比”类信息图中恢复结构表。"""
    lines = _cluster_ocr_items_into_lines(ocr_items)
    if len(lines) < 3:
        return []

    extracted_rows: List[List[str]] = []
    for line in lines:
        line_items = line.get("items", []) or []
        label_parts: List[str] = []
        metric = ""
        pct = ""

        for item in line_items:
            token = str(item.get("text", "") or "").strip()
            if not token:
                continue

            metric_token = _parse_metric_token(token)
            pct_token = _parse_pct_token(token)
            if metric_token and not metric:
                metric = metric_token
            if pct_token and not pct:
                pct = pct_token

            if not metric_token and not pct_token and _is_metric_label_token(token):
                label_parts.append(token)

        if not label_parts:
            leading_parts: List[str] = []
            for item in line_items:
                token = str(item.get("text", "") or "").strip()
                if not token:
                    continue
                if _parse_metric_token(token) or _parse_pct_token(token):
                    break
                if _is_metric_label_token(token):
                    leading_parts.append(token)
            label_parts = leading_parts

        label = "".join(label_parts).strip()
        if not label or not (metric or pct):
            continue

        if extracted_rows and extracted_rows[-1][0] == label:
            if metric and not extracted_rows[-1][1]:
                extracted_rows[-1][1] = metric
            if pct and not extracted_rows[-1][2]:
                extracted_rows[-1][2] = pct
        else:
            extracted_rows.append([label, metric, pct])

    return _build_metric_table_rows(extracted_rows, source="metric_ocr_spatial")


def _extract_metric_sequence_tables_from_text(text: str) -> List[Dict[str, Any]]:
    """Recover infographic-style label/value(/percent) tables from OCR text."""
    compact = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(compact) < 20:
        return []

    raw_tokens = [tok.strip(" |/") for tok in re.split(r"[\s|]+", compact) if tok.strip(" |/")]
    if len(raw_tokens) < 6:
        return []

    rows: List[List[str]] = []
    pending_labels: List[str] = []
    for token in raw_tokens:
        label_like = _is_metric_label_token(token)
        metric = _parse_metric_token(token)
        pct = _parse_pct_token(token)

        if label_like and not metric and not pct:
            pending_labels.append(token)
            if len(pending_labels) > 4:
                pending_labels = pending_labels[-4:]
            continue

        if (metric or pct) and pending_labels:
            label = pending_labels.pop()
            if rows and rows[-1][0] == label:
                if metric and not rows[-1][1]:
                    rows[-1][1] = metric
                if pct and not rows[-1][2]:
                    rows[-1][2] = pct
            else:
                rows.append([label, metric, pct])

    rows = [row for row in rows if row[0] and (row[1] or row[2])]
    if len(rows) < 3:
        return []

    return _build_metric_table_rows(rows, source="metric_ocr_text")


def _parse_value_token(token: str) -> str:
    clean = str(token or "").strip().replace(",", "").replace("，", "")
    if not re.fullmatch(r"\d{2,4}", clean):
        return ""
    try:
        v = int(clean)
    except Exception:
        return ""
    # 过滤年份和明显轴刻度之外的异常值
    if 80 <= v <= 1200 and not (1900 <= v <= 2100):
        return str(v)
    return ""


def _extract_chart_tables_from_text(text: str, ocr_items: List[Dict[str, Any]] = None, profile: str = "balanced") -> List[Dict[str, Any]]:
    """从图表 OCR 结果中恢复数据表（优先空间对齐，失败后文本规则兜底）。"""
    if profile == "fast":
        return []
    if not text or len(text.strip()) < 20:
        return []

    compact = re.sub(r"\s+", " ", text)

    # 方案A：利用 OCR 坐标，把“城市标签”与同列数值/百分比对齐。
    if ocr_items:
        city_re = re.compile(r"^[\u4e00-\u9fff]{2,12}(?:市区|自治州|地区|盟|市|区|县)$")
        img_h = max((float(i.get("y2", 0.0)) for i in ocr_items), default=0.0)
        if img_h > 0:
            city_candidates = []
            for item in ocr_items:
                txt = str(item.get("text", "") or "").strip()
                if not city_re.match(txt):
                    continue
                y = float(item.get("y_center", 0.0))
                if y < img_h * 0.45:
                    continue
                city_candidates.append({
                    "city": txt,
                    "x": float(item.get("x_center", 0.0)),
                    "y": y,
                    "h": float(item.get("height", 0.0) or 0.0),
                })

            city_candidates.sort(key=lambda x: x["x"])
            cities = []
            for c in city_candidates:
                if not cities:
                    cities.append(c)
                    continue
                if abs(c["x"] - cities[-1]["x"]) <= max(8.0, min(c["h"], cities[-1]["h"]) * 0.6):
                    # 同一列重复识别，保留更长文本
                    if len(c["city"]) > len(cities[-1]["city"]):
                        cities[-1] = c
                else:
                    cities.append(c)

            if len(cities) >= 2:
                gaps = [cities[i + 1]["x"] - cities[i]["x"] for i in range(len(cities) - 1)]
                avg_gap = (sum(gaps) / len(gaps)) if gaps else 60.0
                x_tol = max(18.0, avg_gap * 0.38)
                min_city_x = min(c["x"] for c in cities)
                max_city_x = max(c["x"] for c in cities)

                pct_candidates = []
                value_candidates = []
                for idx, item in enumerate(ocr_items):
                    txt = str(item.get("text", "") or "").strip()
                    x = float(item.get("x_center", 0.0))
                    y = float(item.get("y_center", 0.0))
                    if x < min_city_x - x_tol * 1.8 or x > max_city_x + x_tol * 1.8:
                        continue

                    p = _parse_pct_token(txt)
                    if p:
                        pct_candidates.append({"idx": idx, "x": x, "y": y, "val": p})

                    v = _parse_value_token(txt)
                    if v:
                        value_candidates.append({"idx": idx, "x": x, "y": y, "val": v})

                used_pct = set()
                used_val = set()
                aligned_rows = []
                for c in cities:
                    cx, cy = c["x"], c["y"]

                    best_val = None
                    best_val_score = None
                    for cand in value_candidates:
                        if cand["idx"] in used_val:
                            continue
                        dx = abs(cand["x"] - cx)
                        if dx > x_tol:
                            continue
                        dy = cy - cand["y"]
                        if dy < 8 or dy > img_h * 0.7:
                            continue
                        score = dx * 1000 + dy
                        if best_val_score is None or score < best_val_score:
                            best_val_score = score
                            best_val = cand

                    best_pct = None
                    best_pct_score = None
                    for cand in pct_candidates:
                        if cand["idx"] in used_pct:
                            continue
                        dx = abs(cand["x"] - cx)
                        if dx > x_tol:
                            continue
                        dy = cy - cand["y"]
                        if dy < 20 or dy > img_h * 0.9:
                            continue
                        score = dx * 1000 + dy
                        if best_pct_score is None or score < best_pct_score:
                            best_pct_score = score
                            best_pct = cand

                    if best_val:
                        used_val.add(best_val["idx"])
                    if best_pct:
                        used_pct.add(best_pct["idx"])

                    aligned_rows.append({
                        "city": c["city"],
                        "value": best_val["val"] if best_val else "",
                        "pct": best_pct["val"] if best_pct else "",
                    })

                value_hits = sum(1 for r in aligned_rows if r["value"])
                pct_hits = sum(1 for r in aligned_rows if r["pct"])
                include_value = value_hits >= max(2, len(cities) // 2)
                include_pct = pct_hits >= max(2, len(cities) // 2)

                if include_value or include_pct:
                    headers = ["类别"]
                    if include_value:
                        headers.append("优良天数" if "优良天数" in compact else "数值")
                    if include_pct:
                        headers.append("优良率" if "优良率" in compact else "百分比")

                    rows = []
                    for r in aligned_rows:
                        row = [r["city"]]
                        if include_value:
                            row.append(r["value"])
                        if include_pct:
                            row.append(r["pct"])
                        metric_cells = row[1:]
                        if any(str(x).strip() for x in metric_cells):
                            rows.append(row)

                    if len(rows) >= 2:
                        return [{
                            "headers": headers,
                            "rows": rows,
                            "source": "chart_ocr_spatial",
                        }]

    # 方案B：文本规则兜底（保留原逻辑）
    city_tokens = re.findall(r"[\u4e00-\u9fff]{2,10}(?:市区|自治州|地区|盟|市|区|县)", compact)
    if not city_tokens:
        return []

    seen = set()
    cities = []
    for c in city_tokens:
        if c in seen:
            continue
        seen.add(c)
        cities.append(c)
    if len(cities) < 2:
        return []

    pct_matches = re.findall(r"(?<!\d)(\d{1,3}(?:\.\d+)?)\s*%", compact)
    pct_values = []
    for p in pct_matches:
        try:
            v = float(p)
        except Exception:
            continue
        if 0 <= v <= 100:
            pct_values.append(f"{v:.1f}%")

    pct_non_axis = [p for p in pct_values if not p.endswith(".0%") or p in ("100.0%",)]
    if len(pct_non_axis) >= len(cities):
        pct_values = pct_non_axis

    int_matches = re.findall(r"(?<![\d.])(\d{2,4})(?![\d.])", compact)
    value_numbers = []
    for x in int_matches:
        v = int(x)
        if 80 <= v <= 1200 and not (1900 <= v <= 2100):
            value_numbers.append(str(v))

    if len(value_numbers) >= len(cities):
        value_numbers = value_numbers[-len(cities):]
    if len(pct_values) >= len(cities):
        pct_values = pct_values[-len(cities):]

    if len(value_numbers) < len(cities) and len(pct_values) < len(cities):
        return []

    headers = ["类别"]
    include_value = len(value_numbers) >= len(cities)
    include_pct = len(pct_values) >= len(cities)
    if include_value:
        headers.append("数值")
    if include_pct:
        headers.append("百分比")

    rows = []
    for idx, city in enumerate(cities):
        row = [city]
        if include_value:
            row.append(value_numbers[idx])
        if include_pct:
            row.append(pct_values[idx])
        rows.append(row)

    return [{
        "headers": headers,
        "rows": rows,
        "source": "chart_ocr_text",
    }]


_GROUPED_CITY_HEADERS = [
    "一线城市",
    "准一线城市",
    "二线城市",
    "三线城市",
    "四线城市",
    "五线城市",
]


def _looks_like_grouped_city_ocr(ocr_items: List[Dict[str, Any]], text_content: str) -> bool:
    """Return True only when OCR strongly resembles a grouped city ranking image."""
    if not ocr_items:
        return False

    try:
        from services.table_fill_service import (
            _anchor_residue_from_line,
            _build_grouped_ocr_lines,
            _detect_group_family_hint,
            _split_city_names_from_text,
        )
    except Exception:
        return False

    grouped_lines = _build_grouped_ocr_lines(ocr_items)
    if len(grouped_lines) < 2:
        return False

    family_hits = 0
    quasi_hits = 0
    count_seed_hits = 0
    city_name_count = 0
    city_dense_lines = 0
    for line in grouped_lines:
        line_text = str(line.get("text", "") or "")
        residue = _anchor_residue_from_line(line_text)
        family = _detect_group_family_hint(residue, line_text)
        if family:
            family_hits += 1
            if family == "quasi_tier1":
                quasi_hits += 1
        if re.search(r"(\d{1,3})\s*个", residue):
            count_seed_hits += 1
        line_names = _split_city_names_from_text(line_text)
        city_name_count += len(line_names)
        if len(line_names) >= 2:
            city_dense_lines += 1

    compact = re.sub(r"\s+", "", str(text_content or ""))
    metric_like_hits = len(re.findall(r"(GDP|人口|收入|支出|预算|财政|PM10|PM2\.?5|AQI|优良|占比|同比|增长|天数|监测|病例|死亡|浓度|亿元|万人|元)", compact, flags=re.IGNORECASE))
    structured_hint = family_hits + count_seed_hits + city_dense_lines

    if quasi_hits > 0 and city_name_count >= 6:
        return True
    if family_hits >= 3 and city_name_count >= 8 and metric_like_hits <= 2:
        return True
    if family_hits >= 2 and count_seed_hits >= 1 and city_name_count >= 8 and metric_like_hits <= 2:
        return True
    if count_seed_hits >= 3 and city_name_count >= 12 and city_dense_lines >= 3 and metric_like_hits == 0:
        return True
    return structured_hint >= 6 and family_hits >= 2 and city_name_count >= 10 and metric_like_hits <= 1


def _extract_grouped_city_tables_from_ocr_items(ocr_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Recover grouped ranking tables such as tiered city lists."""
    if not ocr_items:
        return []

    try:
        from services.table_fill_service import (
            _anchor_residue_from_line,
            _build_grouped_ocr_lines,
            _extract_grouped_city_rows_from_ocr_items,
            _grouped_candidate_is_confident,
            _grouped_header_family,
            _score_grouped_candidate_rows,
        )
    except Exception:
        return []

    grouped_lines = _build_grouped_ocr_lines(ocr_items)
    ocr_quasi_hint = any("准一线" in _anchor_residue_from_line(line.get("text", "")) for line in grouped_lines)
    best_candidate = None

    for size in range(len(_GROUPED_CITY_HEADERS), 1, -1):
        headers = _GROUPED_CITY_HEADERS[:size]
        rows = _extract_grouped_city_rows_from_ocr_items(ocr_items, headers, allow_llm_fallback=False)
        if not rows:
            continue

        matrix_rows: List[List[str]] = []
        non_empty_cells = 0
        for row in rows:
            cells = row.get("cells", {}) or {}
            values = []
            for idx in range(size):
                value = str(cells.get(str(idx), "") or "").strip()
                if value:
                    non_empty_cells += 1
                values.append(value)
            if any(values):
                matrix_rows.append(values)

        if len(matrix_rows) < 2 or non_empty_cells < max(size * 2, 4):
            continue

        families = [_grouped_header_family(header) for header in headers]
        semantic_score = _score_grouped_candidate_rows(rows, headers)
        if ocr_quasi_hint and "quasi_tier1" not in families and any(
            family in {"tier4", "tier5", "tier6"} for family in families
        ):
            semantic_score -= 80.0

        candidate = {
            "headers": headers,
            "rows": matrix_rows,
            "source": "grouped_ocr_spatial",
        }
        if best_candidate is None or semantic_score > best_candidate[0]:
            best_candidate = (semantic_score, candidate)

    if best_candidate is None:
        return []

    best_score, best_table = best_candidate
    best_headers = best_table.get("headers", []) or []
    best_rows = [
        {
            "row_index": row_index,
            "cells": {str(col_idx): value for col_idx, value in enumerate(row) if str(value or "").strip()},
        }
        for row_index, row in enumerate(best_table.get("rows", []) or [])
        if any(str(cell or "").strip() for cell in row)
    ]

    if best_headers and best_rows and not _grouped_candidate_is_confident(best_rows, best_headers):
        regroup_rows = _extract_grouped_city_rows_from_ocr_items(
            ocr_items,
            best_headers,
            allow_llm_fallback=True,
        )
        regroup_score = _score_grouped_candidate_rows(regroup_rows, best_headers)
        if regroup_rows and regroup_score > best_score:
            regroup_matrix_rows: List[List[str]] = []
            for row in regroup_rows:
                cells = row.get("cells", {}) or {}
                regroup_matrix_rows.append([
                    str(cells.get(str(idx), "") or "").strip()
                    for idx in range(len(best_headers))
                ])
            best_table = {
                "headers": best_headers,
                "rows": regroup_matrix_rows,
                "source": "grouped_ocr_llm_regroup",
            }

    return [best_table]


def _table_signature(table: Dict[str, Any]) -> Tuple[Tuple[str, ...], Tuple[Tuple[str, ...], ...], str]:
    headers = tuple(str(h or "") for h in (table.get("headers", []) or [])[:12])
    rows = tuple(
        tuple(str(cell or "") for cell in row[:12])
        for row in (table.get("rows", []) or [])[:16]
    )
    return headers, rows, str(table.get("source", "") or "")


def _append_unique_tables(target: List[Dict[str, Any]], incoming: List[Dict[str, Any]]) -> None:
    if not incoming:
        return
    seen = {_table_signature(table) for table in target}
    for table in incoming:
        signature = _table_signature(table)
        if signature in seen:
            continue
        target.append(table)
        seen.add(signature)


def _table_structure_score(table: Dict[str, Any]) -> float:
    headers = [str(h or "").strip() for h in table.get("headers", []) or []]
    rows = table.get("rows", []) or []
    if not headers and not rows:
        return 0.0

    source = str(table.get("source", "") or "")
    score = 0.0
    if source.startswith("chart_ocr"):
        score += 6.0
    elif source.startswith("grouped_ocr"):
        score += 5.8
    elif source == "metric_ocr_spatial":
        score += 5.4
    elif source == "metric_ocr_text":
        score += 4.6
    elif source == "grid_ocr":
        score += 0.8
    else:
        score += 1.4

    score += min(sum(1 for h in headers if h), 8) * 0.28
    score += min(len(rows), 20) * 0.14

    flat_cells = [str(cell or "").strip() for row in rows[:8] for cell in row if str(cell or "").strip()]
    non_empty_headers = sum(1 for header in headers if header)
    expected_cells = max(min(len(rows), 8) * max(len(headers), 1), 1)
    fill_ratio = len(flat_cells) / expected_cells
    score += min(fill_ratio, 1.0) * 0.55
    if source == "grid_ocr" and non_empty_headers >= 2 and len(rows) >= 3 and fill_ratio >= 0.6:
        score += 0.8

    if any("GYBRAND" in cell.upper() for cell in flat_cells):
        score -= 3.5
    if any("GYBRAND" in header.upper() for header in headers):
        score -= 2.5
    return score


def _has_preferred_structured_table(tables: List[Dict[str, Any]]) -> bool:
    return any(
        str(table.get("source", "") or "").startswith(("chart_ocr", "grouped_ocr", "metric_ocr"))
        for table in tables or []
    )


def _build_parse_candidate_from_ocr(
    metadata_base: Dict[str, Any],
    ocr_result: Dict[str, Any],
    profile: str,
) -> Dict[str, Any]:
    text_content = ocr_result["text_content"]
    confidence = float(ocr_result["confidence"])
    low_conf_ratio = float(ocr_result["low_conf_ratio"])
    ocr_items = ocr_result["ocr_items"]

    if not text_content.strip():
        text_content = (
            f"[图片文件: {metadata_base['width']}x{metadata_base['height']}, "
            f"格式: {metadata_base['format'] or '未知'}, 未识别到文字]"
        )

    columns = _cluster_columns(ocr_items)
    text_content = _build_text_from_columns(columns) if columns else text_content

    tables: List[Dict[str, Any]] = []
    grid_tables = [_normalize_grid_table(t) for t in _extract_grid_table_from_items(ocr_items)]
    if grid_tables:
        tables.extend(grid_tables)

    if not tables:
        for col in columns:
            tables.extend(_extract_table_from_column(col))

    if not tables:
        tables = _extract_tables_from_text(text_content)

    chart_tables = _extract_chart_tables_from_text(text_content, ocr_items=ocr_items, profile=profile)
    if chart_tables:
        tables.extend(chart_tables)

    if _looks_like_grouped_city_ocr(ocr_items, text_content):
        grouped_tables = _extract_grouped_city_tables_from_ocr_items(ocr_items)
        _append_unique_tables(tables, grouped_tables)

    metric_tables = _extract_metric_sequence_tables_from_ocr_items(ocr_items)
    if not metric_tables:
        metric_tables = _extract_metric_sequence_tables_from_text(text_content)
    _append_unique_tables(tables, metric_tables)

    image_type = _classify_image_type(text_content, tables)
    structured_table_score = sum(_table_structure_score(table) for table in tables)
    structured_table_count = sum(
        1 for table in tables if str(table.get("source", "") or "").startswith(("chart_ocr", "grouped_ocr", "metric_ocr"))
    )

    metadata = dict(metadata_base)
    metadata.update({
        "image_type": image_type,
        "extract_profile": profile,
        "ocr_engine": ocr_result["engine"],
        "ocr_variant": ocr_result["variant"],
        "ocr_stage": ocr_result.get("stage", "light"),
        "ocr_confidence": round(confidence, 4),
        "ocr_low_conf_ratio": round(low_conf_ratio, 4),
        "ocr_quality_score": round(float(ocr_result.get("quality_score", -1.0)), 4),
        "structured_table_score": round(structured_table_score, 4),
        "structured_table_count": structured_table_count,
        "has_preferred_structure": _has_preferred_structured_table(tables),
    })

    layout = _detect_layout_blocks(text_content, ocr_items, tables)
    return {
        "text_content": text_content,
        "tables": tables,
        "layout": layout,
        "ocr_items": ocr_items,
        "metadata": metadata,
    }


def _parse_candidate_score(candidate: Dict[str, Any]) -> float:
    metadata = candidate.get("metadata", {}) or {}
    text_content = str(candidate.get("text_content", "") or "")

    score = 0.0
    score += float(metadata.get("ocr_quality_score", 0.0)) * 1.6
    score += float(metadata.get("structured_table_score", 0.0)) * 1.1
    score += min(len(text_content), 1600) / 480.0
    if metadata.get("image_type") in {"chart", "table"}:
        score += 0.8
    return score


def _heavy_ocr_trigger_reasons(candidate: Dict[str, Any], profile: str) -> List[str]:
    if profile == "fast":
        return []

    metadata = candidate.get("metadata", {}) or {}
    tables = candidate.get("tables", []) or []
    ocr_items = candidate.get("ocr_items", []) or []

    reasons: List[str] = []
    if float(metadata.get("ocr_confidence", 0.0)) < 0.72:
        reasons.append("low_confidence")
    if float(metadata.get("ocr_low_conf_ratio", 1.0)) > 0.25:
        reasons.append("many_low_conf_boxes")
    if len(ocr_items) < 8 and str(candidate.get("text_content", "") or "").strip():
        reasons.append("too_few_boxes")
    if metadata.get("image_type") in {"chart", "table"} and not _has_preferred_structured_table(tables):
        reasons.append("missing_structured_table")
    if tables and all(str(table.get("source", "") or "") == "grid_ocr" for table in tables):
        reasons.append("grid_only_layout")
    if float(metadata.get("structured_table_score", 0.0)) < 3.0 and metadata.get("image_type") in {"table", "other"}:
        reasons.append("weak_structure_score")

    deduped: List[str] = []
    seen = set()
    for reason in reasons:
        if reason not in seen:
            seen.add(reason)
            deduped.append(reason)

    # In balanced mode, do not escalate stable grid-style tables that already
    # have very strong OCR confidence and a reasonably dense recovered grid.
    # This keeps image-heavy docx reports from paying heavy-stage cost on every
    # table screenshot while preserving accurate mode for deeper recovery.
    if profile == "balanced":
        high_conf_grid = (
            metadata.get("image_type") == "table"
            and tables
            and all(str(table.get("source", "") or "") == "grid_ocr" for table in tables)
            and float(metadata.get("ocr_confidence", 0.0)) >= 0.94
            and float(metadata.get("ocr_low_conf_ratio", 1.0)) <= 0.04
            and float(metadata.get("ocr_quality_score", 0.0)) >= 4.0
            and float(metadata.get("structured_table_score", 0.0)) >= 4.0
        )
        if high_conf_grid:
            return [reason for reason in deduped if reason not in {"missing_structured_table", "grid_only_layout"}]
    return deduped


def _classify_image_type(text: str, tables: List[Dict[str, Any]]) -> str:
    """根据识别结果判断图片类型。"""
    normalized_text = (text or "").strip()
    if normalized_text.startswith("[图片文件:") and "未识别到文字" in normalized_text:
        normalized_text = ""

    if any(str(t.get("source", "")).startswith("chart_ocr") for t in tables):
        return "chart"
    if any(t.get("headers") and t.get("rows") for t in tables):
        return "table"
    if normalized_text:
        return "text"
    return "other"


class ImageParser:
    """图片文档解析器"""

    def parse(self, file_path: str, profile: str = "balanced", allow_heavy: bool = True) -> Dict[str, Any]:
        """解析图片文件，通过 OCR 提取文本"""
        from PIL import Image

        try:
            img = Image.open(file_path)
        except Exception as e:
            logger.error(f"无法打开图片: {e}")
            return {"text_content": "", "tables": [], "metadata": {}}

        metadata = {
            "width": img.width,
            "height": img.height,
            "format": img.format or "",
            "mode": img.mode,
        }

        light_ocr = _run_ocr_with_profile(img, profile=profile, stage="light")
        best_candidate = _build_parse_candidate_from_ocr(metadata, light_ocr, profile)
        best_candidate["metadata"]["ocr_stage2_triggered"] = False
        best_candidate["metadata"]["ocr_stage2_used"] = False
        best_candidate["metadata"]["ocr_stage2_reason"] = ""
        best_candidate["metadata"]["ocr_stage2_candidate_triggered"] = False
        best_candidate["metadata"]["ocr_stage2_candidate_reason"] = ""
        best_candidate["metadata"]["ocr_stage2_budget_skipped"] = False

        trigger_reasons = _heavy_ocr_trigger_reasons(best_candidate, profile)
        if trigger_reasons:
            reason_text = ",".join(trigger_reasons)
            best_candidate["metadata"]["ocr_stage2_candidate_triggered"] = True
            best_candidate["metadata"]["ocr_stage2_candidate_reason"] = reason_text
            if not allow_heavy:
                best_candidate["metadata"]["ocr_stage2_budget_skipped"] = True
                return best_candidate

            heavy_ocr = _run_ocr_with_profile(img, profile=profile, stage="heavy")
            heavy_candidate = _build_parse_candidate_from_ocr(metadata, heavy_ocr, profile)
            heavy_score = _parse_candidate_score(heavy_candidate)
            light_score = _parse_candidate_score(best_candidate)

            if heavy_score > light_score + 0.2:
                best_candidate = heavy_candidate
                best_candidate["metadata"]["ocr_stage2_used"] = True
                best_candidate["metadata"]["ocr_stage2_candidate_triggered"] = True
                best_candidate["metadata"]["ocr_stage2_candidate_reason"] = reason_text
            best_candidate["metadata"]["ocr_stage2_triggered"] = True
            best_candidate["metadata"]["ocr_stage2_reason"] = reason_text
            best_candidate["metadata"]["ocr_stage2_budget_skipped"] = False

        final_meta = best_candidate.get("metadata", {}) or {}
        logger.info(
            f"OCR 完成（stage={final_meta.get('ocr_stage')} engine={final_meta.get('ocr_engine')} "
            f"variant={final_meta.get('ocr_variant')} conf={final_meta.get('ocr_confidence', 0.0):.2f} "
            f"low={final_meta.get('ocr_low_conf_ratio', 1.0):.2f} "
            f"score={final_meta.get('ocr_quality_score', -1.0):.2f} "
            f"stage2={final_meta.get('ocr_stage2_used', False)}）"
        )

        return best_candidate
