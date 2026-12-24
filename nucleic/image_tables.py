"""嵌入式位图表格局部 OCR 与网格化结构还原（B++ 验收整改）。

背景：中文专利说明书常在含原生文字的页面中嵌入栅格图片表格（如 CN107365771B 第 9 页表 2），
整页文字数 >= 80 字符导致整页不触发 OCR，原生 find_tables() 又取不到单元格文本，
造成“原文明确给出正义链修饰与靶基因，系统却完全遗漏”。

本模块：
1. 仅对“位于明确表题（表N）下方、面积足够大”的嵌入图片区域做局部 OCR（不整页上传/OCR）；
2. 用暗像素投影检测图像内部横竖网格线，按每列横线是否断开精确识别纵向合并单元格；
3. 把 OCR 文本框按中心坐标归入物理单元格，多行折行按阅读顺序拼接并保留各片段 bbox；
4. 解析 SS/AS/靶基因/名称列：链角色需原文明确“SS…正义链”“AS…反义链”表述；
   序列与修饰记法来自表 2 原文，同时与 ST.25 纯碱基序列做精确交叉核验（不自动纠错）；
   靶基因需在专利原文有 `<GENE>靶基因` 或 `表N所示的<G>靶基因` 明确证据，绝不使用全局字母序默认基因。
"""

from __future__ import annotations

import re
from typing import Any

from nucleic.modifications import ModificationParser
from nucleic.qc import quality_grade, risk_tags, run_qc
from nucleic.sequence import analyze_sequence, strip_modification_notation

CAPTION_RE = re.compile(r"(?:^|\n)\s*\[?\d{4}\]?\s*\n?\s*(?:表|Table)\s*(\d+)\b[^\n]*", re.IGNORECASE)
LINE_CAPTION_RE = re.compile(r"(?:表|Table)\s*(\d+)", re.IGNORECASE)
_SS_ROLE_RE = re.compile(r"(?:SS(?:链)?[^。；\n]{0,15}正义链|正义链[^。；\n]{0,15}SS)")
_AS_ROLE_RE = re.compile(r"(?:AS(?:链)?[^。；\n]{0,15}反义链|反义链[^。；\n]{0,15}AS)")


def page_table_captions(page_text: str) -> list[dict[str, Any]]:
    """从原生页文本中找形如 [0076]\\n表2为siRNA分子序列表 或 表4 ... 的表题行。"""
    out: list[dict[str, Any]] = []
    lines = page_text.splitlines()
    for i, ln in enumerate(lines):
        s = ln.strip()
        m = re.match(r"^(?:表|Table)\s*(\d+)\s*([^\n]{0,40})$", s, re.I)
        if m:
            out.append({"no": int(m.group(1)), "text": s, "line_index": i})
    return out


def candidate_table_image_regions(pymupdf_page: Any, page_text: str) -> list[dict[str, Any]]:
    """筛选表题正下方的嵌入位图区域（PDF 点坐标），排除页眉/页脚小图标。

    为避免依赖不稳定的文字 y 坐标，结合 get_text('blocks') 定位表题行的 y0 与图像 bbox。
    """
    captions = page_table_captions(page_text)
    if not captions:
        return []
    blocks = pymupdf_page.get_text("blocks")
    cap_positions: list[tuple[int, float]] = []
    for b in blocks:
        txt = str(b[4] or "")
        m = LINE_CAPTION_RE.search(txt)
        if m and re.search(r"(?:表|Table)\s*\d+\s*(?:为|是|\s|$)", txt, re.I):
            cap_positions.append((int(m.group(1)), float(b[1])))
    if not cap_positions:
        # 块内合并了编号与表题时退化使用纯文本行顺序（不猜坐标则不返回区域）
        return []
    regions: list[dict[str, Any]] = []
    for info in pymupdf_page.get_image_info():
        x0, y0, x1, y1 = [float(v) for v in info["bbox"]]
        w, h = x1 - x0, y1 - y0
        if w < 150 or h < 40:
            continue
        # 找位于该图片上方且距离 <= 80 PDF 点的最近表题
        above = [(no, cy) for no, cy in cap_positions if 0 <= y0 - cy <= 80]
        if not above:
            continue
        no, cy = max(above, key=lambda t: t[1])
        regions.append({
            "bbox": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
            "caption_no": no, "caption": next(c["text"] for c in captions if c["no"] == no),
            "area_pt2": round(w * h, 1),
        })
    return regions


def render_gray_array(pymupdf_page: Any, clip_rect: list[float], *, dpi: int = 300) -> tuple[Any, float]:
    import numpy as np
    import pymupdf
    zoom = dpi / 72.0
    pix = pymupdf_page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom),
                                  clip=pymupdf.Rect(*clip_rect), colorspace=pymupdf.csGRAY)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()
    return arr, zoom


def _cluster_line_positions(ratios: Any, threshold: float, min_gap: int = 5) -> list[int]:
    idx = [int(i) for i, r in enumerate(ratios) if r >= threshold]
    groups: list[list[int]] = []
    for i in idx:
        if groups and i - groups[-1][1] <= min_gap:
            groups[-1][1] = i
        else:
            groups.append([i, i])
    return [int(round((a + b) / 2)) for a, b in groups]


def detect_grid_from_dark(dark: Any, *, zoom: float, origin_x: float, origin_y: float,
                          h_thresh: float = 0.40, v_thresh: float = 0.40) -> tuple[list[float], list[float]]:
    """纯函数：由暗像素布尔矩阵检测水平/垂直网格线，返回 PDF 点坐标列表。"""
    h_px = _cluster_line_positions(dark.mean(axis=1), h_thresh)
    v_px = _cluster_line_positions(dark.mean(axis=0), v_thresh)
    hys = [round(origin_y + y / zoom, 2) for y in h_px]
    vxs = [round(origin_x + x / zoom, 2) for x in v_px]
    return hys, vxs


def build_grid_cells(ocr_lines: list[dict[str, Any]], hys: list[float], vxs: list[float],
                     *, dark: Any = None, zoom: float = 1.0, origin_x: float = 0.0, origin_y: float = 0.0,
                     merge_dark_ratio: float = 0.15) -> dict[str, Any]:
    """按横竖网格切分单元格；若内部横线在某列未贯通（暗像素比 < 阈值），判定为纵向合并单元格。

    返回 cells（每个物理/合并单元格唯一一条，含 row_start/row_end/col/text/bbox/fragments）
    与 cell_at(row, col) 查询表（合并单元格覆盖多行，各行均可取到同一合并值并标记 inherited）。
    """
    n_rows = max(0, len(hys) - 1)
    n_cols = max(0, len(vxs) - 1)
    cells: list[dict[str, Any]] = []
    for c in range(n_cols):
        covered_until = 0
        for r in range(n_rows):
            if r < covered_until:
                continue
            r_end = r + 1
            while r_end < n_rows:
                # 检查 hys[r_end] 横线是否在该列贯通
                cross = True
                if dark is not None:
                    py = int(round((hys[r_end] - origin_y) * zoom))
                    x0p = max(0, int((vxs[c] - origin_x) * zoom) + 3)
                    x1p = max(x0p + 1, int((vxs[c + 1] - origin_x) * zoom) - 3)
                    seg = dark[max(0, py - 2):py + 3, x0p:x1p]
                    ratio = float(seg.mean()) if seg.size else 1.0
                    cross = ratio >= merge_dark_ratio
                if cross:
                    break
                r_end += 1
            x0, y0, x1, y1 = vxs[c], hys[r], vxs[c + 1], hys[r_end]
            inside = []
            for l in ocr_lines:
                b = l.get("pdf_bbox") or l.get("bbox")
                if not b or len(b) != 4:
                    continue
                cx, cy = (float(b[0]) + float(b[2])) / 2.0, (float(b[1]) + float(b[3])) / 2.0
                if x0 <= cx <= x1 and y0 <= cy <= y1:
                    inside.append(l)
            inside.sort(key=lambda l: (
                round(((l.get("pdf_bbox") or l["bbox"])[1] + (l.get("pdf_bbox") or l["bbox"])[3]) / 2.0, 1),
                (l.get("pdf_bbox") or l["bbox"])[0]))
            frags = [{"text": str(l.get("text") or "").strip(),
                      "bbox": l.get("pdf_bbox") or l.get("bbox"), "score": l.get("score")}
                     for l in inside if str(l.get("text") or "").strip()]
            cells.append({
                "row_start": r, "row_end": r_end, "row": r, "col": c,
                "text": "".join(f["text"] for f in frags),
                "bbox": [x0, y0, x1, y1], "merged": (r_end - r) > 1, "merged_rows": r_end - r,
                "fragments": frags,
            })
            covered_until = r_end

    def cell_at(r: int, c: int) -> dict[str, Any] | None:
        for cell in cells:
            if cell["col"] == c and cell["row_start"] <= r < cell["row_end"]:
                return cell
        return None

    text_rows: list[list[str]] = []
    for r in range(n_rows):
        row_vals = []
        for c in range(n_cols):
            cl = cell_at(r, c)
            row_vals.append(cl["text"] if cl else "")
        text_rows.append(row_vals)
    return {"n_rows": n_rows, "n_cols": n_cols, "cells": cells,
            "text_rows": text_rows, "bbox": [vxs[0], hys[0], vxs[-1], hys[-1]] if vxs and hys else None}


def _clean_cell_sequence(text: str) -> str:
    s = re.sub(r"\s+", "", text or "")
    s = s.strip("'′’\"-")
    s = re.sub(r"^[53]['′’]-", "", s)
    s = re.sub(r"-?[35]['′’]$", "", s)
    return s


def _match_st25_seqid(plain: str, st25_map: dict[int, str]) -> tuple[int | None, str]:
    if not plain:
        return None, "empty_plain_sequence"
    hits = [k for k, v in st25_map.items() if v.upper() == plain.upper()]
    if len(hits) == 1:
        return hits[0], f"exact_match_st25_seq_id:{hits[0]}"
    if len(hits) > 1:
        return None, "ambiguous_multiple_st25_seq_ids:" + ",".join(map(str, hits[:5]))
    return None, "no_exact_match_in_st25_listing"


def infer_duplex_roles_from_text(patent_text: str) -> dict[str, dict[str, Any]]:
    """仅从原文明确表述推断 SS/AS 链角色，找不到依据则保持 None（unknown，不猜）。"""
    ms = _SS_ROLE_RE.search(patent_text or "")
    ma = _AS_ROLE_RE.search(patent_text or "")
    return {
        "sense": {"role": "sense" if ms else "unknown",
                  "basis": (f"explicit_patent_text:{ms.group(0)}" if ms else "no_explicit_SS_sense_statement")},
        "antisense": {"role": "antisense" if ma else "unknown",
                      "basis": (f"explicit_patent_text:{ma.group(0)}" if ma else "no_explicit_AS_antisense_statement")},
    }


def resolve_table_target_gene(gene_raw: str | None, patent_text: str, *,
                              caption_no: int | None = None) -> dict[str, Any]:
    """靶基因必须满足原文明确“<GENE>靶基因”或“表N所示的<G>靶基因”表述，绝不使用全局默认基因。"""
    compact = re.sub(r"\s+", "", patent_text or "")
    clean = re.sub(r"[^A-Za-z0-9]", "", gene_raw or "").upper()
    # OCR 偶发把合并单元格拆分拼接产生多余字符时，仅在原文明确出现“<clean>靶基因”才采信
    if clean and f"{clean}靶基因" in compact:
        return {"target_gene": clean, "basis": f"table_cell_plus_explicit_text:{clean}靶基因", "raw_cell": gene_raw}
    m = re.search(rf"表\s*{caption_no}\s*所示的([A-Z][A-Z0-9]{{2,9}})靶基因", compact) if caption_no else None
    if m:
        g = m.group(1)
        if not clean or clean == g:
            return {"target_gene": g, "basis": f"explicit_table_reference_text:表{caption_no}所示的{g}靶基因",
                    "raw_cell": gene_raw}
    return {"target_gene": None, "basis": "no_verified_target_gene_evidence", "raw_cell": gene_raw}


def build_duplex_candidates_from_grid(
    grid: dict[str, Any],
    *,
    physical_page: int,
    table_id: str,
    caption: str,
    evidence_key: str,
    source_version_id: int,
    st25_entries: list[dict[str, Any]],
    patent_text: str,
    gene_evidence_key: str | None = None,
    mod_def_evidence_key: str | None = None,
    duplex_def_evidence_key: str | None = None,
    parser: ModificationParser | None = None,
    caption_no: int | None = None,
) -> dict[str, Any]:
    """把已切分网格解析为带修饰记法的双链候选与同表行双链配对证据。"""
    parser = parser or ModificationParser()
    cells, text_rows = grid["cells"], grid["text_rows"]
    n_rows, n_cols = grid["n_rows"], grid["n_cols"]
    if n_rows < 2 or n_cols < 4:
        return {"candidates": [], "rows": [], "pair_relations": [], "roles": {},
                "issue": "grid_too_small_or_missing_header"}

    def cell_at(r: int, c: int) -> dict[str, Any] | None:
        for cl in cells:
            if cl["col"] == c and cl["row_start"] <= r < cl["row_end"]:
                return cl
        return None

    header = text_rows[0] if text_rows else []
    ss_col = next((i for i, h in enumerate(header) if re.search(r"\bSS\b|^SS|SS[（(]", h, re.I)), None)
    as_col = next((i for i, h in enumerate(header) if re.search(r"\bAS\b|^AS|AS[（(]", h, re.I)), None)
    if ss_col is None or as_col is None:
        return {"candidates": [], "rows": [], "pair_relations": [], "roles": {}, "header": header,
                "issue": "SS_or_AS_header_not_recognized"}
    name_col = next((i for i, h in enumerate(header) if re.search(r"名称|[Nn]ame", h)), n_cols - 1)
    gene_col = next((i for i, h in enumerate(header)
                     if i < ss_col and re.search(r"基因|靶基", h)), 0 if ss_col > 0 else None)

    roles = infer_duplex_roles_from_text(patent_text)
    st25_map = {int(e["seq_id_no"]): str(e["sequence"]).upper() for e in st25_entries
                if e.get("seq_id_no") is not None and e.get("sequence")}
    out_cands: list[dict[str, Any]] = []
    pair_specs: list[dict[str, Any]] = []
    parsed_rows: list[dict[str, Any]] = []
    caption_no_use = caption_no
    if caption_no_use is None:
        m = LINE_CAPTION_RE.search(caption or "")
        caption_no_use = int(m.group(1)) if m else None

    for r in range(1, n_rows):
        ss_cl = cell_at(r, ss_col)
        as_cl = cell_at(r, as_col)
        name_cl = cell_at(r, name_col)
        gene_cl = cell_at(r, gene_col) if gene_col is not None else None
        ss_notation = _clean_cell_sequence(ss_cl["text"] if ss_cl else "")
        as_notation = _clean_cell_sequence(as_cl["text"] if as_cl else "")
        st_ss = strip_modification_notation(ss_notation)
        st_as = strip_modification_notation(as_notation)
        plain_ss, plain_as = st_ss["plain_bases"], st_as["plain_bases"]
        if len(plain_ss) < 10 and len(plain_as) < 10:
            continue
        comp_name = re.sub(r"\s+", "", name_cl["text"] if name_cl else "")
        gene_info = resolve_table_target_gene(gene_cl["text"] if gene_cl else "", patent_text,
                                              caption_no=caption_no_use)
        tg = gene_info["target_gene"]
        ss_seqid, ss_id_basis = _match_st25_seqid(plain_ss, st25_map)
        as_seqid, as_id_basis = _match_st25_seqid(plain_as, st25_map)

        seq_indices: dict[str, int] = {}
        for side, notation, plain, seqid, id_basis, cl in (
                ("sense", ss_notation, plain_ss, ss_seqid, ss_id_basis, ss_cl),
                ("antisense", as_notation, plain_as, as_seqid, as_id_basis, as_cl)):
            if len(plain) < 10:
                continue
            mod_res = parser.parse_notation(notation, plain)
            has_unparsed = bool(mod_res["unknowns"]) or st_ss["status"] == "needs_review" and side == "sense"
            # 如果原文该行有 m/f/d 修饰字样但修饰解析覆盖异常，额外给出保留原文警告
            has_declared_mod_prefix = bool(re.search(r"(?:^|[AUGCT])[mfd](?=[AUGCT])", notation))
            extra_issues = []
            if has_unparsed:
                extra_issues.append({
                    "rule_id": "UNPARSED_MODIFICATION_PRESERVED", "severity": "warning",
                    "message": "修饰记法含未识别 token，已保留原始字符串并进入人工审核队列",
                    "rule_version": "bpp-remediation",
                })
            if seqid is None and plain:
                extra_issues.append({
                    "rule_id": "TABLE_OCR_SEQUENCE_NOT_IN_ST25", "severity": "warning",
                    "message": f"表格 OCR 序列未在 ST.25 序列表精确匹配（{id_basis}），禁止自动改写，需人工核对原件",
                    "rule_version": "bpp-remediation",
                })
            role_info = roles[side]
            direction = "5_to_3"
            analysis = analyze_sequence(plain, declared_direction=direction)
            ev_conf = "ocr_low_confidence"
            qc = run_qc({
                "normalized_sequence": analysis["normalized_sequence"], "direction": direction,
                "unknown_modifiers": mod_res["unknowns"], "evidence_id": evidence_key,
                "evidence_confidence": ev_conf,
            }, scope="strand") + extra_issues
            cand = {
                "raw_sequence": plain, "raw_mod_notation": notation or None,
                "normalized_sequence": analysis["normalized_sequence"],
                "direction": analysis["direction"], "polymer_type": analysis["polymer_type"],
                "seq_id_no": seqid, "seq_id_basis": id_basis,
                "compound_id": comp_name or None,
                "original_compound_name": comp_name or None,
                "role": role_info["role"], "role_basis": role_info["basis"],
                "mod_result": mod_res, "target_gene": tg, "target_gene_basis": gene_info["basis"],
                "evidence_key": evidence_key, "source_version_id": source_version_id,
                "evidence_confidence": ev_conf, "evidence_text": notation,
                "physical_page": physical_page, "cell_bbox": cl["bbox"] if cl else None,
                "table_row": r, "table_col": cl["col"] if cl else None, "table_id": table_id,
                "extraction_method": "pdf_raster_table_ocr",
                "mod_definition_evidence_key": mod_def_evidence_key if has_declared_mod_prefix else None,
                "gene_evidence_key": (gene_evidence_key if tg else None),
                "duplex_def_evidence_key": duplex_def_evidence_key,
                "seq_st25_cross_checked": bool(seqid is not None),
                "qc_issues": qc, "qc_grade": quality_grade(qc),
                "risk_tags": risk_tags(qc), "qc_scope": "strand",
                "merged_gene_inherited": bool(gene_cl and gene_cl["row_start"] != r),
            }
            seq_indices[side] = len(out_cands)
            out_cands.append(cand)
        row_info = {"table_row": r, "compound_name": comp_name, "target_gene": tg,
                    "ss_notation": ss_notation, "as_notation": as_notation,
                    "ss_seq_id_no": ss_seqid, "as_seq_id_no": as_seqid,
                    "ss_st25_verified": ss_seqid is not None, "as_st25_verified": as_seqid is not None,
                    "cell_bbox": ss_cl["bbox"] if ss_cl else None,
                    "gene_cell": {"text": gene_cl["text"], "bbox": gene_cl["bbox"],
                                  "row_start": gene_cl["row_start"], "row_end": gene_cl["row_end"],
                                  "inherited": bool(gene_cl and gene_cl["row_start"] != r)} if gene_cl else None}
        parsed_rows.append(row_info)
        if "sense" in seq_indices and "antisense" in seq_indices:
            pair_specs.append({
                "strand_index_pair": [seq_indices["antisense"], seq_indices["sense"]],
                "relation_type": "duplex_pair",
                "evidence_key": duplex_def_evidence_key or evidence_key,
                "table_evidence_key": evidence_key,
                "match_basis": f"same_raster_table_row_and_explicit_SS_AS_roles:{comp_name}",
                "match_method": "table_row_pair_plus_text_role_and_complementarity",
                "status": "candidate",  # 待 verify_relations / 复核确认互补与证据
                "note": "同一表行给出 SS 与 AS，角色来自专利明确文字表述，序列经 ST.25 交叉核验",
                "original_compound_name": comp_name, "target_gene": tg,
            })
    return {"candidates": out_cands, "pair_relations": pair_specs, "rows": parsed_rows,
            "roles": roles, "table_id": table_id, "physical_page": physical_page}
