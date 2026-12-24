"""确定性碱基还原评测：分别报告原始逐字匹配、规范化匹配与碱基错误率。

规范化仅限官方字段有明确依据的规则（见 normalize_official_sequence）：
- 去除序列列末尾字面结构注解（(INVAB)/invAb 对应的末尾 AB）；
- 记法含 Ab 时把官方序列列字面 "AB" 映射为单个无碱基残基占位符 X（≠ 普通 A）。
禁止 T/U 互换、末端 TT/UU 省略等掩盖真实末端碱基/糖环差异的放宽规则。
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from nucleic.modifications import ModificationParser, normalize_official_sequence  # noqa: E402

TSV = ROOT.parent / "output" / "milestone-b-research" / "CMsiRNA_data_update.tsv"


def edit_distance(a: str, b: str, cap: int = 100) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
        if min(cur) > cap:
            return cap + 1
    return prev[-1]


def evaluate(tsv_path: str | Path = TSV) -> dict[str, Any]:
    parser = ModificationParser()
    total = raw_exact = norm_exact = 0
    raw_errors = norm_errors = 0
    raw_bases = norm_bases = 0
    unmatched = 0
    unmatched_errors = unmatched_bases = 0
    norm_breakdown = {"terminal_structural_annotation": 0, "abasic_placeholder_X": 0}
    examples: list[dict[str, Any]] = []
    with open(tsv_path, encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            for nk, sk in (("Modifications_AntiSense_strand", "Antisense_seqence"),
                           ("Modifications_sense_strand", "Sense_seqence")):
                nt = (r.get(nk) or "").strip()
                raw_seq = "".join((r.get(sk) or "").split()).upper()
                if not nt or not raw_seq:
                    continue
                total += 1
                got = parser.parse_notation(nt)["plain_bases"]
                norm_seq = normalize_official_sequence(raw_seq, notation=nt)
                d_raw = edit_distance(got, raw_seq)
                d_norm = edit_distance(got, norm_seq)
                raw_errors += d_raw
                norm_errors += d_norm
                raw_bases += max(len(got), len(raw_seq))
                norm_bases += max(len(got), len(norm_seq))
                if got == raw_seq:
                    raw_exact += 1
                    norm_exact += 1
                elif got == norm_seq:
                    norm_exact += 1
                    if raw_seq != norm_seq:
                        norm_breakdown["abasic_placeholder_X" if "X" in norm_seq else
                                       "terminal_structural_annotation"] += 1
                else:
                    unmatched += 1
                    unmatched_errors += d_norm
                    unmatched_bases += max(len(got), len(norm_seq))
                    if len(examples) < 20:
                        examples.append({"id": r.get("ID"), "patent": r.get("patent_ID"),
                                         "notation": nt[:120], "got": got[:60],
                                         "raw_seq": raw_seq[:60], "norm_seq": norm_seq[:60],
                                         "edit_distance": d_norm})
    return {
        "strands": total,
        "raw_exact_match": raw_exact,
        "raw_exact_match_rate": round(raw_exact / total, 4) if total else 0.0,
        "documented_normalized_match": norm_exact,
        "documented_normalized_match_rate": round(norm_exact / total, 4) if total else 0.0,
        "normalization_gains": norm_breakdown,
        "base_error_rate_raw": round(raw_errors / raw_bases, 6) if raw_bases else 0.0,
        "base_error_rate_normalized": round(norm_errors / norm_bases, 6) if norm_bases else 0.0,
        "base_error_rate_on_unmatched": round(unmatched_errors / unmatched_bases, 6) if unmatched_bases else None,
        "unmatched_strands": unmatched,
        "total_base_errors_normalized": norm_errors,
        "total_bases_compared_normalized": norm_bases,
        "unmatched_examples": examples,
        "normalization_rules": [
            "strip terminal structural annotation (INVAB/INVD*) and trailing AB only when notation has invAb",
            "map literal AB placeholder to distinct abasic symbol X only when notation has Ab",
            "NO T/U synonym, NO terminal TT/UU omission, NO base deletion",
        ],
        "baseline_83_33_percent": 0.8333,
        "note": "本指标为碱基还原率（逐字符），不是化学修饰类别/位置准确率；阈值95%为研发目标，未通过放宽口径达成",
    }


if __name__ == "__main__":
    out = evaluate()
    print(json.dumps({k: v for k, v in out.items() if k != "unmatched_examples"},
                     ensure_ascii=False, indent=1))
    dest = ROOT.parent / "output" / "milestone-b-runtime" / "base_recovery_eval.json"
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
