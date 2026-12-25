"""BR-2 专利智能提取分层评测器（确定性、无付费 API）。

设计原则：
- 参考标准分 A/B/C/D 四级分别报告，不混合为单一「真实准确率」；
- 序列字符错误率 CER 明确匹配分母，未匹配记录由召回率反映，不混淆口径；
- 无有效分母一律返回「不可估计」；
- 同时报告微平均、宏平均与逐专利结果，避免大型专利掩盖其他专利失败；
- 参考集未覆盖的额外候选拆分为「已确认错误 / 未核验候选 / 参考覆盖不足」，不一律判错。
"""

from __future__ import annotations

import re
import statistics
from typing import Any, Iterable

UNESTIMABLE = "不可估计"
EXTRA_CANDIDATE_BUCKETS = ("confirmed_error", "unverified_candidate", "reference_coverage_gap")


def safe_div(num: float | int, den: float | int) -> float | str:
    return round(float(num) / float(den), 6) if den else UNESTIMABLE


def prf(tp: int, fp: int, fn: int) -> dict[str, float | str]:
    return {"tp": tp, "fp": fp, "fn": fn,
            "precision": safe_div(tp, tp + fp),
            "recall": safe_div(tp, tp + fn),
            "f1": safe_div(2 * tp, 2 * tp + fp + fn)}


def normalize_seq(seq: str) -> str:
    return re.sub(r"[\s\u00a0]+", "", str(seq or "")).upper()


def sequence_cer(reference: str, hypothesis: str) -> dict[str, Any]:
    """在已匹配的一对序列上计算字符错误率（Levenshtein 编辑距离 / 参考长度）。"""
    a, b = normalize_seq(reference), normalize_seq(hypothesis)
    if not a:
        return {"cer": UNESTIMABLE, "denominator": 0, "edits": 0}
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return {"cer": round(prev[-1] / len(a), 6), "denominator": len(a), "edits": prev[-1]}


def _candidate_sequences(extraction: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for s in extraction.get("sequences") or []:
        seq = s.get("raw_sequence") or s.get("sequence") or s.get("normalized_sequence") or ""
        seq = normalize_seq(seq)
        if not seq:
            continue
        out.append({
            "sequence": seq,
            "role": s.get("role") or s.get("role_raw") or "unknown",
            "mod_notation": s.get("raw_mod_notation") or s.get("mod_notation") or "",
            "modifications": s.get("mod_annotations") or s.get("modifications") or [],
            "compound_name": s.get("compound_name") or s.get("original_compound_name") or "",
            "evidence_key": s.get("evidence_key") or "",
            "source_method": s.get("extraction_method") or "",
        })
    return out


def _reference_sequences(reference: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for s in reference.get("sequences") or []:
        seq = normalize_seq(s.get("sequence") or s.get("raw_sequence") or "")
        if seq:
            out.append(s | {"sequence": seq})
    return out


def _set_prf(pred: set[str], gold: set[str]) -> dict[str, float | str]:
    return prf(len(pred & gold), len(pred - gold), len(gold - pred))


def evaluate_patent(extraction: dict[str, Any], reference: dict[str, Any] | None = None,
                    *, reference_level: str = "D", runtime_s: float | None = None,
                    peak_memory_mb: float | None = None) -> dict[str, Any]:
    """评估单篇专利；reference 为 None 时仅报告自动覆盖与候选数量。"""
    pub = (extraction.get("metadata") or {}).get("publication_number") or reference.get("publication") if reference else (
        extraction.get("metadata") or {}).get("publication_number") or "unknown"
    cands = _candidate_sequences(extraction)
    si_like = [c for c in cands if 18 <= len(c["sequence"]) <= 28]
    result: dict[str, Any] = {
        "publication": pub, "reference_level": reference_level,
        "candidates": {"all": len(cands), "sirna_like": len(si_like),
                       "experiments": len(extraction.get("measurements") or []),
                       "relations": len(extraction.get("relations") or []),
                       "evidence_keys": len(extraction.get("evidence_keys") or []),
                       "table_issues": len(extraction.get("table_issues") or [])},
        "runtime_s": runtime_s, "peak_memory_mb": peak_memory_mb,
        "table_detection": UNESTIMABLE, "sequence": {}, "modification": {},
        "association": {}, "complete_record": {}, "coverage": {},
    }
    if reference is None:
        return result

    gold = _reference_sequences(reference)
    gold_si = [g for g in gold if 18 <= len(g["sequence"]) <= 28]
    pred_seqs = {c["sequence"] for c in cands}
    gold_seqs = {g["sequence"] for g in gold}
    # 已匹配序列的精确匹配率与字符错误率（明确分母）
    matched = pred_seqs & gold_seqs
    cer_rows = [sequence_cer(g, h) for g, h in ((s, s) for s in matched)]
    cer_den = sum(r["denominator"] for r in cer_rows)
    cer_edits = sum(r["edits"] for r in cer_rows)
    # 额外候选分类：已知错误（OCR 非法字符）/ 未核验 / 参考覆盖不足
    illegal = re.compile(r"[^ACGUTN]")
    buckets = {"confirmed_error": 0, "unverified_candidate": 0, "reference_coverage_gap": 0}
    for c in cands:
        if c["sequence"] in gold_seqs:
            continue
        if illegal.search(c["sequence"]):
            buckets["confirmed_error"] += 1
        elif reference.get("reference_complete"):
            buckets["confirmed_error"] += 1
        else:
            buckets["unverified_candidate"] += 1
    result["sequence"] = {
        "scope": "sirna_like" if reference.get("scope") == "sirna_like" else "all_candidates",
        "all_candidates": prf(len(pred_seqs & gold_seqs), len(pred_seqs - gold_seqs), len(gold_seqs - pred_seqs)),
        "sirna_like": prf(len({c["sequence"] for c in si_like} & {g["sequence"] for g in gold_si}),
                          len({c["sequence"] for c in si_like} - {g["sequence"] for g in gold_si}),
                          len({g["sequence"] for g in gold_si} - {c["sequence"] for c in si_like})),
        "matched_exact_match_rate": safe_div(sum(1 for r in cer_rows if r["edits"] == 0), len(cer_rows)),
        "matched_sequence_cer": safe_div(cer_edits, cer_den),
        "cer_denominator_bases": cer_den,
        "extra_candidate_buckets": buckets,
        "note": "CER 仅统计已与参考匹配的序列对；未匹配记录由召回率与额外候选分类反映",
    }
    # 表格检测（若参考给出表格坐标/表数）
    if "tables" in reference:
        pred_tables = {str(t.get("table_id") or t.get("physical_page")) for t in extraction.get("tables_detected") or []}
        gold_tables = {str(t.get("table_id") or t.get("physical_page")) for t in reference["tables"]}
        result["table_detection"] = _set_prf(pred_tables, gold_tables)
    # 链角色 / 修饰类别 / 修饰位置
    roles_pred = {(c["compound_name"], c["sequence"]): c["role"] for c in cands}
    roles_gold = {(g.get("compound_name", ""), g["sequence"]): g.get("role", "unknown") for g in gold}
    common_roles = set(roles_pred) & set(roles_gold)
    role_ok = sum(1 for k in common_roles if roles_pred[k] == roles_gold[k])
    result["strand_role_accuracy"] = safe_div(role_ok, len(common_roles))
    mod_pred = {tuple(sorted(set(str(m.get("category") or m.get("type") or "") for m in c["modifications"])))
                for c in cands if c["modifications"]}
    mod_gold = {tuple(sorted(set(str(m.get("category") or m.get("type") or "") for m in g.get("modifications") or [])))
                for g in gold if g.get("modifications")}
    result["modification"] = {
        "category_accuracy": safe_div(len(mod_pred & mod_gold), len(mod_gold)) if mod_gold else UNESTIMABLE,
        "position_prf": _set_prf(
            {str(m.get("position")) for c in cands for m in c["modifications"] if m.get("position") is not None},
            {str(m.get("position")) for g in gold for m in g.get("modifications") or [] if m.get("position") is not None}),
    }
    # 序列—实验关联与完整科研记录
    rel_pred = {(str(r.get("sequence") or r.get("strand_id")), str(r.get("experiment_id") or r.get("measurement_id")))
                for r in extraction.get("relations") or []}
    rel_gold = {(str(r.get("sequence")), str(r.get("experiment_id"))) for r in reference.get("relations") or []}
    result["association"] = {"sequence_experiment_prf": _set_prf(rel_pred, rel_gold),
                             "experiment_condition_accuracy": UNESTIMABLE}
    if reference.get("experiments"):
        exp_pred = {(str(e.get("compound_name")), str(e.get("cell_line_raw")), str(e.get("concentration_raw")),
                     str(e.get("time_raw"))) for e in extraction.get("experiments") or []}
        exp_gold = {(str(e.get("compound_name")), str(e.get("cell_line_raw")), str(e.get("concentration_raw")),
                     str(e.get("time_raw"))) for e in reference["experiments"]}
        result["association"]["experiment_condition_accuracy"] = safe_div(len(exp_pred & exp_gold), len(exp_gold))
    rec_pred = {(c["compound_name"], c["sequence"]) for c in cands}
    rec_gold = {(g.get("compound_name", ""), g["sequence"]) for g in gold}
    result["complete_record"] = _set_prf(rec_pred, rec_gold)
    return result


def aggregate(evaluations: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """微平均与宏平均（忽略「不可估计」），附逐专利结果。"""
    rows = list(evaluations)
    metrics = ("table_detection", "sequence", "strand_role_accuracy", "modification",
               "association", "complete_record")
    micro = {"sequence": {}, "table_detection": {}, "modification": {}, "association": {}, "complete_record": {}}
    for key in ("all_candidates", "sirna_like"):
        sums = {"tp": 0, "fp": 0, "fn": 0}
        for r in rows:
            d = ((r.get("sequence") or {}).get(key) or {})
            for k in sums:
                if isinstance(d.get(k), int):
                    sums[k] += d[k]
        micro["sequence"][key] = prf(sums["tp"], sums["fp"], sums["fn"])
    for r in rows:
        for key, subkey in (("table_detection", None), ("association", "sequence_experiment_prf"),
                            ("complete_record", None), ("modification", "position_prf")):
            d = (r.get(key) or {})
            d = d.get(subkey) if subkey else d
            if not isinstance(d, dict) or not all(isinstance(d.get(k), int) for k in ("tp", "fp", "fn")):
                continue
            tgt = micro.setdefault(key, {})
            tgt.setdefault(subkey or "prf", {"tp": 0, "fp": 0, "fn": 0})
            for k in ("tp", "fp", "fn"):
                tgt[subkey or "prf"][k] += d[k]
    for key, val in list(micro.items()):
        if key == "sequence":
            continue
        for subkey, d in list(val.items()):
            val[subkey] = prf(d["tp"], d["fp"], d["fn"])
    macro: dict[str, Any] = {}
    for path in (("sequence", "all_candidates", "f1"), ("sequence", "sirna_like", "recall"),
                 ("sequence", "matched_sequence_cer"), ("strand_role_accuracy",),
                 ("table_detection", "f1"), ("association", "sequence_experiment_prf", "f1"),
                 ("complete_record", "f1")):
        vals = []
        for r in rows:
            cur: Any = r
            for p in path:
                cur = (cur or {}).get(p) if isinstance(cur, dict) else None
            if isinstance(cur, (int, float)):
                vals.append(float(cur))
        key = ".".join(path)
        macro[key] = round(statistics.mean(vals), 6) if vals else UNESTIMABLE
    runtimes = [float(r["runtime_s"]) for r in rows if isinstance(r.get("runtime_s"), (int, float))]
    return {"patents": len(rows), "micro": micro, "macro": macro,
            "runtime_total_s": round(sum(runtimes), 3) if runtimes else UNESTIMABLE,
            "runtime_mean_s": round(statistics.mean(runtimes), 3) if runtimes else UNESTIMABLE,
            "per_patent": rows}
