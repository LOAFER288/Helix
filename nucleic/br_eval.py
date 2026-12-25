"""BR-R0 科研评测器（v0.8.1，确定性、无付费 API）。

修复 v0.8.0 的四项 P0 与其余评测缺陷：
1. 独立身份匹配（br_eval_identity.identity-v0.8.1）：不使用待评价字段值建立对应；
2. 真实 CER 与序列准确率：基于身份匹配对计算 Levenshtein 编辑距离，不再只算相同序列；
3. 完整科研记录评测（br_eval_record.record-eval-v0.8.1）：双链、修饰、靶基因、条件、测量、关联与证据；
4. 修饰归属评测（br_eval_modification.mod-eval-v0.8.1）：身份+链+位置+类型，不再全局集合；
5. 部分参考集：区分完整/限定范围/不完整公开库/部分核验/无参考，未核验候选不直接计 TP/FP；
6. 双链/实验条件/测量：有依据单位归一化，保留原始值，不合并剩余表达率与抑制率；
7. 表格检测与覆盖：独立表格身份 + IoU、页面处理阶段真实计数（coverage 不再空置）；
8. 分层聚合：A/B/C/D、参考范围、协议版本严格隔离，逐专利/逐家族/宏微平均与不可估计计数。

旧版 v0.8.0 评测器冻结副本见 evaluation/brr/br_eval_v080_legacy.py。
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from typing import Any, Iterable

from nucleic.br_eval_identity import (IDENTITY_PROTOCOL_VERSION, extract_identity,
                                      match_records)
from nucleic.br_eval_modification import evaluate_modifications
from nucleic.br_eval_normalize import (NORMALIZATION_VERSION, equivalent_concentration,
                                       equivalent_time, normalize_measurement)
from nucleic.br_eval_record import evaluate_records
from nucleic.br_eval_table import compute_coverage, evaluate_tables

UNESTIMABLE = "不可估计"
EVALUATOR_VERSION = "br-eval-v0.8.1"
EXTRA_CANDIDATE_BUCKETS = ("confirmed_error", "unverified_candidate",
                           "reference_coverage_gap", "confirmed_correct")
REFERENCE_LEVELS = ("A", "B", "C", "D")
REFERENCE_SCOPES = ("complete_manual", "scoped_complete", "partial_public_db",
                    "partially_verified", "none")
_ILLEGAL_BASE_RE = re.compile(r"[^ACGUTN]")


def safe_div(num: float | int, den: float | int) -> float | str:
    return round(float(num) / float(den), 6) if den else UNESTIMABLE


def prf(tp: int, fp: int, fn: int) -> dict[str, float | str]:
    return {"tp": tp, "fp": fp, "fn": fn,
            "precision": safe_div(tp, tp + fp),
            "recall": safe_div(tp, tp + fn),
            "f1": safe_div(2 * tp, 2 * tp + fp + fn)}


def _prf_scoped(tp: int, fp: int, fn: int, *, precision_estimable: bool) -> dict[str, Any]:
    d = prf(tp, fp, fn)
    d["precision_estimable"] = precision_estimable
    if not precision_estimable:
        d["precision"] = UNESTIMABLE
        d["f1"] = UNESTIMABLE
    return d


def normalize_seq(seq: str) -> str:
    return re.sub(r"[\s\u00a0]+", "", str(seq or "")).upper()


def levenshtein_breakdown(reference: str, hypothesis: str) -> dict[str, int]:
    """返回编辑距离及替换/插入/删除计数（确定性回溯）。"""
    a, b = normalize_seq(reference), normalize_seq(hypothesis)
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        dp[i][0] = i
    for j in range(m + 1):
        dp[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            dp[i][j] = min(dp[i - 1][j] + 1, dp[i][j - 1] + 1,
                           dp[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
    subs = ins = dels = 0
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + (a[i - 1] != b[j - 1]):
            if a[i - 1] != b[j - 1]:
                subs += 1
            i -= 1
            j -= 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            dels += 1
            i -= 1
        else:
            ins += 1
            j -= 1
    return {"edits": dp[n][m], "substitutions": subs, "insertions": ins, "deletions": dels,
            "denominator": n}


def sequence_cer(reference: str, hypothesis: str) -> dict[str, Any]:
    """在已匹配的一对序列上计算真实 CER（Levenshtein 编辑距离 / 参考长度）。"""
    b = levenshtein_breakdown(reference, hypothesis)
    if not b["denominator"]:
        return {"cer": UNESTIMABLE, "denominator": 0, "edits": b["edits"],
                "substitutions": b["substitutions"], "insertions": b["insertions"],
                "deletions": b["deletions"]}
    return {"cer": round(b["edits"] / b["denominator"], 6),
            "denominator": b["denominator"], "edits": b["edits"],
            "substitutions": b["substitutions"], "insertions": b["insertions"],
            "deletions": b["deletions"]}


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _pub(data: dict[str, Any]) -> str:
    return _s(data.get("publication") or (data.get("metadata") or {}).get("publication_number"))


def _seq_of(rec: dict[str, Any]) -> tuple[str, str, str]:
    """返回 (原始序列文本, 规范化碱基序列, 角色)；规范化仅去空格与大小写，不纠错。"""
    seq = rec.get("sequence") if isinstance(rec.get("sequence"), dict) else {}
    for key in ("sense", "antisense", "single"):
        strand = seq.get(key)
        if isinstance(strand, dict) and (strand.get("raw") or strand.get("normalized") or strand.get("sequence")):
            raw = _s(strand.get("raw") or strand.get("sequence") or strand.get("normalized"))
            return raw, normalize_seq(raw), _s(strand.get("role") or strand.get("role_raw") or key)
    raw = _s(rec.get("raw_sequence") or rec.get("sequence") if not isinstance(rec.get("sequence"), dict) else "")
    return raw, normalize_seq(raw), _s(rec.get("role") or "unknown")


def _flat_to_records(data: dict[str, Any], pub: str, *, is_reference: bool) -> list[dict[str, Any]]:
    """将旧版扁平 sequences/experiments/measurements 转换为规范记录（身份不依赖字段值）。"""
    out: list[dict[str, Any]] = []
    counters: Counter[str] = Counter()
    for idx, s in enumerate(data.get("sequences") or []):
        if not isinstance(s, dict):
            continue
        compound = _s(s.get("compound_id") or s.get("compound_name") or s.get("original_compound_name"))
        slot = _s(s.get("strand_slot")) or f"strand#{counters[compound]}"
        counters[compound] += 1
        raw = _s(s.get("raw_sequence") or s.get("sequence") or s.get("normalized_sequence"))
        role = _s(s.get("role") or s.get("role_raw") or "unknown")
        strand = {"raw": raw, "normalized": normalize_seq(raw), "role": role,
                  "direction": _s(s.get("direction") or s.get("raw_direction")),
                  "raw_mod_notation": _s(s.get("raw_mod_notation") or s.get("mod_notation")),
                  "modifications": s.get("mod_annotations") or s.get("modifications") or []}
        seq_block: dict[str, Any] = {}
        if role.lower() == "sense":
            seq_block["sense"] = strand
        elif role.lower() == "antisense":
            seq_block["antisense"] = strand
        else:
            seq_block["single"] = strand
        ev = {}
        for src, dst in (("physical_page", "physical_page"), ("printed_page", "printed_page"),
                         ("table_id", "table_id"), ("table_row", "table_row"),
                         ("table_col", "table_col"), ("bbox", "bbox")):
            if s.get(src) is not None:
                ev[dst] = s[src]
        rec = {
            "record_id": f"flat_seq:{idx}", "publication": pub,
            "annotation_id": _s(s.get("annotation_id")),
            "compound_id": compound, "compound_scope": _s(s.get("compound_scope")) or pub,
            "seq_id_no": _s(s.get("seq_id_no")), "strand_slot": slot,
            "identity_granularity": "strand",
            "evidence": ev, "sequence": seq_block,
            "target_gene": _s(s.get("target_gene")),
            "field_status": s.get("field_status") or {},
            "verification_status": s.get("verification_status"),
            "modification_status": s.get("modification_status") or (
                "not_reported" if not strand["modifications"] and not strand["raw_mod_notation"] else "reported"),
        }
        out.append(rec)
    for idx, e in enumerate(data.get("experiments") or []):
        if not isinstance(e, dict):
            continue
        compound = _s(e.get("compound_id") or e.get("compound_name") or e.get("original_compound_name"))
        exp_id = _s(e.get("experiment_id") or e.get("source_experiment_id") or f"E{idx}")
        out.append({
            "record_id": f"flat_exp:{idx}", "publication": pub,
            "annotation_id": _s(e.get("annotation_id")),
            "compound_id": compound, "compound_scope": _s(e.get("compound_scope")) or pub,
            "experiment": dict(e), "experiment_id": exp_id,
            "identity_granularity": "record",
            "field_status": e.get("field_status") or {},
            "evidence": {"physical_page": e.get("physical_page"), "table_id": e.get("table_id"),
                         "table_row": e.get("table_row"), "table_col": e.get("table_col")},
        })
    for idx, m in enumerate(data.get("measurements") or []):
        if not isinstance(m, dict):
            continue
        compound = _s(m.get("compound_id") or m.get("compound_name") or m.get("original_compound_name"))
        meas_id = _s(m.get("measurement_id") or m.get("source_location") or f"M{idx}")
        out.append({
            "record_id": f"flat_meas:{idx}", "publication": pub,
            "annotation_id": _s(m.get("annotation_id")),
            "compound_id": compound, "compound_scope": _s(m.get("compound_scope")) or pub,
            "experiment_id": _s(m.get("experiment_id") or m.get("source_experiment_id")),
            "measurement": dict(m), "measurement_id": meas_id,
            "identity_granularity": "record", "field_status": m.get("field_status") or {},
            "evidence": {"physical_page": m.get("physical_page"), "table_id": m.get("table_id"),
                         "table_row": m.get("table_row"), "table_col": m.get("table_col")},
        })
    for i, r in enumerate(out):
        r["__index__"] = i
    return out


def _records_of(data: dict[str, Any], pub: str, *, is_reference: bool) -> list[dict[str, Any]]:
    if data.get("records"):
        out = [dict(r) for r in data["records"] if isinstance(r, dict)]
        for i, r in enumerate(out):
            r["__index__"] = i
        return out
    return _flat_to_records(data, pub, is_reference=is_reference)


def _in_scope(rec: dict[str, Any], scope: dict[str, Any]) -> bool:
    if not scope:
        return True
    ev = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
    pages = scope.get("pages")
    tables = scope.get("tables")
    if pages is not None and _s(ev.get("physical_page")) and _s(ev.get("physical_page")) not in set(map(str, pages)):
        return False
    if tables is not None and _s(ev.get("table_id")) and _s(ev.get("table_id")) not in set(map(str, tables)):
        return False
    return True


def _stratification(extraction: dict[str, Any], reference: dict[str, Any]) -> dict[str, Any]:
    meta = extraction.get("metadata") or {}
    ref_meta = reference.get("stratification") or {}
    return {
        "pdf_layer": _s(meta.get("pdf_layer") or ref_meta.get("pdf_layer")) or "unknown",
        "table_type": _s(ref_meta.get("table_type")) or "unknown",
        "cross_page": bool(ref_meta.get("cross_page", False)),
        "sequence_listing": bool(ref_meta.get("sequence_listing", False)),
        "modification_table": bool(ref_meta.get("modification_table", False)),
        "experiment_table": bool(ref_meta.get("experiment_table", False)),
        "source": _s(meta.get("source") or ref_meta.get("source")) or "unknown",
        "language": _s(meta.get("language") or ref_meta.get("language")) or "unknown",
    }


def _edit_stats(pairs: list[dict[str, Any]], *, normalized: bool) -> dict[str, Any]:
    den = edits = subs = ins = dels = exact = 0
    for m in pairs:
        p_raw, p_norm, _ = _seq_of(m["prediction"])
        r_raw, r_norm, _ = _seq_of(m["reference"])
        r, h = (r_norm, p_norm) if normalized else (r_raw, p_raw)
        if not r:
            continue
        st = levenshtein_breakdown(r, h)
        den += st["denominator"]
        edits += st["edits"]
        subs += st["substitutions"]
        ins += st["insertions"]
        dels += st["deletions"]
        exact += int(st["edits"] == 0)
    return {"cer": safe_div(edits, den), "cer_denominator_bases": den, "edits": edits,
            "substitutions": subs, "insertions": ins, "deletions": dels,
            "exact_match_count": exact, "matched_pairs": sum(1 for m in pairs if _seq_of(m["reference"])[1])
            if normalized else sum(1 for m in pairs if _seq_of(m["reference"])[0])}


def evaluate_patent(extraction: dict[str, Any], reference: dict[str, Any] | None = None,
                    *, reference_level: str = "D", runtime_s: float | None = None,
                    peak_memory_mb: float | None = None,
                    numeric_tolerance: float = 0.0) -> dict[str, Any]:
    """评估单篇专利；reference 为 None 时仅报告自动覆盖与候选数量。"""
    pub = _pub(extraction) or _pub(reference or {}) or "unknown"
    pred_records = _records_of(extraction, pub, is_reference=False)
    pred_seqs = [r for r in pred_records if _seq_of(r)[1]]
    si_like = [r for r in pred_seqs if 18 <= len(_seq_of(r)[1]) <= 28]
    result: dict[str, Any] = {
        "protocol_version": EVALUATOR_VERSION,
        "identity_protocol": IDENTITY_PROTOCOL_VERSION,
        "normalization_version": NORMALIZATION_VERSION,
        "publication": pub, "reference_level": reference_level,
        "reference_scope": (reference or {}).get("reference_scope") or (
            "none" if reference is None else "partially_verified"),
        "evaluation_scope": (reference or {}).get("evaluation_scope") or "patent",
        "stratification": _stratification(extraction, reference or {}),
        "candidates": {"all": len(pred_seqs), "sirna_like": len(si_like),
                       "experiments": len(extraction.get("measurements") or []),
                       "relations": len(extraction.get("relations") or []),
                       "evidence_keys": len(extraction.get("evidence_keys") or []),
                       "table_issues": len(extraction.get("table_issues") or []),
                       "records": len(pred_records)},
        "runtime_s": runtime_s, "peak_memory_mb": peak_memory_mb,
        "table_detection": UNESTIMABLE, "sequence": {}, "modification": {},
        "association": {}, "complete_record": {}, "coverage": compute_coverage(extraction),
        "estimable_metrics": [], "unestimable_metrics": [], "small_sample_warning": None,
    }
    if reference is None:
        result["unestimable_metrics"] = ["all_reference_based_metrics"]
        return result

    if reference_level not in REFERENCE_LEVELS:
        raise ValueError(f"invalid reference_level: {reference_level}")
    scope_type = result["reference_scope"]
    if scope_type not in REFERENCE_SCOPES:
        raise ValueError(f"invalid reference_scope: {scope_type}")
    scope_manifest = reference.get("reference_scope_manifest") if isinstance(
        reference.get("reference_scope_manifest"), dict) else {}
    complete = bool(reference.get("reference_complete")) or scope_type in ("complete_manual", "scoped_complete")
    if scope_manifest and "reference_complete" in scope_manifest:
        # v0.8.2 参考范围清单由实际标注覆盖决定，禁止以声明覆盖
        complete = bool(scope_manifest["reference_complete"])
        if scope_type in ("complete_manual", "scoped_complete") and not complete:
            result["reference_scope"] = scope_manifest.get("derived_reference_scope", "partially_verified")
            result["scope_override_rejected"] = True
    declared_scope = reference.get("scope") if isinstance(reference.get("scope"), dict) else {}
    coverage_gap = sum(
        max(0, int(it.get("valid_record_count") or 0) - int(it.get("annotated_record_count") or 0))
        for it in (scope_manifest.get("tables") or [])
        if isinstance(it.get("valid_record_count"), int) and isinstance(it.get("annotated_record_count"), int)
    )
    ref_records = _records_of(reference, _pub(reference) or pub, is_reference=True)
    match = match_records(pred_records, ref_records)
    matched = match["matched"]
    result["identity_matching"] = {
        "protocol": match["protocol_version"],
        "match_basis_distribution": dict(Counter(m["match_basis"] for m in matched)),
        "counts": match["counts"],
        "unresolved_reasons": dict(Counter(u["reason"] for u in match["unresolved"])),
        "ambiguous_reasons": dict(Counter(a["reason"] for a in match["ambiguous"])),
        "details": {"matched": [{"prediction_index": m["prediction_index"],
                                 "reference_index": m["reference_index"],
                                 "match_basis": m["match_basis"],
                                 "identity_key": m["identity_key"]} for m in matched],
                    "unresolved": [{"side": u["side"], "index": u["index"],
                                    "reason": u["reason"]} for u in match["unresolved"]],
                    "ambiguous": [{"side": a["side"], "index": a["index"],
                                   "reason": a["reason"]} for a in match["ambiguous"]]},
        "similarity_diagnostic_only": True,
    }

    # ---- 序列评测（基于独立身份匹配，真实编辑距离） ----
    matched_seq = [m for m in matched if _seq_of(m["prediction"])[1] and _seq_of(m["reference"])[1]]
    raw_stats = _edit_stats(matched_seq, normalized=False)
    norm_stats = _edit_stats(matched_seq, normalized=True)
    unmatched_pred = [u["record"] for u in match["unresolved"] if u["side"] == "prediction"]
    unmatched_ref = [u["record"] for u in match["unresolved"] if u["side"] == "reference"]
    amb_pred = [a["record"] for a in match["ambiguous"] if a["side"] == "prediction"]
    amb_ref = [a["record"] for a in match["ambiguous"] if a["side"] == "reference"]
    seq_pred = [r for r in pred_records if _seq_of(r)[1]]
    seq_ref = [r for r in ref_records if _seq_of(r)[1]]

    def seq_prf(records_p: list[dict[str, Any]], records_r: list[dict[str, Any]],
                matched_subset: list[dict[str, Any]], *, exact_only: bool = True) -> dict[str, Any]:
        p_ids = {r["__index__"] for r in records_p}
        r_ids = {r["__index__"] for r in records_r}
        tp = 0
        matched_p, matched_r, mismatched_p, mismatched_r = set(), set(), set(), set()
        for m in matched_subset:
            pi, ri = m["prediction"]["__index__"], m["reference"]["__index__"]
            if pi not in p_ids or ri not in r_ids:
                continue
            matched_p.add(pi)
            matched_r.add(ri)
            err = levenshtein_breakdown(_seq_of(m["reference"])[1], _seq_of(m["prediction"])[1])["edits"]
            if (not exact_only) or err == 0:
                tp += 1
            else:
                mismatched_p.add(pi)
                mismatched_r.add(ri)
        up = len(p_ids - matched_p)
        ur = len(r_ids - matched_r)
        amb_p_seq = sum(1 for a in amb_pred if _seq_of(a)[1])
        amb_r_seq = sum(1 for a in amb_ref if _seq_of(a)[1])
        fp = (up + len(mismatched_p) + amb_p_seq) if complete else 0
        fn = ur + len(mismatched_r) + amb_r_seq
        verified_fp = (sum(1 for u in unmatched_pred if _seq_of(u)[1]
                           and u.get("verification_status") == "confirmed_error")
                       + sum(1 for a in amb_pred if _seq_of(a)[1]
                             and a.get("verification_status") == "confirmed_error")
                       + sum(1 for m in matched_subset
                             if m["prediction"]["__index__"] in mismatched_p
                             and m["prediction"].get("verification_status") == "confirmed_error"))
        return _prf_scoped(tp, fp if complete else verified_fp, fn,
                           precision_estimable=complete)

    matched_si = [m for m in matched_seq if 18 <= len(_seq_of(m["reference"])[1]) <= 28]
    result["sequence"] = {
        "identity_basis": "independent_identity_matching_not_sequence_equality",
        "scope": "sirna_like" if reference.get("scope") == "sirna_like" else "all_candidates",
        "all_candidates": seq_prf(seq_pred, seq_ref, matched_seq),
        "sirna_like": seq_prf([r for r in seq_pred if 18 <= len(_seq_of(r)[1]) <= 28],
                              [r for r in seq_ref if 18 <= len(_seq_of(r)[1]) <= 28], matched_si),
        "raw_sequence": raw_stats, "normalized_sequence": norm_stats,
        "matched_exact_match_rate": safe_div(raw_stats["exact_match_count"], raw_stats["matched_pairs"]),
        "matched_sequence_cer": raw_stats["cer"],
        "normalized_matched_sequence_cer": norm_stats["cer"],
        "cer_denominator_bases": raw_stats["cer_denominator_bases"],
        "cer_edit_counts": {"substitutions": raw_stats["substitutions"],
                            "insertions": raw_stats["insertions"],
                            "deletions": raw_stats["deletions"]},
        "matched_record_count": len(matched_seq),
        "unmatched_prediction_count": sum(1 for r in unmatched_pred if _seq_of(r)[1]),
        "unmatched_reference_count": sum(1 for r in unmatched_ref if _seq_of(r)[1]),
        "ambiguity_count": sum(1 for a in match["ambiguous"] if _seq_of(a["record"])[1]),
        "matched_coverage": safe_div(len(matched_seq), len(seq_ref)),
        "extra_candidate_buckets": _classify_extra_candidates(
            unmatched_pred, amb_pred, _ILLEGAL_BASE_RE, complete, declared_scope),
        "precision_bounds": None,
        "note": "CER 基于身份匹配对真实计算；未核验候选不计 TP/FP；规范化不掩盖修饰或 OCR 错误",
    }

    # ---- 表格检测与覆盖（独立身份 + IoU） ----
    tb = evaluate_tables(extraction, reference)
    result["table_detection"] = tb["detection"]
    result["table_structure"] = tb["structure"]
    result["page_screening"] = tb["page_screening"]
    result["cross_page_merge"] = tb["cross_page_merge"]
    result["coverage"] = tb["coverage"]

    # ---- 修饰归属 ----
    result["modification"] = evaluate_modifications(pred_records, ref_records, match_result=match)

    # ---- 完整科研记录 ----
    rec_eval = evaluate_records(pred_records, ref_records, match_result=match,
                                reference_complete=complete, numeric_tolerance=numeric_tolerance)
    result["complete_record"] = rec_eval
    if coverage_gap:
        # 部分标注表格不能估计完整表格/整篇专利召回率；不得用已标注 10 条冒充 100 条的分母
        for key in ("all_candidates", "sirna_like"):
            d = result["sequence"].setdefault(key, {})
            if isinstance(d.get("recall"), (int, float)):
                d["recall"] = UNESTIMABLE
                d["f1"] = UNESTIMABLE
            d["full_table_recall_estimable"] = False
            d["reference_coverage_gap"] = coverage_gap
        cr = result["complete_record"].get("complete_scientific_record", {}).get("prf", {})
        if isinstance(cr.get("recall"), (int, float)):
            cr["recall"] = UNESTIMABLE
            cr["f1"] = UNESTIMABLE
        result["complete_record"]["scope_coverage_gap"] = coverage_gap
        result["reference_coverage_gap"] = coverage_gap
    role_den = role_ok = 0
    for pair in rec_eval["per_pair"]:
        for role_field in ("sense_role", "antisense_role"):
            chk = pair["checks"][role_field]
            if chk["ref_status"] == "reported":
                role_den += 1
                role_ok += int(chk["equal"])
    result["strand_role_accuracy"] = safe_div(role_ok, role_den)
    result["direction_accuracy"] = rec_eval["single_field"].get("direction", {}).get("accuracy", UNESTIMABLE)
    result["compound_assignment_accuracy"] = rec_eval["single_field"].get("compound_id", {}).get("accuracy", UNESTIMABLE)
    exp_joint = rec_eval["field_level_results"].get("experiment_measurement", {})
    exp_den = exp_joint.get("denominator", 0)
    result["experiment_condition_accuracy"] = {
        "cell_line_raw": rec_eval["single_field"].get("cell_line_raw", {}).get("accuracy", UNESTIMABLE),
        "concentration_raw": rec_eval["single_field"].get("concentration_raw", {}).get("accuracy", UNESTIMABLE),
        "time_raw": rec_eval["single_field"].get("time_raw", {}).get("accuracy", UNESTIMABLE),
        "joint": safe_div(exp_joint.get("correct", 0), exp_den) if exp_den else UNESTIMABLE,
    }
    result["measurement_value_accuracy"] = rec_eval["single_field"].get("raw_value", {}).get("accuracy", UNESTIMABLE)
    result["measurement_unit_accuracy"] = rec_eval["single_field"].get("raw_unit", {}).get("accuracy", UNESTIMABLE)
    result["metric_type_accuracy"] = rec_eval["single_field"].get("metric_type", {}).get("accuracy", UNESTIMABLE)

    # ---- 序列—实验关联（含旧版 relations 兼容） ----
    rel_pred = {(str(r.get("sequence") or r.get("strand_id") or ""),
                 str(r.get("experiment_id") or r.get("measurement_id") or ""))
                for r in extraction.get("relations") or []}
    rel_gold = {(str(r.get("sequence") or r.get("strand_id") or ""),
                 str(r.get("experiment_id") or ""))
                for r in reference.get("relations") or []}
    legacy_rel = prf(len(rel_pred & rel_gold), len(rel_pred - rel_gold), len(rel_gold - rel_pred)) \
        if rel_gold or rel_pred else {"tp": 0, "fp": 0, "fn": 0,
                                      "precision": UNESTIMABLE, "recall": UNESTIMABLE, "f1": UNESTIMABLE}
    record_assoc = rec_eval["association"]["prf"] if complete else {
        **rec_eval["association"]["prf"], "precision": UNESTIMABLE, "f1": UNESTIMABLE}
    # 跨表格关系必须真实评价关系本身，禁止以字段级证据准确率替代
    ref_relation_rows = reference.get("relations") or []
    cross_table_rel = prf(len(rel_pred & rel_gold), len(rel_pred - rel_gold), len(rel_gold - rel_pred)) \
        if ref_relation_rows else None
    if cross_table_rel is not None:
        cross_table_acc = cross_table_rel["f1"]
        if not complete:
            cross_table_rel = {**cross_table_rel, "precision": UNESTIMABLE, "f1": UNESTIMABLE}
            cross_table_acc = UNESTIMABLE
    else:
        cross_table_acc = UNESTIMABLE
    result["association"] = {
        "sequence_experiment_prf": record_assoc if rec_eval["association"]["strict_match_denominator"] else legacy_rel,
        "legacy_relation_set_prf": legacy_rel,
        "cross_table_relation_prf": cross_table_rel,
        "cross_table_association_accuracy": cross_table_acc,
        "experiment_condition_accuracy": result["experiment_condition_accuracy"]["joint"],
        "policy": "cross_table_relation_not_field_evidence_proxy",
    }
    result["estimable_metrics"], result["unestimable_metrics"] = _metric_availability(result)
    return result


def _classify_extra_candidates(unmatched_pred: list[dict[str, Any]],
                               amb_pred: list[dict[str, Any]],
                               illegal_re: re.Pattern[str], complete: bool,
                               declared_scope: dict[str, Any]) -> dict[str, int]:
    buckets = {k: 0 for k in EXTRA_CANDIDATE_BUCKETS}
    for rec in list(unmatched_pred) + list(amb_pred):
        raw, norm, _ = _seq_of(rec)
        if not norm:
            continue
        v = _s(rec.get("verification_status"))
        if v == "confirmed_correct":
            buckets["confirmed_correct"] += 1
        elif v == "confirmed_error" or illegal_re.search(norm):
            buckets["confirmed_error"] += 1
        elif declared_scope and not _in_scope(rec, declared_scope):
            buckets["reference_coverage_gap"] += 1
        elif complete:
            buckets["confirmed_error"] += 1
        else:
            buckets["unverified_candidate"] += 1
    return buckets


def _metric_availability(result: dict[str, Any]) -> tuple[list[str], list[str]]:
    estimable, unestimable = [], []
    watch = ["table_detection", "strand_role_accuracy", "direction_accuracy",
             "compound_assignment_accuracy", "measurement_value_accuracy",
             "measurement_unit_accuracy", "metric_type_accuracy"]
    for k in watch:
        (estimable if result.get(k) != UNESTIMABLE else unestimable).append(k)
    seq = result.get("sequence") or {}
    if isinstance(seq.get("matched_sequence_cer"), (int, float)):
        estimable.append("sequence.matched_sequence_cer")
    else:
        unestimable.append("sequence.matched_sequence_cer")
    for key in ("all_candidates", "sirna_like"):
        d = seq.get(key) or {}
        for sub in ("precision", "recall", "f1"):
            (estimable if isinstance(d.get(sub), (int, float)) else unestimable).append(f"sequence.{key}.{sub}")
    for key in ("category_prf", "position_prf", "joint_prf"):
        d = (result.get("modification") or {}).get(key) or {}
        for sub in ("precision", "recall", "f1"):
            (estimable if isinstance(d.get(sub), (int, float)) else unestimable).append(f"modification.{key}.{sub}")
    for key, d in (result.get("complete_record") or {}).items():
        if isinstance(d, dict) and isinstance(d.get("prf"), dict):
            for sub in ("precision", "recall", "f1"):
                (estimable if isinstance(d["prf"].get(sub), (int, float))
                 else unestimable).append(f"complete_record.{key}.{sub}")
    return sorted(set(estimable)), sorted(set(unestimable))


def _sum_prf(rows: Iterable[dict[str, Any]], path: tuple[str, ...]) -> dict[str, Any]:
    sums = {"tp": 0, "fp": 0, "fn": 0}
    present = False
    for r in rows:
        cur: Any = r
        for p in path:
            cur = cur.get(p) if isinstance(cur, dict) else None
        if isinstance(cur, dict) and all(isinstance(cur.get(k), int) for k in sums):
            present = True
            for k in sums:
                sums[k] += cur[k]
    return prf(sums["tp"], sums["fp"], sums["fn"]) if present else {
        **sums, "precision": UNESTIMABLE, "recall": UNESTIMABLE, "f1": UNESTIMABLE}


def _macro(rows: list[dict[str, Any]], paths: list[tuple[str, ...]]) -> dict[str, Any]:
    out = {}
    for path in paths:
        vals = []
        for r in rows:
            cur: Any = r
            for p in path:
                cur = cur.get(p) if isinstance(cur, dict) else None
            if isinstance(cur, (int, float)):
                vals.append(float(cur))
        out[".".join(path)] = round(statistics.mean(vals), 6) if vals else UNESTIMABLE
    return out


_MACRO_PATHS = [("sequence", "all_candidates", "f1"), ("sequence", "sirna_like", "recall"),
                ("sequence", "matched_sequence_cer"), ("sequence", "normalized_matched_sequence_cer"),
                ("strand_role_accuracy",), ("direction_accuracy",),
                ("table_detection", "f1"), ("page_screening", "f1"),
                ("modification", "category_prf", "f1"), ("modification", "position_prf", "f1"),
                ("modification", "joint_prf", "f1"),
                ("modification", "single_strand_full_pattern_match_rate"),
                ("modification", "duplex_full_pattern_match_rate"),
                ("association", "sequence_experiment_prf", "f1"),
                ("complete_record", "complete_scientific_record", "f1"),
                ("complete_record", "complete_scientific_record", "strict_match_rate")]


def _group_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    micro = {"sequence": {k: _sum_prf(rows, ("sequence", k))
                          for k in ("all_candidates", "sirna_like")},
             "table_detection": _sum_prf(rows, ("table_detection",)),
             "page_screening": _sum_prf(rows, ("page_screening",)),
             "modification": {k: _sum_prf(rows, ("modification", k))
                              for k in ("category_prf", "position_prf", "joint_prf")},
             "association": {"sequence_experiment_prf": _sum_prf(
                 rows, ("association", "sequence_experiment_prf",))},
             "complete_record": {k: _sum_prf(rows, ("complete_record", k, "prf"))
                                 for k in ("sequence_record", "duplex_structure",
                                           "experiment_measurement", "association",
                                           "complete_scientific_record")}}
    fam: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        fam[_s(r.get("family_key")) or _s(r.get("publication"))].append(r)
    per_family = {}
    for k, v in sorted(fam.items()):
        den = sum(((x.get("sequence") or {}).get("raw_sequence") or {}).get("denominator", 0) for x in v
                  if isinstance(((x.get("sequence") or {}).get("raw_sequence") or {}).get("denominator"), int))
        edits = sum(((x.get("sequence") or {}).get("raw_sequence") or {}).get("edits", 0) for x in v
                    if isinstance(((x.get("sequence") or {}).get("raw_sequence") or {}).get("edits"), int))
        per_family[k] = {"patents": len(v),
                         "complete_record_prf": _sum_prf(v, ("complete_record", "complete_scientific_record", "prf")),
                         "sequence_cer": safe_div(edits, den),
                         "cer_denominator_bases": den, "cer_edits": edits}
    strat: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        for k, v in (r.get("stratification") or {}).items():
            strat[k][str(v)] += 1
    estimable = Counter()
    unestimable = Counter()
    for r in rows:
        for m in r.get("estimable_metrics") or []:
            estimable[m] += 1
        for m in r.get("unestimable_metrics") or []:
            unestimable[m] += 1
    runtimes = [float(r["runtime_s"]) for r in rows if isinstance(r.get("runtime_s"), (int, float))]
    return {
        "patents": len(rows), "micro": micro, "macro": _macro(rows, _MACRO_PATHS),
        "per_patent": rows, "per_family": per_family,
        "stratification_counts": {k: dict(v) for k, v in strat.items()},
        "valid_denominators": {"patents": len(rows),
                               "estimable_metrics": dict(estimable),
                               "unestimable_metrics": dict(unestimable),
                               "estimable_metric_count": sum(1 for m in estimable),
                               "unestimable_metric_count": sum(1 for m in unestimable)},
        "unmatched_and_ambiguous": {
            "unmatched_predictions": sum(r.get("identity_matching", {}).get("counts", {}).get(
                "unresolved_predictions", 0) for r in rows),
            "unmatched_references": sum(r.get("identity_matching", {}).get("counts", {}).get(
                "unresolved_references", 0) for r in rows),
            "ambiguous": sum(r.get("identity_matching", {}).get("counts", {}).get("ambiguous", 0)
                             for r in rows),
        },
        "runtime_total_s": round(sum(runtimes), 3) if runtimes else UNESTIMABLE,
        "runtime_mean_s": round(statistics.mean(runtimes), 3) if runtimes else UNESTIMABLE,
        "small_sample_warning": ("样本量不足（少于 5 篇），不支持总体科研结论"
                                 if len(rows) < 5 else None),
    }


def aggregate(evaluations: Iterable[dict[str, Any]], *, strict: bool = True) -> dict[str, Any]:
    """分层聚合：默认拒绝混合 A/B/C/D、参考范围、评测范围或协议版本。"""
    rows = list(evaluations)
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        key = (str(r.get("reference_level", "D")), str(r.get("reference_scope", "none")),
               str(r.get("evaluation_scope", "patent")), str(r.get("protocol_version", EVALUATOR_VERSION)))
        groups[key].append(r)
    if strict and len(groups) > 1:
        raise ValueError("refusing to mix evaluation strata: " + "; ".join(
            f"level={k[0]} scope={k[1]} eval_scope={k[2]} protocol={k[3]} (n={len(v)})"
            for k, v in sorted(groups.items())))
    summaries = [{"reference_level": k[0], "reference_scope": k[1],
                  "evaluation_scope": k[2], "protocol_version": k[3],
                  **_group_summary(v)} for k, v in sorted(groups.items())]
    primary = summaries[0] if len(summaries) == 1 else None
    return {"protocol_version": EVALUATOR_VERSION, "strict_isolation": strict,
            "group_count": len(groups), "groups": summaries,
            "micro": primary["micro"] if primary else None,
            "macro": primary["macro"] if primary else None,
            "per_patent": primary["per_patent"] if primary else None,
            "per_family": primary["per_family"] if primary else None,
            "runtime_total_s": primary["runtime_total_s"] if primary else None,
            "runtime_mean_s": primary["runtime_mean_s"] if primary else None,
            "small_sample_warning": primary["small_sample_warning"] if primary else None}
