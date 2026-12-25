"""BR-R0.7：表格独立身份、IoU 匹配与页面处理覆盖率（coverage 真实计算）。

表格身份协议：table-identity-v0.8.1
1) 精确身份：(publication, physical_page, table_id)；
2) 同页空间身份：当两侧均提供 bbox 时按 IoU 一对一贪心匹配，默认阈值 0.5；
3) 跨页逻辑表：logical_table_id 单独评测合并准确率，不与单页表混算。

页面覆盖区分：已扫描 / 已解析 / OCR 候选 / 已执行 OCR / 已恢复结构 / 已提取科研记录 /
跳过（附原因）/ 失败（附原因）/ 截断候选数。执行解析不等于成功提取。
"""

from __future__ import annotations

from typing import Any

TABLE_PROTOCOL = "table-identity-v0.8.1"
DEFAULT_IOU_THRESHOLD = 0.5


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _norm_text(v: Any) -> str:
    return " ".join(_s(v).split())


def _bbox(t: dict[str, Any]) -> list[float] | None:
    b = t.get("bbox")
    if isinstance(b, (list, tuple)) and len(b) == 4:
        try:
            return [float(x) for x in b]
        except (TypeError, ValueError):
            return None
    return None


def iou(a: list[float], b: list[float]) -> float:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return round(inter / union, 6) if union > 0 else 0.0


def _table_key(t: dict[str, Any], pub: str) -> tuple[str, ...] | None:
    page = _s(t.get("physical_page"))
    tid = _s(t.get("table_id"))
    if not (pub and page and tid):
        return None
    return (pub, page, tid)


def _prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    return {"tp": tp, "fp": fp, "fn": fn,
            "precision": round(tp / (tp + fp), 6) if tp + fp else "不可估计",
            "recall": round(tp / (tp + fn), 6) if tp + fn else "不可估计",
            "f1": round(2 * tp / (2 * tp + fp + fn), 6) if (2 * tp + fp + fn) else "不可估计"}


def match_tables(pred_tables: list[dict[str, Any]], ref_tables: list[dict[str, Any]],
                 *, publication: str = "", iou_threshold: float = DEFAULT_IOU_THRESHOLD) -> dict[str, Any]:
    """独立表格身份的一对一匹配（精确 ID 优先，剩余按同页 IoU）。"""
    if not (0.0 < iou_threshold <= 1.0):
        raise ValueError("iou_threshold must be in (0, 1]")
    p = [dict(t) for t in pred_tables or [] if isinstance(t, dict)]
    r = [dict(t) for t in ref_tables or [] if isinstance(t, dict)]
    for i, t in enumerate(p):
        t["__i__"] = i
    for j, t in enumerate(r):
        t["__j__"] = j
    exact: list[dict[str, Any]] = []
    used_p, used_r = set(), set()
    by_key: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for j, t in enumerate(r):
        k = _table_key(t, publication)
        if k:
            by_key.setdefault(k, []).append(t)
    for i, t in enumerate(p):
        k = _table_key(t, publication)
        if k and len(by_key.get(k, [])) == 1:
            rt = by_key[k][0]
            if rt["__j__"] not in used_r:
                exact.append({"prediction_index": i, "reference_index": rt["__j__"],
                              "basis": "exact_table_id", "iou": None})
                used_p.add(i)
                used_r.add(rt["__j__"])
    # 同页 IoU 贪心匹配
    candidates = []
    for i, pt in enumerate(p):
        if i in used_p:
            continue
        pb = _bbox(pt)
        if pb is None:
            continue
        for j, rt in enumerate(r):
            if j in used_r:
                continue
            if _s(pt.get("physical_page")) != _s(rt.get("physical_page")):
                continue
            rb = _bbox(rt)
            if rb is None:
                continue
            val = iou(pb, rb)
            if val >= iou_threshold:
                candidates.append((val, i, j))
    candidates.sort(key=lambda c: (-c[0], c[1], c[2]))
    for val, i, j in candidates:
        if i in used_p or j in used_r:
            continue
        exact.append({"prediction_index": i, "reference_index": j,
                      "basis": "bbox_iou", "iou": val})
        used_p.add(i)
        used_r.add(j)
    return {"matched": exact, "unmatched_predictions": [i for i in range(len(p)) if i not in used_p],
            "unmatched_references": [j for j in range(len(r)) if j not in used_r],
            "iou_threshold": iou_threshold, "protocol": TABLE_PROTOCOL}


def _cells(t: dict[str, Any]) -> dict[tuple[Any, Any], str]:
    out = {}
    for c in t.get("cells") or []:
        if isinstance(c, dict) and c.get("row") is not None and c.get("col") is not None:
            out[(c["row"], c["col"])] = _norm_text(c.get("text") or c.get("value") or "")
    return out


def evaluate_tables(extraction: dict[str, Any], reference: dict[str, Any],
                    *, iou_threshold: float = DEFAULT_IOU_THRESHOLD) -> dict[str, Any]:
    pub = _s(reference.get("publication") or (extraction.get("metadata") or {}).get("publication_number"))
    pred_tables = extraction.get("tables_detected") or []
    ref_tables = reference.get("tables") or []
    if not ref_tables:
        screening = {"precision": "不可估计", "recall": "不可估计", "f1": "不可估计"}
        ref_screen = (reference.get("screening") or {}).get("required_pages")
        pred_screen = (extraction.get("screening") or {}).get("screened_pages")
        if ref_screen is not None and pred_screen is not None:
            rp, gp = set(map(str, pred_screen)), set(map(str, ref_screen))
            screening = _prf(len(rp & gp), len(rp - gp), len(gp - rp))
        return {"detection": "不可估计", "structure": "不可估计",
                "page_screening": screening,
                "cross_page_merge": {"accuracy": "不可估计", "denominator": 0},
                "coverage": compute_coverage(extraction)}
    m = match_tables(pred_tables, ref_tables, publication=pub, iou_threshold=iou_threshold)
    det = _prf(len(m["matched"]), len(m["unmatched_predictions"]), len(m["unmatched_references"]))

    cell_tp = cell_fp = cell_fn = 0
    row_ok = row_den = col_ok = col_den = 0
    for pair in m["matched"]:
        pt, rt = pred_tables[pair["prediction_index"]], ref_tables[pair["reference_index"]]
        pc, rc = _cells(pt), _cells(rt)
        if not rc:
            continue
        cell_tp += sum(1 for k, v in pc.items() if k in rc and v == rc[k])
        cell_fp += sum(1 for k, v in pc.items() if k not in rc or v != rc[k])
        cell_fn += sum(1 for k, v in rc.items() if k not in pc)
        prows, rrows = {k[0] for k in pc}, {k[0] for k in rc}
        pcols, rcols = {k[1] for k in pc}, {k[1] for k in rc}
        row_den += len(rrows)
        row_ok += len(rrows & prows)
        col_den += len(rcols)
        col_ok += len(rcols & pcols)
    structure = {
        "cell_recognition_prf": _prf(cell_tp, cell_fp, cell_fn),
        "row_assignment_accuracy": round(row_ok / row_den, 6) if row_den else "不可估计",
        "column_assignment_accuracy": round(col_ok / col_den, 6) if col_den else "不可估计",
        "matched_tables_with_cell_reference": sum(1 for pair in m["matched"]
                                                  if _cells(ref_tables[pair["reference_index"]])),
    }
    # 跨页逻辑表合并
    cross = {"accuracy": "不可估计", "denominator": 0}
    if reference.get("logical_tables"):
        ref_map = {_s(lt.get("logical_table_id")): sorted(set(lt.get("pages") or []))
                   for lt in reference["logical_tables"] if lt.get("logical_table_id")}
        pred_map = {_s(lt.get("logical_table_id")): sorted(set(lt.get("pages") or []))
                    for lt in (extraction.get("logical_tables") or []) if lt.get("logical_table_id")}
        if ref_map:
            ok = sum(1 for k, v in ref_map.items() if pred_map.get(k) == v)
            cross = {"accuracy": round(ok / len(ref_map), 6), "denominator": len(ref_map),
                     "correct": ok}
    # 页面筛查
    screening = {"precision": "不可估计", "recall": "不可估计", "f1": "不可估计"}
    ref_screen = (reference.get("screening") or {}).get("required_pages")
    pred_screen = (extraction.get("screening") or {}).get("screened_pages")
    if ref_screen is not None and pred_screen is not None:
        rp, gp = set(map(str, pred_screen)), set(map(str, ref_screen))
        screening = _prf(len(rp & gp), len(rp - gp), len(gp - rp))
    return {"detection": det, "structure": structure, "cross_page_merge": cross,
            "page_screening": screening, "matching": m, "coverage": compute_coverage(extraction)}


def compute_coverage(extraction: dict[str, Any]) -> dict[str, Any]:
    """真实计算页面覆盖率；parse_not_equal_extract 防止把解析等同于提取成功。"""
    cov = extraction.get("coverage") if isinstance(extraction.get("coverage"), dict) else {}
    pages = extraction.get("pages") or []
    by_status: dict[str, list[Any]] = {}
    reasons: dict[str, list[Any]] = {}
    for p in pages:
        if isinstance(p, dict):
            st = _s(p.get("status")) or "unknown"
            by_status.setdefault(st, []).append(p.get("physical_page"))
            if p.get("reason"):
                reasons.setdefault(st, []).append({"page": p.get("physical_page"),
                                                   "reason": p.get("reason")})
    total = cov.get("total_pages")
    if total is None:
        total = len(pages) or None
    scanned = cov.get("scanned_pages", len(by_status.get("scanned", [])))
    parsed = cov.get("parsed_pages", len(by_status.get("parsed", [])))
    ocr_cand = cov.get("ocr_candidate_pages", len(by_status.get("ocr_candidate", [])))
    ocr_exec = cov.get("ocr_executed_pages", len(by_status.get("ocr_executed", [])))
    struct = cov.get("structure_recovered_pages", len(by_status.get("structure_recovered", [])))
    extracted = cov.get("record_extracted_pages")
    if extracted is None and "record_extracted" in by_status:
        extracted = len(by_status["record_extracted"])
    skipped = cov.get("skipped_pages", reasons.get("skipped", []))
    failed = cov.get("failed_pages", reasons.get("failed", []))
    truncated = cov.get("truncated_candidates", 0)
    ratio = lambda a, b: round(float(a) / float(b), 6) if b else "不可估计"
    return {
        "total_pages": total,
        "scanned_pages": scanned, "parsed_pages": parsed,
        "ocr_candidate_pages": ocr_cand, "ocr_executed_pages": ocr_exec,
        "structure_recovered_pages": struct,
        "record_extracted_pages": extracted,
        "skipped_pages": skipped, "failed_pages": failed,
        "truncated_candidates": truncated,
        "scanned_ratio": ratio(scanned, total),
        "parsed_ratio": ratio(parsed, total),
        "structure_recovered_ratio": ratio(struct, total),
        "record_extracted_ratio": ratio(extracted, total),
        "record_extraction_page_coverage": ratio(extracted, total),
        "parse_not_equal_extract": True if extracted is not None else "不可估计",
        "policy": "parsed_page_never_counted_as_successful_extraction",
    }
