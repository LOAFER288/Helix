"""独立的修饰类别与位置准确性评测（不是碱基还原率）。

按坐标作用域分开统计，不把不同化学层级混为一谈：
1. nucleotide_position：核苷酸位置的糖环/碱基修饰（2OMe/2F/MOE/LNA/GNA/DNA/ABASIC 等）
2. inter_nucleotide：核苷酸间骨架修饰（PS 硫代磷酸酯）
3. terminal：末端修饰（5P/VP/cPrp/inverted）
4. conjugate：偶联基团（GalNAc/配体/胆固醇）

分别报告修饰类别准确率、修饰位置准确率和整链完全一致率。
分母保持全部可评测链不变，不删除困难样本。
"""
from __future__ import annotations

import collections
import csv
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from nucleic.modifications import ModificationParser  # noqa: E402

TSV = ROOT.parent / "output" / "milestone-b-research" / "CMsiRNA_data_update.tsv"
SCOPES = ("nucleotide", "inter_nucleotide", "terminal", "conjugate")


def official_sugar_cats(desc: str) -> set[str]:
    """兼容旧接口：仅返回核苷酸位置糖环/碱基类别。"""
    s = desc.lower()
    if s.strip() in ("a", "c", "g", "u", "t"):
        return set()
    cats: set[str] = set()
    if "2'-o-methyl" in s:
        cats.add("2OMe")
    if "2'-fluoro" in s:
        cats.add("2F")
    if "methoxyethyl" in s:
        cats.add("MOE")
    if "locked nucleic acid" in s:
        cats.add("LNA")
    if "glycol nucleic acid" in s:
        cats.add("GNA")
    if "abasic" in s:
        cats.add("ABASIC")
    if "2'-deoxy" in s and "2'-deoxy-2'-fluoro" not in s:
        cats.add("DNA")
    if "deoxyribose" in s:
        cats.add("DNA")
    return cats


def official_scope_cats(desc: str) -> tuple[str, set[str]]:
    s = desc.lower()
    if "phosphorothioate" in s or "thiophosphate" in s:
        return "inter_nucleotide", {"PS"}
    if ("vinyl phosphonate" in s or "vinylphosphonate" in s or "cyclopropyl" in s
            or "5'-phosphate" in s or "phosphate ribose" in s or "inverted" in s):
        cats = set()
        if "vinyl phosphonate" in s or "vinylphosphonate" in s:
            cats.add("VP")
        if "cyclopropyl" in s:
            cats.add("cPrp")
        if "5'-phosphate" in s or "phosphate ribose" in s:
            cats.add("5P")
        if "inverted" in s:
            cats.add("INV")
        return "terminal", cats
    if ("galactosamine" in s or "galnac" in s or "triantennary" in s
            or "cholesterol" in s or "ligand" in s):
        return "conjugate", {"conjugate"}
    return "nucleotide", official_sugar_cats(s)


def helix_sugar_cats(annotations: list[dict[str, Any]]) -> dict[int, set[str]]:
    """兼容旧接口：仅核苷酸位置坐标上的类别。"""
    return helix_scope_maps(annotations)["nucleotide"]


def helix_scope_maps(annotations: list[dict[str, Any]]) -> dict[str, dict[int, set[str]]]:
    maps: dict[str, dict[int, set[str]]] = {s: collections.defaultdict(set) for s in SCOPES}
    for a in annotations:
        code = str(a.get("standard_code") or "").upper()
        cat = str(a.get("category") or "")
        coord = str(a.get("coordinate_type") or "")
        pos = a.get("position")
        if not isinstance(pos, int):
            continue
        if coord == "inter_nucleotide" or code == "PS":
            maps["inter_nucleotide"][pos].add("PS")
            continue
        if cat == "conjugate" or "GALNAC" in code or "TARGETING" in code or "HMP" in code:
            maps["conjugate"][pos].add("conjugate")
            continue
        if cat == "terminal" or code in ("VP", "5P_RIBOSE") or "CPRP" in code or "INV_D" in code:
            tok = "VP" if code == "VP" or "VINYL" in code else (
                "5P" if code == "5P_RIBOSE" else ("cPrp" if "CPRP" in code else "INV"))
            maps["terminal"][pos].add(tok)
            continue
        base_cats: set[str] = set()
        if "2OME" in code:
            base_cats.add("2OMe")
        if "2F" in code and "2F4S" not in code:
            base_cats.add("2F")
        if "2MOE" in code or "MOE" in code:
            base_cats.add("MOE")
        if "LNA" in code:
            base_cats.add("LNA")
        if "GNA" in code:
            base_cats.add("GNA")
        if "ABASIC" in code:
            base_cats.add("ABASIC")
        if code.startswith("DNA") or "TNA" in code:
            base_cats.add("DNA")
        if base_cats:
            maps["nucleotide"][pos] |= base_cats
    return {k: dict(v) for k, v in maps.items()}


def evaluate(tsv_path: str | Path = TSV) -> dict[str, Any]:
    parser = ModificationParser()
    tp = fp = fn = 0
    total_positions = exact = strands = 0
    category_stats: dict[str, dict[str, int]] = collections.defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0})
    ps_total = ps_match = 0
    per_scope_stats = {s: {"tp": 0, "fp": 0, "fn": 0, "positions": 0, "exact_positions": 0,
                           "category_exact_chains": 0, "chain_exact": 0}
                       for s in SCOPES}
    chain_all_exact = chain_category_exact = 0
    with open(tsv_path, encoding="utf-8") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            for nk, sk, tk in (
                ("Modifications_AntiSense_strand", "Antisense_seqence", "Modification_Types_Antisense_strand"),
                ("Modifications_sense_strand", "Sense_seqence", "Modification_Types_Sense_strand")):
                nt = (row.get(nk) or "").strip()
                seq = "".join((row.get(sk) or "").split()).upper()
                types = (row.get(tk) or "").strip()
                if not nt or not seq:
                    continue
                official: dict[int, set[str]] = collections.defaultdict(set)
                official_ps = 0
                scope_off = {s: collections.defaultdict(set) for s in SCOPES}
                for part in [p.strip() for p in types.split("||") if p.strip()]:
                    if "*" in part:
                        num, desc = part.split("*", 1)
                        try:
                            pos = int(num.strip())
                        except ValueError:
                            continue
                        cats = official_sugar_cats(desc)
                        if cats:
                            official[pos] |= cats
                        if "phosphorothioate" in desc.lower():
                            official_ps += 1
                        sc, sc_cats = official_scope_cats(desc)
                        if sc_cats:
                            scope_off[sc][pos] |= sc_cats
                res = parser.parse_notation(nt, seq)
                predicted = helix_sugar_cats(res["annotations"])
                pred_ps = sum(1 for a in res["annotations"]
                              if a.get("coordinate_type") == "inter_nucleotide"
                              or "PS" == str(a.get("standard_code") or "").upper())
                scope_pred = helix_scope_maps(res["annotations"])
                strands += 1
                positions = set(official) | set(predicted)
                total_positions += len(positions)
                strand_exact = True
                for pos in positions:
                    exp = official.get(pos, set())
                    got = predicted.get(pos, set())
                    if exp != got:
                        strand_exact = False
                    for c in exp & got:
                        tp += 1
                        category_stats[c]["tp"] += 1
                    for c in got - exp:
                        fp += 1
                        category_stats[c]["fp"] += 1
                    for c in exp - got:
                        fn += 1
                        category_stats[c]["fn"] += 1
                if strand_exact:
                    exact += 1
                ps_total += 1
                if pred_ps == official_ps:
                    ps_match += 1
                chains_all = chains_cat = True
                for sc in SCOPES:
                    off_map = {k: set(v) for k, v in scope_off[sc].items()}
                    pred_map = scope_pred[sc]
                    keys = set(off_map) | set(pred_map)
                    st = per_scope_stats[sc]
                    cat_off = set().union(*off_map.values()) if off_map else set()
                    cat_pred = set().union(*pred_map.values()) if pred_map else set()
                    if cat_off != cat_pred:
                        chains_cat = False
                    else:
                        st["category_exact_chains"] += 1
                    scope_exact = True
                    for pos in keys:
                        a, b = off_map.get(pos, set()), pred_map.get(pos, set())
                        st["positions"] += 1
                        st["tp"] += len(a & b)
                        st["fp"] += len(b - a)
                        st["fn"] += len(a - b)
                        if a != b:
                            scope_exact = False
                            chains_all = False
                        else:
                            st["exact_positions"] += 1
                    if scope_exact:
                        st["chain_exact"] += 1
                if chains_all:
                    chain_all_exact += 1
                if chains_cat:
                    chain_category_exact += 1
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    per_cat = {}
    for cat, st in sorted(category_stats.items()):
        p = st["tp"] / (st["tp"] + st["fp"]) if st["tp"] + st["fp"] else 0.0
        r = st["tp"] / (st["tp"] + st["fn"]) if st["tp"] + st["fn"] else 0.0
        per_cat[cat] = {"precision": round(p, 4), "recall": round(r, 4),
                        "tp": st["tp"], "fp": st["fp"], "fn": st["fn"]}
    scopes = {}
    for sc, st in per_scope_stats.items():
        p = st["tp"] / (st["tp"] + st["fp"]) if st["tp"] + st["fp"] else 0.0
        r = st["tp"] / (st["tp"] + st["fn"]) if st["tp"] + st["fn"] else 0.0
        scopes[sc] = {
            "position_level_precision": round(p, 4), "position_level_recall": round(r, 4),
            "position_level_f1": round(2 * p * r / (p + r), 4) if p + r else 0.0,
            "position_exact_rate": round(st["exact_positions"] / st["positions"], 4) if st["positions"] else 1.0,
            "category_chain_exact_rate": round(st["category_exact_chains"] / strands, 4) if strands else 0.0,
            "positions_compared": st["positions"],
        }
    return {
        "strands": strands,
        "positions_compared": total_positions,
        "category_position_tp": tp, "fp": fp, "fn": fn,
        "precision": round(precision, 4), "recall": round(recall, 4), "f1": round(f1, 4),
        "exact_chain_match": exact, "exact_chain_rate": round(exact / strands, 4) if strands else 0.0,
        "ps_count_match_rate": round(ps_match / strands, 4) if strands else 0.0,
        "per_category": per_cat,
        "by_coordinate_scope": scopes,
        "category_accuracy_chain_rate": round(chain_category_exact / strands, 4) if strands else 0.0,
        "position_accuracy_chain_rate": round(chain_all_exact / strands, 4) if strands else 0.0,
        "whole_chain_exact_rate": round(chain_all_exact / strands, 4) if strands else 0.0,
        "note": "修饰类别/位置准确率与碱基还原率不是同一指标；按核苷酸/骨架/末端/偶联四个作用域分开报告",
    }


if __name__ == "__main__":
    out = evaluate()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    dest = ROOT.parent / "output" / "milestone-b-runtime" / "mod_accuracy_eval.json"
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
