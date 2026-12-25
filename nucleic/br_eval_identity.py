"""BR-R0.1：独立记录身份与一对一匹配协议（确定性、不依赖待评价字段值）。

核心约束：
- 匹配只允许使用「身份证据」：公开号、独立人工标注 ID、化合物编号及作用域、
  SEQ ID、实验/测量编号、表格 ID + 行列坐标、原件证据位置；
- 严禁使用序列文本、修饰、测量值、细胞系、浓度、时间等待评价字段建立匹配；
- 一对一匹配；同一身份键出现多条记录时不猜测配对，显式标为 ambiguous；
- 无法建立可靠身份的记录标为 unresolved 并记录原因；
- 相似度仅可作为单独报告的辅助诊断，不参与主指标 TP/FP/FN。

协议版本：identity-v0.8.1
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

IDENTITY_PROTOCOL_VERSION = "identity-v0.8.1"

# 待评价字段：身份提取时禁止读取这些字段（防御性检查）
_EVALUATED_FIELDS = frozenset({
    "sequence", "sequences", "raw_sequence", "normalized_sequence", "sense", "antisense",
    "modification", "modifications", "raw_mod_notation", "raw_value", "numeric_value",
    "metric_type", "cell_line_raw", "cell_line_norm", "concentration_raw", "time_raw",
    "target_gene", "inhibition", "value", "unit",
})


def _str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _identity_from_evidence(rec: dict[str, Any]) -> tuple[Any, str] | None:
    """证据坐标身份：物理页 + 表格 ID + 行列坐标（不依赖字段值）。"""
    ev = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
    pub = _str(rec.get("publication") or (rec.get("metadata") or {}).get("publication_number"))
    page = _str(ev.get("physical_page") or rec.get("physical_page"))
    tid = _str(ev.get("table_id") or rec.get("table_id"))
    row = _str(ev.get("table_row") or rec.get("table_row"))
    col = _str(ev.get("table_col") or rec.get("table_col"))
    if pub and page and tid and row and col:
        return (pub, page, tid, row, col), "evidence_coordinate"
    key = _str(ev.get("evidence_key") or rec.get("evidence_key"))
    if pub and key and rec.get("evidence_key_is_shared"):
        return (pub, key), "evidence_key"
    return None


def _identity_tiers(rec: dict[str, Any]) -> list[tuple[Any, str]]:
    """按优先级返回可用身份键；键的所有组成部分均须独立于待评价字段。"""
    pub = _str(rec.get("publication") or (rec.get("metadata") or {}).get("publication_number"))
    if not pub:
        return []
    tiers: list[tuple[Any, str]] = []
    ann = _str(rec.get("annotation_id"))
    if ann:
        tiers.append(((pub, ann), "annotation_record_id"))
    ev_id = _identity_from_evidence(rec)
    if ev_id:
        tiers.append(ev_id)
    compound = _str(rec.get("compound_id"))
    scope = _str(rec.get("compound_scope")) or pub
    seq_id = _str(rec.get("seq_id_no"))
    slot = _str(rec.get("strand_slot"))
    granularity = _str(rec.get("identity_granularity")) or "record"
    exp_id = _str((rec.get("experiment") or {}).get("experiment_id") or rec.get("experiment_id"))
    meas_id = _str((rec.get("measurement") or {}).get("measurement_id") or rec.get("measurement_id"))
    if compound and exp_id and meas_id:
        tiers.append(((pub, scope, compound, seq_id, slot, exp_id, meas_id),
                      "compound_seq_experiment_measurement"))
    if compound and exp_id:
        tiers.append(((pub, scope, compound, seq_id, slot, exp_id), "compound_seq_experiment"))
    if compound and meas_id:
        tiers.append(((pub, scope, compound, seq_id, slot, meas_id), "compound_seq_measurement"))
    if compound and (seq_id or slot):
        tiers.append(((pub, scope, compound, seq_id, slot), "compound_seq_slot"))
    if compound and granularity == "record":
        tiers.append(((pub, scope, compound), "compound_scoped"))
    if exp_id and meas_id:
        tiers.append(((pub, exp_id, meas_id), "experiment_measurement"))
    return tiers


def extract_identity(rec: dict[str, Any]) -> dict[str, Any]:
    """返回记录身份摘要，供匹配与审计；不做任何字段值模糊匹配。"""
    tiers = _identity_tiers(rec)
    return {
        "publication": _str(rec.get("publication") or (rec.get("metadata") or {}).get("publication_number")),
        "record_id": _str(rec.get("record_id")),
        "annotation_id": _str(rec.get("annotation_id")),
        "compound_id": _str(rec.get("compound_id")),
        "compound_scope": _str(rec.get("compound_scope")),
        "seq_id_no": _str(rec.get("seq_id_no")),
        "strand_slot": _str(rec.get("strand_slot")),
        "identity_granularity": _str(rec.get("identity_granularity")) or "record",
        "experiment_id": _str((rec.get("experiment") or {}).get("experiment_id") or rec.get("experiment_id")),
        "measurement_id": _str((rec.get("measurement") or {}).get("measurement_id") or rec.get("measurement_id")),
        "evidence_locator": _identity_from_evidence(rec),
        "tiers": [{"key": list(key) if isinstance(key, tuple) else key, "basis": basis}
                  for key, basis in tiers],
    }


def _side_index(records: list[dict[str, Any]], side: str) -> list[dict[str, Any]]:
    out = []
    for idx, rec in enumerate(records or []):
        if not isinstance(rec, dict):
            continue
        item = dict(rec)
        item["__side__"] = side
        item["__index__"] = idx
        item["__identity_summary__"] = extract_identity(rec)
        item["__tiers__"] = _identity_tiers(rec)
        out.append(item)
    return out


def match_records(predictions: list[dict[str, Any]], references: list[dict[str, Any]],
                  *, protocol_version: str = IDENTITY_PROTOCOL_VERSION) -> dict[str, Any]:
    """按身份层级执行确定性一对一匹配，返回匹配对、未匹配与歧义明细。"""
    if protocol_version != IDENTITY_PROTOCOL_VERSION:
        raise ValueError(f"unsupported identity protocol: {protocol_version}")
    preds = _side_index(predictions, "prediction")
    refs = _side_index(references, "reference")
    remaining_p = list(preds)
    remaining_r = list(refs)
    matched: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    tier_trace: list[dict[str, Any]] = []

    for tier_no in range(6):
        groups: dict[Any, list[Any]] = defaultdict(lambda: [[], [], ""])
        for p in remaining_p:
            tiers = p["__tiers__"]
            if tier_no < len(tiers):
                key, basis = tiers[tier_no]
                groups[key][0].append(p)
                groups[key][2] = basis
        for r in remaining_r:
            tiers = r["__tiers__"]
            if tier_no < len(tiers):
                key, basis = tiers[tier_no]
                groups[key][1].append(r)
                groups[key][2] = basis
        tier_basis = ""
        for key, (ps, rs, basis) in groups.items():
            if not ps or not rs:
                continue
            tier_basis = basis
            if len(ps) == 1 and len(rs) == 1:
                pc, rc = ps[0], rs[0]
                conflict = False
                for field in ("compound_id", "annotation_id"):
                    pv, rv = _str(pc.get(field)), _str(rc.get(field))
                    if pv and rv and pv != rv:
                        conflict = True
                if conflict:
                    reason = "identity_conflict_same_evidence_coordinate"
                    for side, item in (("prediction", pc), ("reference", rc)):
                        ambiguous.append({"side": side, "index": item["__index__"], "record": item,
                                          "match_basis": tier_basis, "match_tier": tier_no,
                                          "reason": reason, "status": "ambiguous"})
                        (remaining_p if side == "prediction" else remaining_r).remove(item)
                    continue
                matched.append({
                    "prediction_index": ps[0]["__index__"],
                    "reference_index": rs[0]["__index__"],
                    "prediction": ps[0], "reference": rs[0],
                    "match_basis": tier_basis,
                    "match_tier": tier_no,
                    "identity_key": list(key) if isinstance(key, tuple) else key,
                    "status": "matched",
                })
                remaining_p.remove(ps[0])
                remaining_r.remove(rs[0])
            else:
                reason = f"duplicate_identity_{len(ps)}pred_{len(rs)}ref"
                for p in ps:
                    ambiguous.append({"side": "prediction", "index": p["__index__"],
                                      "record": p, "match_basis": tier_basis,
                                      "match_tier": tier_no, "reason": reason,
                                      "status": "ambiguous"})
                    remaining_p.remove(p)
                for r in rs:
                    ambiguous.append({"side": "reference", "index": r["__index__"],
                                      "record": r, "match_basis": tier_basis,
                                      "match_tier": tier_no, "reason": reason,
                                      "status": "ambiguous"})
                    remaining_r.remove(r)
        tier_trace.append({"tier": tier_no, "basis": tier_basis, "matched": len(matched),
                           "ambiguous": len(ambiguous)})

    unresolved = []
    for p in remaining_p:
        unresolved.append({"side": "prediction", "index": p["__index__"], "record": p,
                           "reason": "no_matching_reference_identity", "status": "unresolved"})
    for r in remaining_r:
        unresolved.append({"side": "reference", "index": r["__index__"], "record": r,
                           "reason": "no_matching_prediction_identity", "status": "unresolved"})
    matched.sort(key=lambda m: (m["prediction_index"], m["reference_index"]))
    return {
        "protocol_version": protocol_version,
        "matched": matched, "ambiguous": ambiguous, "unresolved": unresolved,
        "counts": {
            "predictions": len(preds), "references": len(refs),
            "matched": len(matched), "ambiguous": len(ambiguous),
            "unresolved_predictions": sum(1 for u in unresolved if u["side"] == "prediction"),
            "unresolved_references": sum(1 for u in unresolved if u["side"] == "reference"),
            "similarity_diagnostic_only": True,
        },
        "tier_trace": tier_trace,
    }


def assert_no_evaluated_fields_in_identity(rec: dict[str, Any]) -> None:
    """ defensive 校验：身份键字符串中不得出现待评价字段值。 """
    summary = extract_identity(rec)
    values = set()
    for key in ("sequence", "raw_sequence", "normalized_sequence", "raw_value",
                "cell_line_raw", "concentration_raw", "time_raw"):
        v = _str(rec.get(key))
        if v and len(v) >= 4:
            values.add(v)
    seq = rec.get("sequence") if isinstance(rec.get("sequence"), dict) else {}
    for k in ("sense", "antisense"):
        strand = seq.get(k) if isinstance(seq.get(k), dict) else {}
        for f in ("raw", "normalized", "sequence"):
            v = _str(strand.get(f))
            if v and len(v) >= 4:
                values.add(v)
    for tier in summary["tiers"]:
        blob = repr(tier["key"])
        for v in values:
            if v in blob:
                raise ValueError(f"identity key contains evaluated field value: {v!r}")
