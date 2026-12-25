"""可复现运行旧版 v0.8.0 与新版 v0.8.1 评测器对照，并逐项验证手算预期答案。

用法（在 my_agent 目录）：
    python evaluation/brr/run_brr_comparison.py
输出：../output/brr_work/brr_legacy_vs_new.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

AGENT_ROOT = Path(__file__).resolve().parents[2]
ROOT = AGENT_ROOT.parent
sys.path.insert(0, str(AGENT_ROOT))

from evaluation.brr.cases import build_cases, legacy_format_cases
from evaluation.brr import br_eval_v080_legacy as legacy
from nucleic import br_eval as new
from nucleic.br_eval import aggregate

OUT = ROOT / "output/brr_work/brr_legacy_vs_new.json"


def _legacy_view(r: dict) -> dict:
    return {
        "sequence_all_tp": (r.get("sequence") or {}).get("all_candidates", {}).get("tp"),
        "sequence_all_fp": (r.get("sequence") or {}).get("all_candidates", {}).get("fp"),
        "sequence_all_fn": (r.get("sequence") or {}).get("all_candidates", {}).get("fn"),
        "matched_sequence_cer": (r.get("sequence") or {}).get("matched_sequence_cer"),
        "matched_exact_match_rate": (r.get("sequence") or {}).get("matched_exact_match_rate"),
        "cer_denominator_bases": (r.get("sequence") or {}).get("cer_denominator_bases"),
        "extra_candidate_buckets": (r.get("sequence") or {}).get("extra_candidate_buckets"),
        "modification": r.get("modification"),
        "complete_record": r.get("complete_record"),
        "table_detection": r.get("table_detection"),
        "coverage": r.get("coverage"),
    }


def _new_view(r: dict) -> dict:
    seq = r.get("sequence") or {}
    mod = r.get("modification") or {}
    cr = r.get("complete_record") or {}
    tb = r.get("table_detection") or {}
    return {
        "identity_matching": r.get("identity_matching", {}).get("counts"),
        "sequence_all": seq.get("all_candidates"),
        "matched_sequence_cer": seq.get("matched_sequence_cer"),
        "matched_exact_match_rate": seq.get("matched_exact_match_rate"),
        "cer_denominator_bases": seq.get("cer_denominator_bases"),
        "cer_edit_counts": seq.get("cer_edit_counts"),
        "matched_record_count": seq.get("matched_record_count"),
        "unmatched_prediction_count": seq.get("unmatched_prediction_count"),
        "unmatched_reference_count": seq.get("unmatched_reference_count"),
        "ambiguity_count": seq.get("ambiguity_count"),
        "extra_candidate_buckets": seq.get("extra_candidate_buckets"),
        "modification": {k: mod.get(k) for k in ("category_prf", "position_prf", "joint_prf",
                                                 "single_strand_full_pattern_match_rate",
                                                 "duplex_full_pattern_match_rate",
                                                 "unknown_modification_ratio")},
        "complete_record_strict_match_rate": cr.get("complete_scientific_record", {}).get("strict_match_rate"),
        "complete_record_prf": cr.get("complete_scientific_record", {}).get("prf"),
        "single_field": cr.get("single_field"),
        "table_detection": tb,
        "coverage": r.get("coverage"),
        "estimable_metrics": r.get("estimable_metrics"),
        "unestimable_metrics": r.get("unestimable_metrics"),
    }


def check_expected(name: str, case: dict, new_r: dict) -> list[str]:
    """依据手算预期核对新版指标；返回失败项（空列表表示全部符合）。"""
    exp = case["expected"]
    seq = new_r["sequence"]
    raw = seq["raw_sequence"]
    mod = new_r["modification"]
    cr = new_r["complete_record"]
    errors = []
    def eq(path, got, want):
        if isinstance(want, float) and isinstance(got, (int, float)):
            ok = abs(got - want) < 1e-6
        else:
            ok = got == want
        if not ok:
            errors.append(f"{path}: got={got!r} expected={want!r}")

    if "cer" in exp:
        eq("sequence.matched_sequence_cer", seq["matched_sequence_cer"], exp["cer"])
    if "edits" in exp:
        eq("sequence.cer_edit_counts.total", raw["edits"], exp["edits"])
    if "substitutions" in exp:
        eq("sequence.cer_edit_counts.substitutions", raw["substitutions"], exp["substitutions"])
    if "insertions" in exp:
        eq("sequence.cer_edit_counts.insertions", raw["insertions"], exp["insertions"])
    if "deletions" in exp:
        eq("sequence.cer_edit_counts.deletions", raw["deletions"], exp["deletions"])
    if "denominator" in exp:
        eq("sequence.cer_denominator_bases", seq["cer_denominator_bases"], exp["denominator"])
    if "matched" in exp:
        eq("identity_matching.matched", new_r["identity_matching"]["counts"]["matched"], exp["matched"])
    if "exact_match_count" in exp:
        eq("sequence.raw_sequence.exact_match_count", raw["exact_match_count"], exp["exact_match_count"])
    if "tp" in exp:
        eq("sequence.all_candidates.tp", seq["all_candidates"]["tp"], exp["tp"])
    if "fn" in exp:
        eq("sequence.all_candidates.fn", seq["all_candidates"]["fn"], exp["fn"])
    if "unresolved_predictions" in exp:
        eq("identity_matching.unresolved_predictions",
           new_r["identity_matching"]["counts"]["unresolved_predictions"], exp["unresolved_predictions"])
    if "unresolved_references" in exp:
        eq("identity_matching.unresolved_references",
           new_r["identity_matching"]["counts"]["unresolved_references"], exp["unresolved_references"])
    if "strict_match_rate" in exp:
        eq("complete_record.strict_match_rate",
           cr["complete_scientific_record"]["strict_match_rate"], exp["strict_match_rate"])
    if "f1" in exp:
        eq("complete_record.prf.f1", cr["complete_scientific_record"]["prf"]["f1"], exp["f1"])
    if "field_correct" in exp:
        for field, want in exp["field_correct"].items():
            eq(f"single_field.{field}", cr["single_field"][field]["accuracy"], 1.0 if want else 0.0)
    if "target_gene_status" in exp:
        eq("target_gene.ref_status", cr["per_pair"][0]["checks"]["target_gene"]["ref_status"],
           exp["target_gene_status"])
    if "target_gene_pred_status" in exp:
        eq("target_gene.pred_status", cr["per_pair"][0]["checks"]["target_gene"]["pred_status"],
           exp["target_gene_pred_status"])
    if "target_gene_ref_status" in exp:
        eq("target_gene.ref_status", cr["per_pair"][0]["checks"]["target_gene"]["ref_status"],
           exp["target_gene_ref_status"])
    for k in ("joint_tp", "joint_fp", "joint_fn", "joint_f1", "position_tp",
              "single_strand_full_pattern_match_rate", "unknown_modification_ratio"):
        if k in exp:
            key = "joint_prf" if k.startswith("joint_") and k.endswith(("tp", "fp", "fn", "f1")) else (
                "position_prf" if k == "position_tp" else k)
            got = mod[key].get(k.split("_", 1)[1]) if isinstance(mod[key], dict) else mod[key]
            eq(f"modification.{k}", got, exp[k])
    if "position_prf_f1" in exp:
        eq("modification.position_prf.f1", mod["position_prf"]["f1"], exp["position_prf_f1"])
    if "joint_prf_f1" in exp:
        eq("modification.joint_prf.f1", mod["joint_prf"]["f1"], exp["joint_prf_f1"])
    if "policy" in exp:
        eq("modification.policy", mod["policy"], exp["policy"])
    _bucket_map = {"extra_unverified": "unverified_candidate",
                   "extra_confirmed_correct": "confirmed_correct",
                   "extra_reference_coverage_gap": "reference_coverage_gap",
                   "extra_confirmed_error": "confirmed_error"}
    for k, bucket in _bucket_map.items():
        if k in exp:
            eq(f"sequence.extra_candidate_buckets.{bucket}",
               seq["extra_candidate_buckets"][bucket], exp[k])
    if "seq_tp" in exp:
        eq("sequence.all_candidates.tp", seq["all_candidates"]["tp"], exp["seq_tp"])
    if "seq_fn" in exp:
        eq("sequence.all_candidates.fn", seq["all_candidates"]["fn"], exp["seq_fn"])
    if "complete_tp" in exp:
        eq("complete_record.prf.tp", cr["complete_scientific_record"]["prf"]["tp"], exp["complete_tp"])
    if "complete_fn" in exp:
        eq("complete_record.prf.fn", cr["complete_scientific_record"]["prf"]["fn"], exp["complete_fn"])
    if "ambiguous" in exp:
        eq("identity_matching.ambiguous", new_r["identity_matching"]["counts"]["ambiguous"], exp["ambiguous"])
    if "precision" in exp:
        eq("sequence.all_candidates.precision", seq["all_candidates"]["precision"], exp["precision"])
    if "recall" in exp:
        eq("sequence.all_candidates.recall", seq["all_candidates"]["recall"], exp["recall"])
    if "concentration_accuracy" in exp:
        eq("experiment_condition_accuracy.concentration_raw",
           cr["single_field"]["concentration_raw"]["accuracy"], exp["concentration_accuracy"])
    if "time_accuracy" in exp:
        eq("experiment_condition_accuracy.time_raw",
           cr["single_field"]["time_raw"]["accuracy"], exp["time_accuracy"])
    if "metric_type_accuracy" in exp:
        eq("metric_type_accuracy", cr["single_field"]["metric_type"]["accuracy"], exp["metric_type_accuracy"])
    if "table_tp" in exp:
        eq("table_detection.tp", new_r["table_detection"]["tp"], exp["table_tp"])
    if "table_fp" in exp:
        eq("table_detection.fp", new_r["table_detection"]["fp"], exp["table_fp"])
    if "table_fn" in exp:
        eq("table_detection.fn", new_r["table_detection"]["fn"], exp["table_fn"])
    for k, v in exp.items():
        if k in ("total_pages", "parsed_pages", "record_extracted_pages",
                 "record_extracted_ratio", "parse_not_equal_extract"):
            eq(f"coverage.{k}", new_r["coverage"][k], v)
    return errors


def main() -> int:
    cases = build_cases()
    rows = []
    failures = []
    for name, case in cases.items():
        ref = case["reference"]
        level = ref.get("reference_level", "A")
        lr = legacy.evaluate_patent(case["extraction"], ref, reference_level=level)
        nr = new.evaluate_patent(case["extraction"], ref, reference_level=level)
        errs = check_expected(name, case, nr)
        if errs:
            failures.append((name, errs))
        rows.append({
            "case": name, "legacy_p0": case["legacy_p0"],
            "expected": case["expected"],
            "legacy": _legacy_view(lr), "new": _new_view(nr),
            "expected_check_failures": errs,
        })
        print(f"[{name}] {'OK' if not errs else 'FAIL ' + '; '.join(errs)}", flush=True)
    # 严格隔离对照
    isolation = {}
    try:
        aggregate([new.evaluate_patent(cases["cer_substitution"]["extraction"],
                                       cases["cer_substitution"]["reference"], reference_level="A"),
                   new.evaluate_patent(cases["reference_coverage_gap_used"]["extraction"],
                                       cases["reference_coverage_gap_used"]["reference"], reference_level="B")])
        isolation["mixed_level_rejected"] = False
    except ValueError as e:
        isolation["mixed_level_rejected"] = True
        isolation["error"] = str(e)
    legacy_rows = []
    for name, case in legacy_format_cases().items():
        lr = legacy.evaluate_patent(case["extraction"], case.get("reference"))
        nr = new.evaluate_patent(case["extraction"], case.get("reference"))
        legacy_rows.append({"case": name, "legacy_bug": case["legacy_bug"],
                            "expected_human": case["expected_human"],
                            "legacy": _legacy_view(lr), "new": _new_view(nr)})
        print(f"[{name}] legacy={json.dumps(_legacy_view(lr), ensure_ascii=False)[:220]}", flush=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"protocol": "brr-legacy-comparison-v0.8.1",
                               "legacy_evaluator": "evaluation/brr/br_eval_v080_legacy.py",
                               "new_evaluator": "nucleic/br_eval.py",
                               "case_count": len(rows), "cases": rows,
                               "legacy_format_cases": legacy_rows,
                               "isolation": isolation,
                               "failed_cases": len(failures)}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(f"WROTE {OUT} cases={len(rows)} legacy_cases={len(legacy_rows)} "
          f"failed={len(failures)} isolation={isolation['mixed_level_rejected']}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
