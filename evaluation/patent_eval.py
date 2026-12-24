"""B7/16：真实专利提取专项评测。

区分四类结果：
1. 人工夹具测试（deterministic fixtures）
2. 真实专利开发集测试（CN107365771B + 4 份 WO 试点）
3. 独立人工核对结果（本阶段为 0，绝不宣称独立人工金标准）
4. 未验证能力（OCR 表格、扫描件实验数据、真实 LLM 语义提取、CMsiRNAdb 完整格式逐字段兼容）
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nucleic.db import integrity_check, json_dump
from nucleic.extraction import extract_patent, persist_candidates
from nucleic.modifications import ModificationParser
from nucleic.profiles import make_profile
from nucleic.sequence import reverse_complement_edit_distance
from nucleic.store import Store

GOLD_PATH = Path(__file__).resolve().parent / "patent_gold.json"
PILOT_ROOT = Path("E:/云端RAG智能体系统/output/milestone-b-pilot")


def _prf(tp: int, fp: int, fn: int) -> dict[str, float]:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4),
            "f1": round(2 * p * r / (p + r), 4) if p + r else 0.0}


def evaluate_gold(gold: dict, bundle: dict) -> dict:
    """在真实专利开发集上逐项与候选金标准核对。"""
    gold_by_seq = {g["seq_id_no"]: g for g in gold["sequences"]}
    pred_by_seq: dict[int, dict] = {}
    aux_duplicates = 0
    for s in bundle["sequences"]:
        sid = s.get("seq_id_no")
        if sid is None:
            continue
        if sid in pred_by_seq:
            aux_duplicates += 1
            continue  # 优先采用 PDF 原生文本层候选，辅助文本层重复项单独计数
        pred_by_seq[sid] = s
    tp = fp = fn = base_errors = 0
    base_total = sum(len(g["sequence"]) for g in gold["sequences"])
    exact_details = []
    for sid, g in gold_by_seq.items():
        p = pred_by_seq.get(sid)
        if p and (p["normalized_sequence"] or "").upper() == g["sequence"].upper():
            tp += 1
            exact_details.append({"seq_id_no": sid, "match": True, "page": p.get("physical_page")})
        else:
            fn += 1
            if p:
                fp += 1
                a = g["sequence"].upper()
                b = (p["normalized_sequence"] or "").upper()
                import difflib
                ops = [op for op in difflib.SequenceMatcher(None, a, b).get_opcodes() if op[0] != "equal"]
                base_errors += sum(max(i2 - i1, j2 - j1) for _, i1, i2, j1, j2 in ops)
                base_total += max(len(a), len(b))
            exact_details.append({"seq_id_no": sid, "match": False,
                                  "pred": (p["normalized_sequence"] if p else None),
                                  "gold": g["sequence"], "page": p.get("physical_page") if p else None})
    for sid in pred_by_seq:
        if sid not in gold_by_seq:
            fp += 1

    evidence_hit = sum(1 for d in exact_details if d["match"] and d["page"] == gold_by_seq[d["seq_id_no"]]["physical_page"])
    # 双链配对候选关系（仅以互补编辑距离 <=6 作为关系证据，不生成新序列）
    pair_hits = 0
    for a, b in gold["duplex_pairs"]:
        sa, sb = pred_by_seq.get(a), pred_by_seq.get(b)
        if sa and sb and reverse_complement_edit_distance(sa["normalized_sequence"], sb["normalized_sequence"]) is not None:
            pair_hits += 1

    # 实验数值与单位（按 compound_id + 指标 + 条件）
    gold_meas = {(m["compound_id"], m["raw_value"]): m for m in gold["measurements"]}
    pred_meas = {(m["compound_id"], m["raw_value"]): m for m in bundle["measurements"]}
    meas_tp = len(set(gold_meas) & set(pred_meas))
    meas_unit_ok = sum(1 for k in set(gold_meas) & set(pred_meas)
                       if pred_meas[k].get("raw_unit") == gold_meas[k]["raw_unit"])
    cond_map = {"cell_line": "cell_line_raw", "concentration": "concentration_raw", "time": "time_raw"}
    meas_cond_ok = sum(1 for k in set(gold_meas) & set(pred_meas)
                       if all(str(pred_meas[k].get(pred_key) or "") == str(gold_meas[k][gold_key])
                              for gold_key, pred_key in cond_map.items()))

    qc_blockers = sum(1 for s in bundle["sequences"] for i in s["qc_issues"] if i["severity"] == "blocker") + \
                  sum(1 for m in bundle["measurements"] for i in m["qc_issues"] if i["severity"] == "blocker")
    review_needed = sum(1 for s in bundle["sequences"] if s["qc_grade"] in ("B_review", "C_high_risk", "D_blocked")) + \
                    sum(1 for m in bundle["measurements"] if m["qc_grade"] in ("B_review", "C_high_risk", "D_blocked"))

    return {
        "gold_status": gold["gold_status"],
        "sequence": {
            **_prf(tp, fp, fn), "exact_matches": tp, "gold_count": len(gold_by_seq),
            "predicted_count": len(pred_by_seq),
            "auxiliary_text_duplicates_excluded": aux_duplicates,
            "exact_match_accuracy": round(tp / len(gold_by_seq), 4) if gold_by_seq else 0.0,
            "base_level_error_rate": round(base_errors / base_total, 6) if base_total else 0.0,
            "base_errors": base_errors, "base_total": base_total,
        },
        "evidence_localization": {
            "exact_page_hits": evidence_hit, "evaluated": tp,
            "accuracy": round(evidence_hit / tp, 4) if tp else 0.0,
        },
        "duplex_relation": {
            "supported_by_complementarity": pair_hits, "gold_pairs": len(gold["duplex_pairs"]),
            "note": "互补编辑距离仅作候选关系证据，不自动生成互补链记录",
        },
        "measurements": {
            **_prf(meas_tp, len(set(pred_meas) - set(gold_meas)), len(set(gold_meas) - set(pred_meas))),
            "value_unit_matches": meas_unit_ok, "condition_matches": meas_cond_ok,
            "gold_count": len(gold_meas), "predicted_count": len(pred_meas),
        },
        "modifications": {
            "status": "partial_rule_only_not_fully_evaluated",
            "reason": "表2 修饰序列为扫描图像，当前环境无本地 OCR；说明书仅给出 2'-O-Me 区段规则，不编造逐位修饰结果",
            "annotated_tokens": sum(len(s["mod_result"]["annotations"]) for s in bundle["sequences"]),
        },
        "quality_control": {
            "auto_intercepted_blockers": qc_blockers,
            "records_requiring_review": review_needed,
            "human_review_ratio": round(review_needed / max(1, len(bundle["sequences"]) + len(bundle["measurements"])), 4),
        },
        "failed_exact_examples": [d for d in exact_details if not d["match"]][:10],
    }


def main() -> None:
    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    pdf = PILOT_ROOT / "patents" / "CN107365771B.pdf"
    html = PILOT_ROOT / "aux_html" / "CN107365771B.html"
    with tempfile.TemporaryDirectory(prefix="helix_patent_eval_") as tmp:
        s = Store(Path(tmp) / "eval.sqlite3")
        t0 = time.monotonic()
        bundle = extract_patent(s, pdf_path=pdf, profile=make_profile("full_experiment"),
                                publisher_html_path=html)
        elapsed = round(time.monotonic() - t0, 2)
    res = evaluate_gold(gold, bundle)
    res["processing_seconds"] = elapsed

    from nucleic.cross_source import cross_source_coverage
    held_out = cross_source_coverage(
        Store(), publication_number="WO2023138663A1",
        curated_sequences=["UUUAGACCAAGGAGAAACGGC", "CGUUUCUCCUUGGUCUAAA"])
    held_out["note"] = ("独立来源（CMsiRNAdb 官方 TSV）中 WO2023138663A1 的 AGT 双链；"
                        "该 WO 专利为纯扫描 PDF，无本地 OCR，辅助文本层不含完整序列表，故召回为 0")
    pilot_summary = json.loads((PILOT_ROOT / "pilot_extraction_summary.json").read_text(encoding="utf-8"))
    db_info = integrity_check()
    report = {
        "evaluation_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "categories": {
            "human_fixture_tests": "见 tests/test_nucleic_*.py（确定性夹具，独立运行）",
            "real_patent_dev_set": res,
            "held_out_cross_source_patent": held_out,
            "independent_human_verification": {
                "status": "not_performed", "count": 0,
                "note": "候选金标准由开发 Agent 辅助从原文定位，未经独立第三人核对，不得称为最终人工金标准",
            },
            "unverified_capabilities": [
                "扫描页本地 OCR 与图像表格识别（环境无 OCR 引擎，全部标记低置信度）",
                "WO 扫描专利实验数值表（Google Patents 辅助文本不含图像表格）",
                "真实 LLM 复杂语义提取接口（未接入、未验证、成本 0）",
                "CMsiRNAdb 全量 36 种修饰的逐位映射（当前确定性还原率见测试）",
            ],
        },
        "pilot_patents": [
            {"publication": p["publication"], "seconds": p["seconds"], "counts": p["counts"]}
            for p in pilot_summary
        ],
        "database": {"integrity": db_info["integrity"], "foreign_key_violations": len(db_info["foreign_key_violations"]),
                     "schema_version": db_info["schema_version"], "counts": db_info["counts"]},
        "model_api_cost_cny": 0.0,
    }
    out = PILOT_ROOT / "patent_eval_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["categories"]["real_patent_dev_set"], ensure_ascii=False, indent=2))
    print("REPORT:", out)


if __name__ == "__main__":
    main()
