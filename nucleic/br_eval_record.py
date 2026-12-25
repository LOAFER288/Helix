"""BR-R0.3 / BR-R0.6：完整科研记录、双链、实验条件与测量评测。

记录类型与必填/条件必填规则（record-eval-v0.8.1）：
- sequence_record：化合物身份、正义链、反义链、链角色、5′→3′ 方向、双链配对、字段级证据；
- duplex_structure：正反义链序列 + 角色 + 方向 + 配对关系；
- experiment_measurement：实验编号、细胞系/体系、浓度、时间、指标类型、测量值、单位、证据；
- association：序列—实验关联（confirmed）与关联端点身份；
- complete_scientific_record：以上全部 + 靶基因（条件必填）+ 修饰（条件必填）+ 字段级证据。

字段状态显式区分：
reported / not_reported_in_source / not_applicable / ambiguous / missing_extraction / extraction_error。
不得将缺失值填 0 或 unknown 后视为正确；不得要求原文不存在的字段必须有值。
"""

from __future__ import annotations

from typing import Any

from nucleic.br_eval_identity import match_records
from nucleic.br_eval_normalize import (equivalent_concentration, equivalent_time,
                                       normalize_measurement, numeric_equal)

RECORD_PROTOCOL = "record-eval-v0.8.1"

FIELD_STATUSES = ("reported", "not_reported_in_source", "not_applicable",
                  "ambiguous", "missing_extraction", "extraction_error")

SEQUENCE_FIELDS = ("compound_id", "sense_sequence", "antisense_sequence",
                   "sense_role", "antisense_role", "direction", "duplex_pair")
EXPERIMENT_FIELDS = ("experiment_id", "cell_line_raw", "concentration_raw",
                     "time_raw", "metric_type", "raw_value", "raw_unit")
COMPLETE_FIELDS = SEQUENCE_FIELDS + EXPERIMENT_FIELDS + (
    "target_gene", "association", "field_evidence")


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _seq_norm(v: Any) -> str:
    import re
    return re.sub(r"[\s\u00a0]+", "", _s(v)).upper()


def _statuses(rec: dict[str, Any]) -> dict[str, str]:
    fs = rec.get("field_status")
    return {str(k): str(v) for k, v in fs.items()} if isinstance(fs, dict) else {}


def _field(rec: dict[str, Any], name: str, status: dict[str, str]) -> tuple[Any, str]:
    """返回 (值, 状态)；不把 0 / unknown 当作已报告的正确值。"""
    st = status.get(name)
    if st in ("not_reported_in_source", "not_applicable", "ambiguous"):
        return (None, st)
    seq = rec.get("sequence") if isinstance(rec.get("sequence"), dict) else {}
    sense = seq.get("sense") if isinstance(seq.get("sense"), dict) else {}
    anti = seq.get("antisense") if isinstance(seq.get("antisense"), dict) else {}
    single = seq.get("single") if isinstance(seq.get("single"), dict) else {}
    exp = rec.get("experiment") if isinstance(rec.get("experiment"), dict) else {}
    meas = rec.get("measurement") if isinstance(rec.get("measurement"), dict) else {}
    assoc = rec.get("association") if isinstance(rec.get("association"), dict) else {}
    values = {
        "compound_id": _s(rec.get("compound_id")),
        "sense_sequence": _seq_norm(sense.get("normalized") or sense.get("raw") or sense.get("sequence")),
        "antisense_sequence": _seq_norm(anti.get("normalized") or anti.get("raw") or anti.get("sequence")),
        "sense_role": _s(sense.get("role") or sense.get("role_raw") or (
            "sense" if single.get("role") == "sense" else "")),
        "antisense_role": _s(anti.get("role") or anti.get("role_raw") or (
            "antisense" if single.get("role") == "antisense" else "")),
        "direction": _s(sense.get("direction") or anti.get("direction") or seq.get("direction")),
        "duplex_pair": _s(seq.get("duplex_pair") or rec.get("duplex_pair")),
        "experiment_id": _s(exp.get("experiment_id") or rec.get("experiment_id")),
        "cell_line_raw": _s(exp.get("cell_line_raw") or rec.get("cell_line_raw")),
        "concentration_raw": _s(exp.get("concentration_raw") or rec.get("concentration_raw")),
        "time_raw": _s(exp.get("time_raw") or rec.get("time_raw")),
        "metric_type": _s(meas.get("metric_type") or rec.get("metric_type")),
        "raw_value": _s(meas.get("raw_value") if meas.get("raw_value") is not None else rec.get("raw_value")),
        "raw_unit": _s(meas.get("raw_unit") or rec.get("raw_unit")),
        "target_gene": _s(rec.get("target_gene") or (rec.get("gene") or {}).get("symbol")),
        "association": _s(assoc.get("status") or assoc.get("sequence_experiment") or rec.get("association_status")),
        "field_evidence": "present" if _has_field_evidence(rec) else "",
    }
    val = values.get(name, "")
    if st:
        return (val, st)
    if val == "":
        return ("", "missing_extraction")
    return (val, "reported")


def _has_field_evidence(rec: dict[str, Any]) -> bool:
    ev = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
    if any(_s(ev.get(k)) for k in ("physical_page", "table_id", "table_row", "table_col",
                                   "evidence_key", "bbox", "seq_listing_position")):
        return True
    fe = rec.get("field_evidence")
    return isinstance(fe, dict) and bool(fe)


def _field_equal(name: str, pv: Any, ps: str, rv: Any, rs: str,
                 *, numeric_tolerance: float = 0.0) -> dict[str, Any]:
    if rs in ("not_reported_in_source", "not_applicable"):
        ok = ps == rs
        return {"equal": ok, "reason": "conditional_status_satisfied" if ok
                else "conditional_status_mismatch"}
    if rs == "ambiguous":
        return {"equal": ps == "ambiguous", "reason": "reference_ambiguous"}
    if ps in ("not_reported_in_source", "not_applicable", "ambiguous", "missing_extraction"):
        if ps == rs:
            return {"equal": True, "reason": "both_same_absence_status"}
        return {"equal": False, "reason": f"prediction_{ps}_vs_reference_{rs}"}
    if name == "concentration_raw":
        res = equivalent_concentration(pv, rv)
        return {"equal": res["equivalent"], "reason": res["reason"]}
    if name == "time_raw":
        res = equivalent_time(pv, rv)
        return {"equal": res["equivalent"], "reason": res["reason"]}
    if name == "raw_value":
        pn = normalize_measurement(pv)
        rn = normalize_measurement(rv)
        if pn["status"] == "numeric" and rn["status"] == "numeric":
            res = numeric_equal(pn, rn, tolerance=numeric_tolerance)
            return {"equal": res["equal"], "reason": res["reason"]}
        return {"equal": _s(pv) == _s(rv) and pn["status"] == rn["status"],
                "reason": "non_numeric_exact_or_status_mismatch"}
    if name == "direction":
        ok = _s(pv).lower().replace("5′→3′", "5to3").replace("5'-3'", "5to3") == \
             _s(rv).lower().replace("5′→3′", "5to3").replace("5'-3'", "5to3")
        return {"equal": ok, "reason": "direction_equal" if ok else "direction_mismatch"}
    ok = _s(pv) == _s(rv)
    return {"equal": ok, "reason": "exact_equal" if ok else "exact_mismatch"}


def _prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    return {"tp": tp, "fp": fp, "fn": fn,
            "precision": round(tp / (tp + fp), 6) if tp + fp else "不可估计",
            "recall": round(tp / (tp + fn), 6) if tp + fn else "不可估计",
            "f1": round(2 * tp / (2 * tp + fp + fn), 6) if (2 * tp + fp + fn) else "不可估计"}


def evaluate_records(predictions: list[dict[str, Any]], references: list[dict[str, Any]],
                     *, match_result: dict[str, Any] | None = None,
                     reference_complete: bool = False,
                     numeric_tolerance: float = 0.0) -> dict[str, Any]:
    """完整科研记录评测；reference_complete 决定是否将未匹配预测计入 FP。"""
    match = match_result or match_records(predictions, references)
    field_results: dict[str, dict[str, Any]] = {}
    per_pair: list[dict[str, Any]] = []
    counts = {"sequence_record_ok": 0, "duplex_ok": 0, "experiment_measurement_ok": 0,
              "association_ok": 0, "complete_ok": 0, "paired": len(match["matched"])}
    field_checked = {name: 0 for name in COMPLETE_FIELDS}
    field_correct = {name: 0 for name in COMPLETE_FIELDS}
    field_status_dist = {name: {} for name in COMPLETE_FIELDS}

    for m in match["matched"]:
        p, r = m["prediction"], m["reference"]
        ps, rs = _statuses(p), _statuses(r)
        checks: dict[str, dict[str, Any]] = {}
        for name in COMPLETE_FIELDS:
            pv, pst = _field(p, name, ps)
            rv, rst = _field(r, name, rs)
            eq = _field_equal(name, pv, pst, rv, rst, numeric_tolerance=numeric_tolerance)
            checks[name] = {"pred_value": pv, "pred_status": pst,
                            "ref_value": rv, "ref_status": rst, **eq}
            field_status_dist[name][rst] = field_status_dist[name].get(rst, 0) + 1
            if rst in ("reported", "not_reported_in_source", "not_applicable", "ambiguous"):
                field_checked[name] += 1
                if eq["equal"]:
                    field_correct[name] += 1
        pair_ok = {
            "sequence_record": all(checks[n]["equal"] for n in SEQUENCE_FIELDS),
            "duplex_structure": all(checks[n]["equal"] for n in
                                    ("sense_sequence", "antisense_sequence", "sense_role",
                                     "antisense_role", "direction", "duplex_pair")),
            "experiment_measurement": all(checks[n]["equal"] for n in EXPERIMENT_FIELDS),
            "association": checks["association"]["equal"] and checks["field_evidence"]["equal"],
            "complete_scientific_record": all(checks[n]["equal"] for n in COMPLETE_FIELDS),
        }
        for k, ok in pair_ok.items():
            key = {"sequence_record": "sequence_record_ok", "duplex_structure": "duplex_ok",
                   "experiment_measurement": "experiment_measurement_ok",
                   "association": "association_ok",
                   "complete_scientific_record": "complete_ok"}[k]
            if ok:
                counts[key] += 1
        per_pair.append({"prediction_index": m["prediction_index"],
                         "reference_index": m["reference_index"],
                         "match_basis": m["match_basis"], "checks": checks, "results": pair_ok})
        for k, v in pair_ok.items():
            field_results.setdefault(k, {"correct": 0, "denominator": 0})
            field_results[k]["denominator"] += 1
            field_results[k]["correct"] += int(v)

    for name in COMPLETE_FIELDS:
        den = field_checked[name]
        field_results.setdefault("single_field", {})[name] = {
            "correct": field_correct[name], "denominator": den,
            "accuracy": round(field_correct[name] / den, 6) if den else "不可估计",
            "reference_status_distribution": field_status_dist[name],
        }

    paired = len(match["matched"])
    amb_pred = sum(1 for a in match["ambiguous"] if a["side"] == "prediction")
    amb_ref = sum(1 for a in match["ambiguous"] if a["side"] == "reference")
    fp_complete = (match["counts"]["unresolved_predictions"] + amb_pred) if reference_complete else 0
    fn_complete = (match["counts"]["unresolved_references"] + amb_ref
                   + sum(1 for p in per_pair if not p["results"]["complete_scientific_record"]))
    tp_complete = counts["complete_ok"]
    fp_verified = sum(1 for u in match["unresolved"] if u["side"] == "prediction"
                      and u["record"].get("verification_status") == "confirmed_error")
    return_counts = {}
    for label, ok_key in (("sequence_record", "sequence_record_ok"),
                          ("duplex_structure", "duplex_ok"),
                          ("experiment_measurement", "experiment_measurement_ok"),
                          ("association", "association_ok"),
                          ("complete_scientific_record", "complete_ok")):
        tp = counts[ok_key]
        fn = match["counts"]["unresolved_references"] + amb_ref + (paired - tp)
        fp = fp_complete if reference_complete else fp_verified
        return_counts[label] = {
            "strict_match_rate": round(tp / paired, 6) if paired else "不可估计",
            "strict_match_denominator": paired,
            "prf": _prf(tp, fp, fn),
            "reference_complete": reference_complete,
        }
    return_counts["single_field"] = field_results.pop("single_field", {})
    return_counts["field_level_results"] = field_results
    return_counts["numeric_tolerance"] = numeric_tolerance
    return_counts["per_pair"] = per_pair
    return_counts["protocol"] = RECORD_PROTOCOL
    return_counts["policy"] = "missing_never_filled_with_zero_or_unknown_as_correct"
    return return_counts
