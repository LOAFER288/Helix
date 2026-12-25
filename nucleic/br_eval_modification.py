"""BR-R0.4：化学修饰归属评测（记录身份 + 链身份 + 位置 + 修饰类型）。

位置编号约定（mod-pos-v0.8.1）：
- nucleotide：该链 5′→3′ 的核苷酸位置，整数 1..N；
- internucleotide_linkage：连接第 k 与 k+1 位核苷酸的键，统一编码为 link:k-k+1，
  绝不与核苷酸位置 k 混用；
- terminal：5prime / 3prime（不与内部位置混用）；
- conjugate：conjugate:<site>（如 conjugate:3prime）；
- abasic：abasic:<position>；
- unknown：unknown 或 raw:<原始记法>，仅作诊断，不自动推断为常见修饰。

评测单位不使用全局修饰集合，跨记录/跨链互换可被检出。
"""

from __future__ import annotations

from typing import Any

from nucleic.br_eval_identity import match_records

MODIFICATION_PROTOCOL = "mod-eval-v0.8.1"
CATEGORIES = ("nucleotide", "internucleotide_linkage", "terminal",
              "conjugate", "abasic", "unknown")


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _entry_key(rec: dict[str, Any], mod: dict[str, Any]) -> tuple[Any, ...]:
    ident = rec.get("__identity_summary__") or {}
    key = ident.get("tiers")
    ident_key = tuple(map(str, key[0]["key"])) if key else (ident.get("publication", ""),
                                                            ident.get("record_id", ""))
    return (ident_key, _s(mod.get("strand_id") or mod.get("strand_role")),
            _s(mod.get("coordinate_type") or "unknown"), _s(mod.get("position")),
            _s(mod.get("mod_type") or mod.get("standard_code") or mod.get("category") or ""))


def _mods(rec: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seq = rec.get("sequence") if isinstance(rec.get("sequence"), dict) else {}
    for strand_key, strand in (("sense", seq.get("sense")), ("antisense", seq.get("antisense"))):
        if isinstance(strand, dict):
            for m in strand.get("modifications") or []:
                if isinstance(m, dict):
                    d = dict(m)
                    d.setdefault("strand_id", strand_key)
                    d.setdefault("strand_role", strand.get("role") or strand_key)
                    out.append(d)
    for m in rec.get("modifications") or []:
        if isinstance(m, dict):
            out.append(dict(m))
    return out


def _prf_sets(p: set[Any], g: set[Any]) -> dict[str, Any]:
    tp, fp, fn = len(p & g), len(p - g), len(g - p)
    den = tp + fp
    rec = tp + fn
    return {"tp": tp, "fp": fp, "fn": fn,
            "precision": round(tp / den, 6) if den else "不可估计",
            "recall": round(tp / rec, 6) if rec else "不可估计",
            "f1": round(2 * tp / (2 * tp + fp + fn), 6) if (2 * tp + fp + fn) else "不可估计"}


def evaluate_modifications(predictions: list[dict[str, Any]], references: list[dict[str, Any]],
                           *, match_result: dict[str, Any] | None = None) -> dict[str, Any]:
    """按身份匹配结果评测修饰；未匹配/歧义记录不进入 TP，但报告在覆盖统计中。"""
    match = match_result or match_records(predictions, references)
    pred_mods = {i: _mods(m["prediction"]) for i, m in enumerate(match["matched"])}
    ref_mods = {i: _mods(m["reference"]) for i, m in enumerate(match["matched"])}
    pred_pairs = {i: {_entry_key(match["matched"][i]["prediction"], m): m
                      for m in ms} for i, ms in pred_mods.items()}
    ref_pairs = {i: {_entry_key(match["matched"][i]["reference"], m): m
                     for m in ms} for i, ms in ref_mods.items()}

    category_p, category_g, pos_p, pos_g, joint_p, joint_g = set(), set(), set(), set(), set(), set()
    for i in pred_pairs:
        for (ident, strand, ctype, pos, mtype), m in pred_pairs[i].items():
            if not pos and not mtype:
                continue
            cat = _s(m.get("category") or ctype)
            category_p.add((ident, strand, ctype, pos, cat))
            pos_p.add((ident, strand, ctype, pos))
            joint_p.add((ident, strand, ctype, pos, mtype))
    for i in ref_pairs:
        for (ident, strand, ctype, pos, mtype), m in ref_pairs[i].items():
            if not pos and not mtype:
                continue
            cat = _s(m.get("category") or ctype)
            category_g.add((ident, strand, ctype, pos, cat))
            pos_g.add((ident, strand, ctype, pos))
            joint_g.add((ident, strand, ctype, pos, mtype))

    single_ok = single_den = duplex_ok = duplex_den = 0
    for i in sorted(set(pred_pairs) | set(ref_pairs)):
        by_strand_p: dict[str, set[tuple[str, str, str]]] = {}
        by_strand_g: dict[str, set[tuple[str, str, str]]] = {}
        for (_, strand, ctype, pos, mtype) in pred_pairs.get(i, {}):
            by_strand_p.setdefault(strand, set()).add((ctype, pos, mtype))
        for (_, strand, ctype, pos, mtype) in ref_pairs.get(i, {}):
            by_strand_g.setdefault(strand, set()).add((ctype, pos, mtype))
        ref_meta = match["matched"][i]["reference"]
        mod_status = ref_meta.get("modification_status") or ""
        for strand, gp in by_strand_g.items():
            if mod_status == "not_reported":
                continue
            single_den += 1
            if by_strand_p.get(strand, set()) == gp:
                single_ok += 1
        if mod_status == "not_reported":
            continue
        strands = set(by_strand_g) | set(by_strand_p)
        if strands and all(s in by_strand_g for s in strands):
            duplex_den += 1
            if all(by_strand_p.get(s, set()) == by_strand_g[s] for s in strands):
                duplex_ok += 1

    all_pred_entries = [m for ms in pred_pairs.values() for m in ms.values()]
    unknown = sum(1 for m in all_pred_entries
                  if _s(m.get("coordinate_type") or m.get("category")) == "unknown"
                  or _s(m.get("parse_status")) == "unknown")
    unparseable = sum(1 for m in all_pred_entries
                      if _s(m.get("parse_status")) in ("unparseable", "failed")
                      or _s(m.get("coordinate_type")) == "unknown")
    total = len(all_pred_entries)
    return {
        "protocol": MODIFICATION_PROTOCOL,
        "unit": "record_identity + strand_id + coordinate_type + position + mod_type",
        "position_convention": "nucleotide:1..N(5to3); linkage:link:k-k+1; terminal:5prime/3prime; never conflated",
        "category_prf": _prf_sets(category_p, category_g),
        "position_prf": _prf_sets(pos_p, pos_g),
        "joint_prf": _prf_sets(joint_p, joint_g),
        "single_strand_full_pattern_match_rate": (round(single_ok / single_den, 6) if single_den else "不可估计"),
        "single_strand_denominator": single_den,
        "duplex_full_pattern_match_rate": (round(duplex_ok / duplex_den, 6) if duplex_den else "不可估计"),
        "duplex_denominator": duplex_den,
        "unknown_modification_ratio": (round(unknown / total, 6) if total else "不可估计"),
        "unparseable_modification_ratio": (round(unparseable / total, 6) if total else "不可估计"),
        "matched_records": len(pred_pairs),
        "unmatched_prediction_modifications": sum(len(_mods(u["record"]))
                                                  for u in match["unresolved"] if u["side"] == "prediction")
                                              + sum(len(_mods(a["record"]))
                                                    for a in match["ambiguous"] if a["side"] == "prediction"),
        "policy": "never_infer_unknown_modifications",
    }
