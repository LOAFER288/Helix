"""BR-R1.5.3：字段级确定性与外部证据交叉验证（不自动修正、不强制互补）。

结构合法不代表原文正确；序列互补性仅作合理性辅助，不得将存在错配、悬垂端或特殊设计的
真实序列改成完全互补；两个 AI 的一致答案不能直接认定为真实答案。
"""

from __future__ import annotations

import re
from typing import Any

from nucleic.brr_gold_pipeline import FIELD_VERIFICATION_STATES
from nucleic.br_eval_normalize import normalize_concentration, normalize_time

VERIFICATION_PROTOCOL = "brr-field-verification-v0.8.2"
_LEGAL_BASES = set("ACGUTNacgun")
_IUPAC = set("ACGUTNRYKMSWBDHVrykmswbdhv")
_COMPLEMENT = str.maketrans("ACGUTNacgutn", "UGCAANugcaan")


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _norm_seq(v: Any) -> str:
    return re.sub(r"[\s\u00a0-]+", "", _s(v)).upper()


def verify_sequence_pair(sense: str, antisense: str, *, seq_id_no: str = "",
                         source_text: str = "", seq_listing_text: str = "") -> dict[str, Any]:
    """序列合法性、长度与有依据互补性辅助检查；不强制互补。"""
    a, b = _norm_seq(sense), _norm_seq(antisense)
    checks: dict[str, Any] = {}
    for name, seq in (("sense", a), ("antisense", b)):
        illegal = sorted(set(seq) - _IUPAC)
        checks[name] = {
            "length": len(seq), "legal_iupac": not illegal, "illegal_chars": illegal,
            "source_text_hit": bool(seq and source_text and seq in _norm_seq(source_text)),
            "seq_listing_hit": bool(seq and seq_listing_text and seq in _norm_seq(seq_listing_text)),
        }
    if a and b:
        rev_comp = b.translate(_COMPLEMENT)[::-1]
        matches = sum(1 for x, y in zip(a, rev_comp) if x == y) if len(a) == len(b) else 0
        checks["complementarity"] = {
            "advisory_only": True, "same_length": len(a) == len(b),
            "matched_positions": matches,
            "match_ratio": round(matches / max(len(a), len(b)), 6) if a and b else None,
            "note": "错配/悬垂端/特殊设计可能真实存在，绝不据此自动改写序列",
        }
    states = []
    for name in ("sense", "antisense"):
        c = checks[name]
        if c["illegal_chars"]:
            states.append("ambiguous")
        elif c["seq_listing_hit"] or c["source_text_hit"]:
            states.append("source_supported")
        elif c["legal_iupac"]:
            states.append("structurally_valid")
        else:
            states.append("unverified")
    state = "independently_verified" if all(s == "source_supported" for s in states) else \
            ("ambiguous" if "ambiguous" in states else
             ("source_supported" if "source_supported" in states else
              ("structurally_valid" if all(s == "structurally_valid" for s in states) else "unverified")))
    return {"field": "sequence", "verification_status": state, "checks": checks,
            "seq_id_no": _s(seq_id_no), "auto_corrected": False}


def verify_modification_entries(mods: list[dict[str, Any]], *, strand_length: int = 0,
                                source_text: str = "") -> dict[str, Any]:
    """修饰位置与链长度、坐标类型约定、原文记法支持性验证。"""
    issues = []
    supported = 0
    for m in mods:
        pos = _s(m.get("position"))
        ctype = _s(m.get("coordinate_type"))
        raw = _s(m.get("raw_notation"))
        if ctype == "nucleotide" and pos.isdigit() and strand_length and int(pos) > strand_length:
            issues.append(f"nucleotide position {pos} > strand length {strand_length}")
        if ctype == "internucleotide_linkage" and not pos.startswith("link:"):
            issues.append(f"linkage position not link:k-k+1: {pos}")
        if ctype == "unknown" or _s(m.get("parse_status")) == "unknown":
            issues.append("unknown modification (never inferred)")
        if raw and source_text and raw in source_text:
            supported += 1
    state = "source_supported" if supported and not issues else \
            ("ambiguous" if issues else ("structurally_valid" if mods else "unverified"))
    return {"field": "modification", "verification_status": state,
            "entries": len(mods), "source_supported_entries": supported, "issues": issues,
            "auto_corrected": False}


def verify_condition_and_measurement(condition: dict[str, Any], measurement: dict[str, Any],
                                     *, source_text: str = "") -> dict[str, Any]:
    """条件与测量单位合法性、指标隔离与原文支持性检查。"""
    conc = _s(condition.get("concentration_raw"))
    time = _s(condition.get("time_raw"))
    metric = _s(measurement.get("metric_type"))
    val = _s(measurement.get("raw_value"))
    unit = _s(measurement.get("raw_unit"))
    issues = []
    supported = sum(1 for v in (conc, time, val, metric) if v and source_text and v in source_text)
    conc_norm = normalize_concentration(conc) if conc else None
    time_norm = normalize_time(time) if time else None
    if conc_norm and conc_norm["status"] == "not_convertible":
        issues.append(f"concentration not convertible: {conc}")
    if time_norm and time_norm["status"] == "not_convertible":
        issues.append(f"time not convertible: {time}")
    if metric not in ("inhibition_pct", "remaining_expression_pct", "ic50_nM", "unknown_metric", ""):
        issues.append(f"unrecognized metric type: {metric}")
    if val and not re.fullmatch(r"[-+]?\d+(?:\.\d+)?(?:±\d+(?:\.\d+)?)?", val):
        issues.append(f"non-numeric measurement value: {val}")
    state = "source_supported" if supported >= 2 and not issues else \
            ("ambiguous" if issues else ("structurally_valid" if val else "unverified"))
    return {"field": "condition_measurement", "verification_status": state,
            "concentration_normalized": conc_norm,
            "time_normalized": time_norm,
            "metric_type": metric, "raw_value": val, "raw_unit": unit,
            "source_supported_values": supported, "issues": issues,
            "metric_isolation": "remaining_expression_pct_never_equated_to_inhibition_pct",
            "auto_corrected": False}


def cross_validate_fields(record: dict[str, Any], *, source_text: str = "",
                          seq_listing_text: str = "",
                          cm_sirnadb_reference: dict[str, Any] | None = None,
                          cross_table_refs: list[str] | None = None) -> dict[str, Any]:
    """字段级交叉验证；同源数据不重复计为独立证据，序列验证不自动验证修饰与测量。"""
    if record.get("synthetic_test_marker") or _s(record.get("publication")).startswith("SYNTHETIC_"):
        return {"protocol": VERIFICATION_PROTOCOL, "synthetic_test_only": True,
                "counted_as_real_verification": False, "fields": {}}
    seq = record.get("sequence") if isinstance(record.get("sequence"), dict) else {}
    sense = seq.get("sense") if isinstance(seq.get("sense"), dict) else {}
    anti = seq.get("antisense") if isinstance(seq.get("antisense"), dict) else {}
    sres = verify_sequence_pair(_s(sense.get("raw")), _s(anti.get("raw")),
                                seq_id_no=_s(record.get("seq_id_no")),
                                source_text=source_text, seq_listing_text=seq_listing_text)
    mres = verify_modification_entries(
        list(sense.get("modifications") or []) + list(anti.get("modifications") or [])
        + list(record.get("modifications") or []),
        strand_length=max(len(_norm_seq(sense.get("raw"))), len(_norm_seq(anti.get("raw")))),
        source_text=source_text)
    cres = verify_condition_and_measurement(record.get("experiment") or {},
                                            record.get("measurement") or {}, source_text=source_text)
    fields = {"sequence": sres, "modification": mres, "condition_measurement": cres}
    if cm_sirnadb_reference is not None:
        fields["public_db_b_reference"] = {
            "verification_status": "source_supported" if cm_sirnadb_reference else "unverified",
            "independent_evidence": False,
            "note": "CMsiRNAdb 属 B 级同源参考，不与原文证据重复计为独立验证，且不得回填自动提取结果",
        }
    if cross_table_refs is not None:
        fields["cross_table_reference"] = {
            "verification_status": "source_supported" if cross_table_refs else "unverified",
            "references": cross_table_refs,
        }
    states = [v["verification_status"] for v in fields.values()]
    overall = "independently_verified" if all(s == "independently_verified" for s in states) else \
              ("conflicting" if "conflicting" in states else
               ("source_supported" if all(s in ("source_supported", "independently_verified")
                                          for s in states) else
                ("ambiguous" if "ambiguous" in states else "unverified")))
    return {"protocol": VERIFICATION_PROTOCOL, "overall_status": overall,
            "verification_states_allowed": list(FIELD_VERIFICATION_STATES),
            "fields": fields, "ai_agreement_alone_never_sufficient": True,
            "auto_corrected": False}
