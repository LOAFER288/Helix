"""科研实体归属、来源列定位与方向转换可靠性的共享确定性核验（v0.7.2）。

本模块供工作流组装、证据准入闸门与导出层共同调用，确保：
- 化合物、正反义链、实验与测量在组装前核验真实归属与来源专利；
- 测量证据绑定到具体表格列/单元格与列头化合物标识，不能拿同表其他列或无关可重放证据顶替；
- 所有证据与关系的来源 publication 与目标化合物 publication 一致（同名化合物跨专利不归并）；
- 方向转换不可靠时派生 3'→5' 字段留空、原文保留、持久化 QC 告警。
"""

from __future__ import annotations

import re
from typing import Any

from nucleic.db import insert_row, json_dump, json_load, utc_now
from nucleic.modifications import reverse_notation_direction, summarize_cm_sirnadb_modifications

DIRECTION_RELIABILITY_POLICY_VERSION = "dir-rel-2026-12-24-v1"
DIRECTION_RELIABILITY_POLICY = {
    "version": DIRECTION_RELIABILITY_POLICY_VERSION,
    "formal_3_5_rule": (
        "仅当 reverse_notation_direction(反义有效修饰记法).reliable=True 且该记法无未解析 token 时，"
        "才填充 Modifications_AntiSense_strand_3_5；否则该派生列留空，Modifications_AntiSense_strand "
        "保留原始记法与原始方向，并持久化 open QC（warning）与导出告警。"),
    "formal_preserve_original_rule": "复杂偶联或未知修饰绝不删除原始候选记法，也不得把原文塞进 3'→5' 衍生列冒充已转换。",
    "training_rule": "训练导出排除方向转换不可靠或含未解析修饰 token 的链（未通过训练修饰可靠性准入）。",
    "qc_rules": ["DIRECTION_CONVERSION_UNRELIABLE", "UNPARSED_MODIFICATION_PRESERVED"],
}

_METRIC_OR_COND_HEADER_RE = re.compile(
    r"(?i)(inhibit|silenc|knock|抑制|沉默|浓度|concentration|时间|time|细胞|cell|靶基因|target|编号|名称|"
    r"实验|assay|指标|metric|sd|标准差|^序号$|^name$|^id$)")


def norm_upper_compact(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "")).upper()


def norm_case_compact(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def to_float(val: Any) -> float | None:
    try:
        s = str(val).strip().replace("%", "")
        return float(s) if s else None
    except (TypeError, ValueError):
        return None


def values_equal(a: Any, b: Any) -> bool:
    sa, sb = str(a or "").strip(), str(b or "").strip()
    if sa == sb:
        return True
    fa, fb = to_float(sa), to_float(sb)
    return fa is not None and fb is not None and abs(fa - fb) < 1e-9


def parse_header(exp_row: dict[str, Any]) -> list[str]:
    h = exp_row.get("header")
    if isinstance(h, list):
        return [str(x or "").strip() for x in h]
    hj = exp_row.get("header_json")
    parsed = json_load(hj, None) if isinstance(hj, str) else hj
    if isinstance(parsed, list):
        return [str(x or "").strip() for x in parsed]
    return []


def source_location_coords(loc: Any) -> tuple[int | None, int | None]:
    m = re.search(r"r(\d+)c(\d+)", str(loc or ""), re.I)
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2))


def source_location_table(loc: Any) -> str | None:
    m = re.match(r"\s*([^#\s]+)#", str(loc or ""))
    return m.group(1) if m else None


def strand_role_meta(s: dict[str, Any]) -> dict[str, Any]:
    meta = json_load(s.get("role_raw"), {}) if s.get("role_raw") else {}
    return meta if isinstance(meta, dict) else {}


def compound_label_matches(label: Any, source_compound_id: Any, original_names: list[str] | tuple = ()) -> bool:
    lab = re.sub(r"\s+", "", str(label or "")).upper()
    cid = re.sub(r"\s+", "", str(source_compound_id or "")).upper()
    if not lab or not cid:
        return False
    candidates = {cid, *{re.sub(r"\s+", "", str(x or "")).upper() for x in original_names if x}}
    for c in candidates:
        if not c:
            continue
        if lab == c or lab.endswith("-" + c) or c.endswith("-" + lab):
            return True
    return False


def known_publication_compound_ids(conn, publication_id: int | None) -> set[str]:
    if publication_id is None:
        return set()
    return {re.sub(r"\s+", "", str(r["source_compound_id"] or "")).upper()
            for r in conn.execute("SELECT source_compound_id FROM compound WHERE publication_id=?", (publication_id,))}


def _bbox_from_ev(ev: dict[str, Any]) -> list[float] | None:
    info = json_load(ev.get("bbox_json"), {}) if isinstance(ev.get("bbox_json"), str) else (ev.get("bbox_json") or {})
    if isinstance(info, list) and len(info) >= 4:
        return [float(x) for x in info[:4]]
    if isinstance(info, dict):
        for k in ("clip_bbox", "table_bbox", "bbox"):
            v = info.get(k)
            if isinstance(v, list) and len(v) >= 4:
                return [float(x) for x in v[:4]]
    return None


def _bbox_contains(outer: list[float] | None, inner: list[float] | None, tol: float = 3.0) -> bool:
    if not outer or not inner or len(outer) < 4 or len(inner) < 4:
        return False
    return (inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol
            and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol)


def evidence_supports_sequence_value(ev: dict[str, Any], strand: dict[str, Any], meta: dict[str, Any]) -> bool:
    """核验证据原文是否支持该链的序列/修饰（兼容整页行排序交错的区域 OCR 原文）。"""
    raw = str(ev.get("raw_text") or "")
    seq = str(strand.get("raw_sequence") or strand.get("normalized_sequence") or "").upper()
    mod = str(strand.get("raw_mod_notation") or "")
    compact_up = norm_upper_compact(raw)
    if seq and seq in compact_up:
        return True
    if mod and norm_case_compact(mod) in norm_case_compact(raw):
        return True
    method = str(ev.get("extraction_method") or "")
    if method in ("pdf_raster_table_ocr", "pdf_ocr_table", "pdf_ocr_local", "pdf_text_layer+ocr_local"):
        ev_tid = str(ev.get("table_id") or "")
        s_tid = str(meta.get("table_id") or "")
        if ev_tid and s_tid and ev_tid != s_tid:
            return False
        # 行序交错 OCR：检查至少一个连续片段（序列 8-mer 或修饰记法 8 字符片段）在证据原文中
        frags = [seq[i:i + 8] for i in range(0, max(0, len(seq) - 7))] if len(seq) >= 8 else ([seq] if seq else [])
        for f in frags:
            if f and f in compact_up:
                return True
        mod_c = norm_case_compact(mod)
        mfrags = [mod_c[i:i + 8] for i in range(0, max(0, len(mod_c) - 7))] if len(mod_c) >= 8 else ([mod_c] if mod_c else [])
        for f in mfrags:
            if f and f in raw.replace(" ", "").replace("\n", ""):
                return True
    return False


def evidence_supports_measurement_value(ev: dict[str, Any], meas: dict[str, Any], exp: dict[str, Any],
                                       comp: dict[str, Any], known_cids: set[str]) -> tuple[bool, list[str]]:
    """核验测量值证据：优先按表格列号定位具体单元格并核对列头化合物归属，拒绝同表他列顶替。"""
    reasons: list[str] = []
    m_val = meas.get("raw_value")
    r_loc = meas.get("source_location")
    loc_row, loc_col1 = source_location_coords(r_loc)
    loc_tab = source_location_table(r_loc)
    ev_tab = ev.get("table_id")
    ev_row = ev.get("table_row")
    ev_col = ev.get("table_col")

    if loc_tab and ev_tab and str(loc_tab) != str(ev_tab):
        reasons.append(f"measurement_evidence_table_mismatch:{loc_tab}!={ev_tab}")
    if loc_row is not None and ev_row is not None and int(loc_row) != int(ev_row):
        reasons.append(f"measurement_evidence_row_mismatch:{loc_row}!={ev_row}")
    if loc_col1 is not None and ev_col is not None and int(loc_col1) - 1 != int(ev_col):
        reasons.append(f"measurement_evidence_col_mismatch:source_location_1based_c{loc_col1}_evidence_0based_col{ev_col}")

    header = parse_header(exp)
    col_idx: int | None = None
    if ev_col is not None:
        col_idx = int(ev_col)
    elif loc_col1 is not None:
        col_idx = int(loc_col1) - 1

    cell_value_ok = False
    col_label_checked = False
    if col_idx is not None and col_idx >= 0:
        raw = str(ev.get("raw_text") or "")
        lines = [ln for ln in raw.splitlines() if ln.strip()] or [raw]
        if any("|" in ln or "\t" in ln for ln in lines):
            for ln in lines:
                cells = [c.strip() for c in re.split(r"\||\t", ln)]
                if 0 <= col_idx < len(cells) and values_equal(cells[col_idx], m_val):
                    cell_value_ok = True
                    break
            if not cell_value_ok:
                reasons.append(f"measurement_value_not_at_bound_evidence_column:col={col_idx},expect={m_val}")
            if header and 0 <= col_idx < len(header):
                label = str(header[col_idx] or "").strip()
                if label and not _METRIC_OR_COND_HEADER_RE.search(label):
                    col_label_checked = True
                    if not compound_label_matches(label, comp.get("source_compound_id")):
                        # 若列头属于另一已知化合物或明确矩阵列头，判为跨化合物列错绑
                        reasons.append(f"measurement_column_header_not_target_compound:header[{col_idx}]={label!r},expect={comp.get('source_compound_id')!r}")
        else:
            # 证据非表格行文本：退化为数值边界核对
            nums = [float(x) for x in re.findall(r"[-+]?\d+(?:\.\d+)?", raw)]
            fv = to_float(m_val)
            if fv is not None and any(abs(v - fv) < 1e-9 for v in nums):
                cell_value_ok = True
            elif str(m_val or "").strip() and str(m_val).strip() in raw:
                cell_value_ok = True
            if not cell_value_ok:
                reasons.append("measurement_value_absent_in_bound_evidence")
    else:
        raw = str(ev.get("raw_text") or "")
        fv = to_float(m_val)
        nums = [float(x) for x in re.findall(r"[-+]?\d+(?:\.\d+)?", raw)] if fv is not None else []
        if fv is not None and any(abs(v - fv) < 1e-9 for v in nums):
            cell_value_ok = True
        elif str(m_val or "").strip() and str(m_val).strip() in raw:
            cell_value_ok = True
        if not cell_value_ok:
            reasons.append("measurement_value_absent_in_bound_evidence")

    return (not reasons and cell_value_ok), reasons


def verify_experiment_ownership_and_evidence(
    conn,
    exp: dict[str, Any],
    *,
    comp: dict[str, Any],
    strict_field_paths: bool = False,
) -> tuple[bool, list[str]]:
    """核验实验归属指定化合物（含来源列头化合物标识）、证据来源专利及测量单元格绑定。"""
    errors: list[str] = []
    rev = conn.execute("SELECT id, compound_id FROM compound_revision WHERE id=?",
                       (int(exp["compound_revision_id"]),)).fetchone()
    if not rev or int(rev["compound_id"]) != int(comp["id"]):
        errors.append(f"experiment_not_owned_by_target_compound:exp_rev_compound={rev['compound_id'] if rev else None},target={comp['id']}")

    exp_oes = [dict(r) for r in conn.execute(
        "SELECT * FROM observation_evidence WHERE entity_type='experiment' AND entity_id=? ORDER BY id",
        (int(exp["id"]),))]
    from nucleic.condition_evidence import CONDITION_FIELDS
    if strict_field_paths and not any(o.get("field_path") in ("experiment_conditions", "context", "target_gene", *CONDITION_FIELDS)
                                      for o in exp_oes):
        errors.append(f"missing_experiment_field_evidence:experiment#{exp['id']}")
    if strict_field_paths:
        from nucleic.condition_evidence import verify_condition_field_bindings
        errors.extend(verify_condition_field_bindings(conn, exp, comp=comp, strict=True))

    exp_ev_ids = {int(o["evidence_id"]) for o in exp_oes if o.get("evidence_id") is not None}
    ev_map: dict[int, dict[str, Any]] = {}
    if exp_ev_ids:
        q = ",".join("?" for _ in exp_ev_ids)
        for r in conn.execute(f"SELECT e.*, s.publication_id AS src_pub_id FROM evidence e "
                              f"LEFT JOIN source_version s ON s.id=e.source_version_id WHERE e.id IN ({q})", sorted(exp_ev_ids)):
            ev_map[int(r["id"])] = dict(r)
            if r["src_pub_id"] is not None and comp.get("publication_id") is not None \
                    and int(r["src_pub_id"]) != int(comp["publication_id"]):
                errors.append(f"cross_patent_experiment_evidence:evidence#{r['id']},src_pub={r['src_pub_id']},comp_pub={comp['publication_id']}")

    meas_rows = [dict(r) for r in conn.execute("SELECT * FROM measurement WHERE experiment_id=? ORDER BY id", (int(exp["id"]),))]
    if not meas_rows:
        errors.append(f"experiment_has_no_measurements:experiment#{exp['id']}")
    known_cids = known_publication_compound_ids(conn, comp.get("publication_id"))
    for m in meas_rows:
        m_oes = [dict(r) for r in conn.execute(
            "SELECT * FROM observation_evidence WHERE entity_type='measurement' AND entity_id=? ORDER BY id",
            (int(m["id"]),))]
        if strict_field_paths and not any(o.get("field_path") == "raw_value" for o in m_oes):
            errors.append(f"missing_measurement_value_evidence:measurement#{m['id']}")
            continue
        cand_ev_ids = [int(o["evidence_id"]) for o in m_oes
                       if o.get("evidence_id") is not None and (o.get("field_path") in ("raw_value", "measurement_value") or not strict_field_paths)]
        if not cand_ev_ids and not strict_field_paths:
            cand_ev_ids = [int(o["evidence_id"]) for o in m_oes if o.get("evidence_id") is not None]
        evs: list[dict[str, Any]] = []
        for eid in cand_ev_ids:
            if eid in ev_map:
                evs.append(ev_map[eid])
            else:
                row = conn.execute(
                    "SELECT e.*, s.publication_id AS src_pub_id FROM evidence e "
                    "LEFT JOIN source_version s ON s.id=e.source_version_id WHERE e.id=?", (eid,)).fetchone()
                if row:
                    evs.append(dict(row))
        cross_pat = [e for e in evs if e.get("src_pub_id") is not None and comp.get("publication_id") is not None
                     and int(e["src_pub_id"]) != int(comp["publication_id"])]
        if cross_pat:
            errors.append(f"cross_patent_measurement_evidence:measurement#{m['id']},evidence_ids={[e['id'] for e in cross_pat]}")
            continue
        if not evs:
            errors.append(f"measurement_without_evidence:measurement#{m['id']}")
            continue
        per_ev = [evidence_supports_measurement_value(e, m, exp, comp, known_cids) for e in evs]
        if not any(ok for ok, _ in per_ev):
            detail = sorted({r for _, rs in per_ev for r in rs})
            errors.append(f"measurement_evidence_does_not_support_value_or_compound:measurement#{m['id']}:{','.join(detail[:3])}")
        eff_v = m.get("effective_raw_value")
        if eff_v is not None and str(eff_v) != str(m.get("raw_value")) and strict_field_paths:
            hist = conn.execute(
                "SELECT 1 FROM revision_history WHERE (entity_type='measurement' AND entity_id=? AND field_name='raw_value') "
                "OR (entity_type='compound_revision' AND entity_id=(SELECT compound_revision_id FROM experiment WHERE id=?) "
                "AND field_name='source_lineage') LIMIT 1", (int(m["id"]), int(exp["id"]))).fetchone()
            if not hist:
                errors.append(f"effective_measurement_value_changed_without_revision_history:measurement#{m['id']}")
    return (not errors), sorted(set(errors))


def verify_strand_ownership_and_evidence(
    conn,
    s: dict[str, Any],
    *,
    comp: dict[str, Any],
    strict_field_paths: bool = False,
) -> tuple[bool, list[str]]:
    """核验链归属指定化合物与来源专利、具备具体序列字段证据且证据内容支持原始序列。"""
    errors: list[str] = []
    rev = conn.execute("SELECT id, compound_id FROM compound_revision WHERE id=?",
                       (int(s["compound_revision_id"]),)).fetchone()
    if not rev or int(rev["compound_id"]) != int(comp["id"]):
        errors.append(f"strand_not_owned_by_target_compound:strand#{s['id']},rev_compound={rev['compound_id'] if rev else None},target={comp['id']}")

    meta = strand_role_meta(s)
    orig_names = [str(x) for x in (meta.get("original_compound_name"), comp.get("source_compound_id")) if x]
    # 若链 role_raw 明确记录了原始化合物名且与目标化合物身份冲突，拒绝（如 D2 的链塞给 D1）
    oc = meta.get("original_compound_name")
    if oc and comp.get("source_compound_id") and not compound_label_matches(oc, comp.get("source_compound_id"), [str(comp.get("source_compound_id"))]):
        errors.append(f"strand_original_compound_name_mismatch:{oc}!={comp.get('source_compound_id')}")

    oes = [dict(r) for r in conn.execute(
        "SELECT * FROM observation_evidence WHERE entity_type='strand' AND entity_id=? ORDER BY id",
        (int(s["id"]),))]
    if strict_field_paths and not any(o.get("field_path") in ("raw_sequence", "sequence") for o in oes):
        errors.append(f"missing_strand_sequence_field_evidence:strand#{s['id']}")

    ev_ids = [int(o["evidence_id"]) for o in oes if o.get("evidence_id") is not None]
    evs: list[dict[str, Any]] = []
    if ev_ids:
        q = ",".join("?" for _ in ev_ids)
        for r in conn.execute(f"SELECT e.*, s.publication_id AS src_pub_id FROM evidence e "
                              f"LEFT JOIN source_version s ON s.id=e.source_version_id WHERE e.id IN ({q})", ev_ids):
            d = dict(r)
            evs.append(d)
            if d.get("src_pub_id") is not None and comp.get("publication_id") is not None \
                    and int(d["src_pub_id"]) != int(comp["publication_id"]):
                errors.append(f"cross_patent_strand_evidence:strand#{s['id']},evidence#{d['id']},src_pub={d['src_pub_id']}")
    if not evs:
        errors.append(f"strand_without_any_evidence:strand#{s['id']}")
    else:
        seq_evs = [e for e in evs if any(o["evidence_id"] == e["id"] and o.get("field_path") in ("raw_sequence", "sequence")
                                         for o in oes)] or (evs if not strict_field_paths else [])
        if strict_field_paths and not seq_evs:
            errors.append(f"missing_strand_sequence_field_evidence:strand#{s['id']}")
        if not any(evidence_supports_sequence_value(e, s, meta) for e in seq_evs):
            errors.append(f"strand_sequence_not_supported_by_bound_evidence:strand#{s['id']}")
        if strict_field_paths and (s.get("raw_mod_notation") or s.get("effective_mod_notation")):
            if not any(o.get("field_path") in ("modification_notation", "modification_semantics") for o in oes):
                errors.append(f"missing_strand_modification_field_evidence:strand#{s['id']}")
        eff_mod = s.get("effective_mod_notation")
        if eff_mod and str(eff_mod) != str(s.get("raw_mod_notation") or "") and strict_field_paths:
            hist = conn.execute(
                "SELECT 1 FROM revision_history WHERE (entity_type='strand' AND entity_id=? AND field_name='effective_mod_notation') "
                "OR (entity_type='compound_revision' AND entity_id=? AND field_name='source_lineage') LIMIT 1",
                (int(s["id"]), int(s["compound_revision_id"]))).fetchone()
            if not hist:
                errors.append(f"effective_modification_changed_without_revision_history:strand#{s['id']}")
        # 链几何位置与表格证据区域一致性（若两者都有 bbox 且表 id 一致）
        cb = meta.get("cell_bbox")
        ev_tid = str(meta.get("table_id") or "")
        if isinstance(cb, list) and len(cb) >= 4 and ev_tid:
            t_ev = next((e for e in evs if str(e.get("table_id") or "") == ev_tid), None)
            if t_ev is not None and _bbox_from_ev(t_ev) is not None and not _bbox_contains(_bbox_from_ev(t_ev), cb):
                errors.append(f"strand_cell_bbox_outside_bound_table_evidence:strand#{s['id']}")

    # 若链与靶基因绑定且化合物/实验靶基因可核对，由调用方进一步核对；此处核 role_raw 与序列长度
    return (not errors), sorted(set(errors))


def sync_direction_reliability_qc(
    conn,
    *,
    entity_type: str,
    entity_id: int,
    mod_notation: str | None,
    plain_seq: str = "",
    evidence_id: int | None = None,
) -> dict[str, Any]:
    """幂等持久化方向转换/未解析修饰 QC（不删除原始信息），返回方向可靠性与告警信息。"""
    notation_eff = str(mod_notation or "").strip()
    dir_src = notation_eff or (plain_seq or "")
    dir_rev = reverse_notation_direction(dir_src) if dir_src else {
        "notation": "", "reliable": True, "reason": "empty_notation_and_sequence"}
    summ = summarize_cm_sirnadb_modifications(notation_eff, plain_seq or "") if notation_eff else {
        "types": "", "locations": "", "positions": "", "has_unknown": False, "has_modification": False}
    warnings: list[dict[str, Any]] = []
    now = utc_now()
    if not dir_rev["reliable"]:
        exists = conn.execute(
            "SELECT id FROM qc_issue WHERE entity_type=? AND entity_id=? AND rule_id='DIRECTION_CONVERSION_UNRELIABLE' "
            "AND status='open' LIMIT 1", (entity_type, int(entity_id))).fetchone()
        if not exists:
            insert_row(conn, "qc_issue", {
                "entity_type": entity_type, "entity_id": int(entity_id),
                "rule_id": "DIRECTION_CONVERSION_UNRELIABLE", "severity": "warning",
                "message": (f"反义/链修饰记法无法可靠进行 3'→5' 方向转换（{dir_rev['reason']}）；"
                            "Modifications_AntiSense_strand 保留原始记法，衍生 3'→5' 列按规则留空，需人工核对"),
                "evidence_id": evidence_id, "created_at": now,
            })
        warnings.append({
            "entity_type": entity_type, "entity_id": int(entity_id),
            "warning_type": "direction_conversion_unreliable",
            "field": "Modifications_AntiSense_strand_3_5",
            "reason": dir_rev["reason"], "original_notation": notation_eff,
            "original_preserved": True, "export_3_5_value": "",
            "policy_version": DIRECTION_RELIABILITY_POLICY_VERSION,
            "action": "派生 3'→5' 列留空；原始修饰记法保留；生成可查询 open QC（warning）并写入导出报告",
        })
    if str(summ.get("has_unknown")) == "True":
        exists = conn.execute(
            "SELECT id FROM qc_issue WHERE entity_type=? AND entity_id=? AND rule_id='UNPARSED_MODIFICATION_PRESERVED' "
            "AND status='open' LIMIT 1", (entity_type, int(entity_id))).fetchone()
        if not exists:
            insert_row(conn, "qc_issue", {
                "entity_type": entity_type, "entity_id": int(entity_id),
                "rule_id": "UNPARSED_MODIFICATION_PRESERVED", "severity": "warning",
                "message": "修饰记法含未识别 token，已保留原始字符串并进入人工审核队列",
                "evidence_id": evidence_id, "created_at": now,
            })
        warnings.append({
            "entity_type": entity_type, "entity_id": int(entity_id),
            "warning_type": "unparsed_modification_preserved",
            "field": "modification_notation", "reason": "修饰记法含未识别 token",
            "original_notation": notation_eff, "original_preserved": True,
            "policy_version": DIRECTION_RELIABILITY_POLICY_VERSION,
            "action": "保留原始字符串并进入人工审核队列",
        })
    return {
        "direction_reliable": bool(dir_rev["reliable"]) and str(summ.get("has_unknown")) != "True",
        "reverse_result": dir_rev, "modification_summary": summ, "warnings": warnings,
        "policy_version": DIRECTION_RELIABILITY_POLICY_VERSION,
    }
