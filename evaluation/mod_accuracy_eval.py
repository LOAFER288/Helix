"""独立的修饰类别与位置准确性评测（不是碱基还原率）。

以官方 CMsiRNAdb `Modification_Types_*` 列为逐位置参考：
- 将官方描述映射为糖环/端基类别集合（2OMe / 2F / MOE / LNA / GNA / DNA / ABASIC / conjugate / VP / cPrp / 5P）
- 将 Helix 解析器在 nucleotide_position 坐标上的注释映射到同一类别集合
- 逐（位置, 类别）计算 precision / recall / F1，并统计整条链逐位类别完全一致的 exact match 比例
- 磷酸硫代（PS）属于核苷酸间连接，单独按链统计数量与位置（不计入糖环位置准确率）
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


def official_sugar_cats(desc: str) -> set[str]:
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
    if "vinyl phosphonate" in s or "vinylphosphonate" in s:
        cats.add("VP")
    if "cyclopropyl" in s:
        cats.add("cPrp")
    if "abasic" in s:
        cats.add("ABASIC")
    if "galactosamine" in s or "galnac" in s or "triantennary" in s or "cholesterol" in s or "ligand" in s:
        cats.add("conjugate")
    if "5'-phosphate" in s or "phosphate ribose" in s:
        cats.add("5P")
    if "2'-deoxy" in s and "2'-deoxy-2'-fluoro" not in s:
        cats.add("DNA")
    if "deoxyribose" in s:
        cats.add("DNA")
    return cats


def helix_sugar_cats(annotations: list[dict[str, Any]]) -> dict[int, set[str]]:
    by_pos: dict[int, set[str]] = collections.defaultdict(set)
    for a in annotations:
        if a.get("coordinate_type") != "nucleotide_position":
            continue
        code = str(a.get("standard_code") or "").upper()
        cat = str(a.get("category") or "")
        pos = a.get("position")
        if not isinstance(pos, int):
            continue
        s = set()
        if "2OME" in code:
            s.add("2OMe")
        if "2F" in code and "2F4S" not in code:
            s.add("2F")
        if "2MOE" in code or "MOE" in code:
            s.add("MOE")
        if "LNA" in code:
            s.add("LNA")
        if "GNA" in code:
            s.add("GNA")
        if "INV_ABASIC" in code or "ABASIC" in code:
            s.add("ABASIC")
        if "GALNAC" in code or "TARGETING" in code or cat == "conjugate":
            s.add("conjugate")
        if code == "VP" or "VINYL" in code:
            s.add("VP")
        if "CPRP" in code or "CYCLOPROPYL" in code:
            s.add("cPrp")
        if "5P" in code:
            s.add("5P")
        if code.startswith("DNA") or code.startswith("INV_D") or "TNA" in code:
            s.add("DNA")
        by_pos[pos] |= s
    return dict(by_pos)


def evaluate(tsv_path: str | Path = TSV) -> dict[str, Any]:
    parser = ModificationParser()
    tp = fp = fn = 0
    total_positions = 0
    exact = 0
    strands = 0
    category_stats: dict[str, dict[str, int]] = collections.defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0})
    ps_total = ps_match = 0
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
                res = parser.parse_notation(nt, seq)
                predicted = helix_sugar_cats(res["annotations"])
                pred_ps = sum(1 for a in res["annotations"]
                              if a.get("coordinate_type") == "inter_nucleotide"
                              or "PS" == str(a.get("standard_code") or "").upper())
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
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    per_cat = {}
    for cat, st in sorted(category_stats.items()):
        p = st["tp"] / (st["tp"] + st["fp"]) if st["tp"] + st["fp"] else 0.0
        r = st["tp"] / (st["tp"] + st["fn"]) if st["tp"] + st["fn"] else 0.0
        per_cat[cat] = {"precision": round(p, 4), "recall": round(r, 4), "tp": st["tp"], "fp": st["fp"], "fn": st["fn"]}
    return {
        "strands": strands,
        "positions_compared": total_positions,
        "category_position_tp": tp, "fp": fp, "fn": fn,
        "precision": round(precision, 4), "recall": round(recall, 4), "f1": round(f1, 4),
        "exact_chain_match": exact, "exact_chain_rate": round(exact / strands, 4) if strands else 0.0,
        "ps_count_match_rate": round(ps_match / strands, 4) if strands else 0.0,
        "per_category": per_cat,
        "note": "本指标衡量修饰类别与位置准确性，不能与碱基还原率混称为同一指标",
    }


if __name__ == "__main__":
    out = evaluate()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    dest = ROOT.parent / "output" / "milestone-b-runtime" / "mod_accuracy_eval.json"
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
