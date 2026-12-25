"""BR-R1.5.4：独立参考与 Helix 预测的差异分析及人工仲裁队列（确定性，不自动裁定）。

差异不等于 Helix 错误，也可能是独立 AI 标注错误；所有高风险或程序无法验证的冲突
保留双方原始结果、原件证据、风险等级与人工仲裁字段，供负责人裁决。
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from nucleic.br_eval_identity import match_records
from nucleic.br_eval_modification import _entry_key, _mods
from nucleic.br_eval_record import _field, _statuses

DIFF_TYPES = (
    "sequence_exact_match", "single_base_substitution", "base_insertion_or_deletion",
    "strand_role_conflict", "strand_direction_conflict",
    "modification_type_conflict", "modification_position_conflict",
    "compound_id_conflict", "experiment_condition_conflict",
    "measurement_value_conflict", "measurement_unit_conflict", "metric_type_conflict",
    "cross_table_relation_conflict", "helix_missed_candidate",
    "independent_annotation_missed_candidate", "source_ambiguity", "insufficient_evidence",
)
HIGH_RISK = frozenset({
    "single_base_substitution", "base_insertion_or_deletion", "strand_role_conflict",
    "strand_direction_conflict", "measurement_value_conflict", "measurement_unit_conflict",
    "metric_type_conflict", "compound_id_conflict", "cross_table_relation_conflict",
    "modification_position_conflict",
})
ARBITRATION_PROTOCOL = "brr-diff-arbitration-v0.8.2"


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _norm_seq(v: Any) -> str:
    import re
    return re.sub(r"[\s\u00a0]+", "", _s(v)).upper()


def _seq_diff(ref: str, pred: str) -> str | None:
    a, b = _norm_seq(ref), _norm_seq(pred)
    if not a or a == b:
        return None
    if len(a) == len(b):
        diff = sum(1 for x, y in zip(a, b) if x != y)
        if diff == 1:
            return "single_base_substitution"
    return "base_insertion_or_deletion"


def _item(diff_type: str, *, pub: str, record_id: str, field: str,
          prediction: Any, reference: Any, evidence: Any,
          status: str = "open", arbitration: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "diff_type": diff_type,
        "risk_level": "high" if diff_type in HIGH_RISK else
                      ("medium" if diff_type.startswith("modification") or diff_type == "experiment_condition_conflict"
                       else "low"),
        "publication": pub, "record_id": record_id, "field": field,
        "prediction_raw": prediction, "reference_raw": reference,
        "evidence": evidence, "status": status,
        "arbitration": arbitration or {"arbitrator": "", "date": "", "decision": "", "basis": ""},
        "policy": "difference_does_not_automatically_mean_helix_error",
    }


def analyze_differences(extraction: dict[str, Any], reference: dict[str, Any]) -> dict[str, Any]:
    """生成差异明细与人工仲裁队列。"""
    pub = _s(extraction.get("publication") or reference.get("publication"))
    preds = [dict(r) for r in (extraction.get("records") or []) if isinstance(r, dict)]
    refs = [dict(r) for r in (reference.get("records") or []) if isinstance(r, dict)]
    for i, r in enumerate(preds):
        r.setdefault("publication", pub)
        r["__index__"] = i
    for i, r in enumerate(refs):
        r.setdefault("publication", pub)
        r["__index__"] = i
    match = match_records(preds, refs)
    items: list[dict[str, Any]] = []
    for m in match["matched"]:
        p, r = m["prediction"], m["reference"]
        rid = _s(r.get("annotation_id") or r.get("record_id"))
        ev = r.get("evidence") or p.get("evidence") or {}
        ps, rs = _statuses(p), _statuses(r)
        seq = p.get("sequence") if isinstance(p.get("sequence"), dict) else {}
        rseq = r.get("sequence") if isinstance(r.get("sequence"), dict) else {}
        for key in ("sense", "antisense"):
            a = seq.get(key) if isinstance(seq.get(key), dict) else {}
            b = rseq.get(key) if isinstance(rseq.get(key), dict) else {}
            d = _seq_diff(b.get("raw") or b.get("normalized"), a.get("raw") or a.get("normalized"))
            if d:
                items.append(_item(d, pub=pub, record_id=rid, field=f"{key}_sequence",
                                   prediction=a.get("raw"), reference=b.get("raw"), evidence=ev))
            if _s(a.get("role")) and _s(b.get("role")) and _s(a.get("role")) != _s(b.get("role")):
                items.append(_item("strand_role_conflict", pub=pub, record_id=rid,
                                   field=f"{key}_role", prediction=a.get("role"),
                                   reference=b.get("role"), evidence=ev))
            if _s(a.get("direction")) and _s(b.get("direction")) and _s(a.get("direction")) != _s(b.get("direction")):
                items.append(_item("strand_direction_conflict", pub=pub, record_id=rid,
                                   field=f"{key}_direction", prediction=a.get("direction"),
                                   reference=b.get("direction"), evidence=ev))
        pm = {(x[1], x[2], x[3], x[4]): x for x in
              (_entry_key(p, mod) for mod in _mods(p))}
        rm = {(x[1], x[2], x[3], x[4]): x for x in
              (_entry_key(r, mod) for mod in _mods(r))}
        for k in sorted(set(pm) | set(rm)):
            if k not in pm:
                items.append(_item("modification_position_conflict", pub=pub, record_id=rid,
                                   field="modification", prediction="", reference=k, evidence=ev))
            elif k not in rm:
                items.append(_item("modification_position_conflict", pub=pub, record_id=rid,
                                   field="modification", prediction=k, reference="", evidence=ev))
        pmods = {(_s(x.get("strand_id")), _s(x.get("position"))): _s(x.get("mod_type")) for x in _mods(p)}
        rmods = {(_s(x.get("strand_id")), _s(x.get("position"))): _s(x.get("mod_type")) for x in _mods(r)}
        for k in sorted(set(pmods) & set(rmods)):
            if pmods[k] != rmods[k]:
                items.append(_item("modification_type_conflict", pub=pub, record_id=rid,
                                   field=f"modification:{k[0]}:{k[1]}", prediction=pmods[k],
                                   reference=rmods[k], evidence=ev))
        pv, pst = _field(p, "compound_id", ps)
        rv, rst = _field(r, "compound_id", rs)
        if pv != rv:
            items.append(_item("compound_id_conflict", pub=pub, record_id=rid, field="compound_id",
                               prediction=pv, reference=rv, evidence=ev))
        for name, dtype in (("cell_line_raw", "experiment_condition_conflict"),
                            ("concentration_raw", "experiment_condition_conflict"),
                            ("time_raw", "experiment_condition_conflict"),
                            ("raw_value", "measurement_value_conflict"),
                            ("raw_unit", "measurement_unit_conflict"),
                            ("metric_type", "metric_type_conflict")):
            a, ast = _field(p, name, ps)
            b, bst = _field(r, name, rs)
            if bst == "reported" and a != b:
                items.append(_item(dtype, pub=pub, record_id=rid, field=name,
                                   prediction=a, reference=b, evidence=ev))
            elif bst == "ambiguous":
                items.append(_item("source_ambiguity", pub=pub, record_id=rid, field=name,
                                   prediction=a, reference="ambiguous", evidence=ev))
            elif bst == "not_reported_in_source" and ast == "reported":
                items.append(_item("insufficient_evidence", pub=pub, record_id=rid, field=name,
                                   prediction=a, reference="not_reported_in_source", evidence=ev))
        if rs.get("field_evidence") == "ambiguous" or any(
                _s(v.get("字段状态")) == "ambiguous" for v in reference.get("ambiguities") or []):
            items.append(_item("source_ambiguity", pub=pub, record_id=rid, field="source",
                               prediction="", reference="ambiguous", evidence=ev))
    for u in match["unresolved"]:
        if u["side"] == "prediction":
            items.append(_item("helix_missed_candidate", pub=pub,
                               record_id=_s(u["record"].get("annotation_id") or u["record"].get("record_id")),
                               field="record", prediction=u["record"], reference="", evidence=u["record"].get("evidence")))
        else:
            items.append(_item("independent_annotation_missed_candidate", pub=pub,
                               record_id=_s(u["record"].get("annotation_id") or u["record"].get("record_id")),
                               field="record", prediction="", reference=u["record"], evidence=u["record"].get("evidence")))
    pred_rel = {(_s(x.get("sequence") or x.get("strand_id")), _s(x.get("experiment_id")))
                for x in extraction.get("relations") or []}
    ref_rel = {(_s(x.get("sequence") or x.get("strand_id")), _s(x.get("experiment_id")))
               for x in reference.get("relations") or []}
    for k in sorted((pred_rel | ref_rel) - (pred_rel & ref_rel)):
        items.append(_item("cross_table_relation_conflict", pub=pub, record_id="|".join(k),
                           field="cross_table_relation", prediction=(k in pred_rel),
                           reference=(k in ref_rel), evidence={}))
    return {
        "protocol": ARBITRATION_PROTOCOL, "publication": pub,
        "items": items, "summary": {
            "total": len(items),
            "by_type": dict(Counter(i["diff_type"] for i in items)),
            "by_risk": dict(Counter(i["risk_level"] for i in items)),
            "arbitrated": sum(1 for i in items if i["status"] == "arbitrated"),
        },
        "queue_for_human": [i for i in items if i["risk_level"] == "high" or i["diff_type"] == "source_ambiguity"],
    }


def export_arbitration_queue(result: dict[str, Any], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return p
