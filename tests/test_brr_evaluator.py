"""BR-R0 独立评测器验证：旧版 P0 暴露 + 新版手算预期 + 边界与性质测试。

预期答案来自 evaluation/brr/cases.py 的人工设计与手算推导，不取自新版评测器输出。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evaluation" / "brr"))

from evaluation.brr import br_eval_v080_legacy as legacy
from evaluation.brr.cases import build_cases, legacy_format_cases
from nucleic.br_eval import (UNESTIMABLE, aggregate, evaluate_patent,
                             levenshtein_breakdown, sequence_cer)
from nucleic.br_eval_identity import assert_no_evaluated_fields_in_identity, match_records
from nucleic.br_eval_normalize import (equivalent_concentration, equivalent_time,
                                       normalize_measurement, normalize_time)


class TestBrrLegacyP0(unittest.TestCase):
    """四项 P0 在旧评测器上暴露错误，新评测器给出手算正确值。"""

    def test_p0_1_cer_legacy_unestimable_new_0125(self):
        c = legacy_format_cases()["legacy_p0_1_cer"]
        old = legacy.evaluate_patent(c["extraction"], c["reference"])
        new = evaluate_patent(c["extraction"], c["reference"])
        self.assertEqual(old["sequence"]["matched_sequence_cer"], UNESTIMABLE)
        self.assertEqual(new["sequence"]["matched_sequence_cer"], 0.125)
        self.assertEqual(new["sequence"]["cer_denominator_bases"], 8)
        self.assertEqual(new["sequence"]["cer_edit_counts"]["substitutions"], 1)

    def test_p0_2_complete_record_legacy_true_positive_new_rejects(self):
        c = legacy_format_cases()["legacy_p0_2_complete_record"]
        old = legacy.evaluate_patent(c["extraction"], c["reference"])
        new = evaluate_patent(c["extraction"], c["reference"])
        self.assertEqual(old["complete_record"]["f1"], 1.0)
        self.assertEqual(new["complete_record"]["complete_scientific_record"]["strict_match_rate"], 0.0)
        for field in ("raw_value", "concentration_raw", "cell_line_raw", "time_raw"):
            reported = [pair["checks"][field] for pair in new["complete_record"]["per_pair"]
                        if pair["checks"][field]["ref_status"] == "reported"]
            self.assertTrue(reported, field)
            self.assertTrue(all(not chk["equal"] for chk in reported), field)

    def test_p0_3_modification_swap_legacy_f1_1_new_f1_0(self):
        c = legacy_format_cases()["legacy_p0_3_mod_swap"]
        old = legacy.evaluate_patent(c["extraction"], c["reference"])
        new = evaluate_patent(c["extraction"], c["reference"])
        self.assertEqual(old["modification"]["position_prf"]["f1"], 1.0)
        self.assertEqual(new["modification"]["position_prf"]["f1"], 0.0)
        self.assertEqual(new["modification"]["joint_prf"]["f1"], 0.0)

    def test_p0_4_partial_reference_legacy_fp_new_unestimable(self):
        c = legacy_format_cases()["legacy_p0_4_partial_reference"]
        old = legacy.evaluate_patent(c["extraction"], c["reference"])
        new = evaluate_patent(c["extraction"], c["reference"])
        self.assertEqual(old["sequence"]["all_candidates"]["precision"], 0.5)
        self.assertEqual(new["sequence"]["all_candidates"]["precision"], UNESTIMABLE)
        self.assertEqual(new["sequence"]["all_candidates"]["recall"], 1.0)
        self.assertEqual(new["sequence"]["extra_candidate_buckets"]["unverified_candidate"], 1)

    def test_legacy_table_same_page_and_empty_coverage(self):
        c = legacy_format_cases()["legacy_table_same_page"]
        old = legacy.evaluate_patent(c["extraction"], c["reference"])
        new = evaluate_patent(c["extraction"], c["reference"])
        # 旧版按物理页集合只剩 1 个键，无法区分同页两表；新版按 bbox IoU 一对一检出 2 张
        self.assertEqual(old["table_detection"]["tp"], 1)
        self.assertEqual(new["table_detection"]["tp"], 2)
        self.assertEqual(new["table_detection"]["f1"], 1.0)
        cov = legacy_format_cases()["legacy_coverage_empty"]
        self.assertEqual(legacy.evaluate_patent(cov["extraction"], cov["reference"])["coverage"], {})
        new_cov = evaluate_patent(cov["extraction"], cov["reference"])["coverage"]
        self.assertEqual(new_cov["record_extracted_ratio"], 0.2)
        self.assertTrue(new_cov["parse_not_equal_extract"])


class TestBrrAdversarialCases(unittest.TestCase):
    """26 项手工设计用例全部与手算预期一致。"""

    def test_all_hand_computed_cases(self):
        cases = build_cases()
        from evaluation.brr.run_brr_comparison import check_expected
        for name, case in cases.items():
            r = evaluate_patent(case["extraction"], case["reference"],
                                reference_level=case["reference"].get("reference_level", "A"))
            errs = check_expected(name, case, r)
            self.assertEqual(errs, [], f"{name}: {errs}")

    def test_cer_substitution_insertion_deletion_multi(self):
        cases = build_cases()
        for name, expected in (("cer_substitution", 0.125), ("cer_insertion", 0.125),
                               ("cer_deletion", 0.125), ("cer_multi_error", 0.5)):
            c = cases[name]
            r = evaluate_patent(c["extraction"], c["reference"])
            self.assertAlmostEqual(r["sequence"]["matched_sequence_cer"], expected, places=6, msg=name)
            self.assertEqual(r["sequence"]["matched_exact_match_rate"], 0.0, msg=name)

    def test_same_sequence_multiple_records_and_identity_isolation(self):
        cases = build_cases()
        r = evaluate_patent(cases["same_sequence_multiple_records"]["extraction"],
                            cases["same_sequence_multiple_records"]["reference"])
        self.assertEqual(r["identity_matching"]["counts"]["matched"], 2)
        self.assertEqual(r["sequence"]["all_candidates"]["tp"], 2)
        self.assertEqual(r["sequence"]["cer_denominator_bases"], 16)
        r2 = evaluate_patent(cases["sequence_correct_identity_wrong"]["extraction"],
                             cases["sequence_correct_identity_wrong"]["reference"])
        self.assertEqual(r2["identity_matching"]["counts"]["matched"], 0)
        self.assertEqual(r2["sequence"]["all_candidates"]["tp"], 0)
        r3 = evaluate_patent(cases["sequence_wrong_identity_correct"]["extraction"],
                             cases["sequence_wrong_identity_correct"]["reference"])
        self.assertEqual(r3["identity_matching"]["counts"]["matched"], 1)
        self.assertAlmostEqual(r3["sequence"]["matched_sequence_cer"], 0.125, places=6)

    def test_all_wrong_and_no_reference(self):
        cases = build_cases()
        r = evaluate_patent(cases["all_predictions_wrong"]["extraction"],
                            cases["all_predictions_wrong"]["reference"])
        self.assertEqual(r["sequence"]["cer_edit_counts"]["substitutions"], 18)
        self.assertAlmostEqual(r["sequence"]["matched_sequence_cer"], 0.75, places=6)
        r0 = evaluate_patent(cases["no_reference_records"]["extraction"],
                             cases["no_reference_records"]["reference"])
        self.assertEqual(r0["sequence"]["matched_sequence_cer"], UNESTIMABLE)
        self.assertEqual(r0["sequence"]["all_candidates"]["recall"], UNESTIMABLE)

    def test_complete_record_status_distinction(self):
        cases = build_cases()
        r = evaluate_patent(cases["complete_record_not_reported_fields"]["extraction"],
                            cases["complete_record_not_reported_fields"]["reference"])
        self.assertEqual(r["complete_record"]["complete_scientific_record"]["strict_match_rate"], 1.0)
        r2 = evaluate_patent(cases["complete_record_missing_extraction_vs_not_reported"]["extraction"],
                             cases["complete_record_missing_extraction_vs_not_reported"]["reference"])
        self.assertEqual(r2["complete_record"]["complete_scientific_record"]["strict_match_rate"], 0.0)
        chk = r2["complete_record"]["per_pair"][0]["checks"]["target_gene"]
        self.assertEqual(chk["pred_status"], "missing_extraction")
        self.assertEqual(chk["ref_status"], "not_reported_in_source")

    def test_modification_adversarial_suite(self):
        cases = build_cases()
        for name in ("mod_swap_across_records", "mod_type_wrong_position_right",
                     "mod_type_right_position_wrong", "mod_terminal_vs_internal",
                     "mod_ps_linkage_offset"):
            c = cases[name]
            r = evaluate_patent(c["extraction"], c["reference"])
            self.assertEqual(r["modification"]["joint_prf"]["f1"], 0.0, msg=name)
        r_type = evaluate_patent(cases["mod_type_wrong_position_right"]["extraction"],
                                 cases["mod_type_wrong_position_right"]["reference"])
        self.assertEqual(r_type["modification"]["position_prf"]["f1"], 1.0)
        r_unknown = evaluate_patent(cases["mod_unparseable"]["extraction"],
                                    cases["mod_unparseable"]["reference"])
        self.assertEqual(r_unknown["modification"]["unknown_modification_ratio"], 1.0)
        self.assertEqual(r_unknown["modification"]["policy"], "never_infer_unknown_modifications")
        r_multi = evaluate_patent(cases["mod_multiple_coexist"]["extraction"],
                                  cases["mod_multiple_coexist"]["reference"])
        self.assertEqual(r_multi["modification"]["joint_prf"]["f1"], 1.0)

    def test_partial_reference_and_coverage_gap(self):
        cases = build_cases()
        r = evaluate_patent(cases["partial_reference_extra_candidates"]["extraction"],
                            cases["partial_reference_extra_candidates"]["reference"],
                            reference_level="C")
        self.assertEqual(r["sequence"]["extra_candidate_buckets"]["unverified_candidate"], 1)
        self.assertEqual(r["sequence"]["all_candidates"]["precision"], UNESTIMABLE)
        self.assertEqual(r["sequence"]["all_candidates"]["recall"], 1.0)
        r2 = evaluate_patent(cases["reference_coverage_gap_used"]["extraction"],
                             cases["reference_coverage_gap_used"]["reference"],
                             reference_level="B")
        self.assertEqual(r2["sequence"]["extra_candidate_buckets"]["reference_coverage_gap"], 1)
        self.assertEqual(r2["sequence"]["extra_candidate_buckets"]["unverified_candidate"], 0)

    def test_unit_equivalence_and_metric_isolation(self):
        cases = build_cases()
        r = evaluate_patent(cases["unit_equivalence_concentration_time"]["extraction"],
                            cases["unit_equivalence_concentration_time"]["reference"])
        self.assertEqual(r["complete_record"]["complete_scientific_record"]["strict_match_rate"], 1.0)
        self.assertEqual(r["complete_record"]["single_field"]["concentration_raw"]["accuracy"], 1.0)
        self.assertEqual(r["complete_record"]["single_field"]["time_raw"]["accuracy"], 1.0)
        r2 = evaluate_patent(cases["metric_not_equated"]["extraction"],
                             cases["metric_not_equated"]["reference"])
        self.assertEqual(r2["metric_type_accuracy"], 0.0)
        self.assertEqual(r2["complete_record"]["complete_scientific_record"]["strict_match_rate"], 0.0)


class TestBrrPropertiesAndBoundaries(unittest.TestCase):
    """边界与性质测试（不依赖评测器自身输出生成预期）。"""

    def test_levenshtein_breakdown_boundaries(self):
        self.assertEqual(levenshtein_breakdown("", ""),
                         {"edits": 0, "substitutions": 0, "insertions": 0,
                          "deletions": 0, "denominator": 0})
        self.assertEqual(levenshtein_breakdown("AUGCUAGC", "AUGCUAGC")["edits"], 0)
        self.assertEqual(sequence_cer("", "A")["cer"], UNESTIMABLE)
        self.assertEqual(levenshtein_breakdown("ABC", "XYZ")["substitutions"], 3)
        self.assertEqual(levenshtein_breakdown("ABC", "")["deletions"], 3)
        self.assertEqual(levenshtein_breakdown("", "ABC")["insertions"], 3)

    def test_normalization_explicit_rules(self):
        self.assertAlmostEqual(equivalent_concentration("100 nM", "0.1 μM")["pred"]["canonical_nM"], 100)
        self.assertTrue(equivalent_concentration("100 nM", "0.1 μM")["equivalent"])
        self.assertFalse(equivalent_concentration("100 nM", "999 nM")["equivalent"])
        self.assertFalse(equivalent_concentration("10 μg/mL", "10 nM")["equivalent"])
        self.assertTrue(equivalent_time("48 h", "2 days")["equivalent"])
        self.assertFalse(equivalent_time("48 h", "48 min")["equivalent"])
        self.assertEqual(normalize_measurement("88 ± 5")["status"], "mean_with_error")
        self.assertEqual(normalize_measurement("80-90")["status"], "interval")
        self.assertEqual(normalize_time("2 weeks")["status"], "not_convertible")

    def test_identity_never_uses_evaluated_fields(self):
        for name in ("cer_substitution", "complete_record_wrong_experiment", "mod_swap_across_records"):
            c = build_cases()[name]
            for rec in c["extraction"]["records"] + c["reference"]["records"]:
                assert_no_evaluated_fields_in_identity(rec)
        m = match_records(build_cases()["cer_substitution"]["extraction"]["records"],
                          build_cases()["cer_substitution"]["reference"]["records"])
        self.assertEqual(m["counts"]["matched"], 1)
        self.assertEqual(m["matched"][0]["match_basis"], "annotation_record_id")

    def test_aggregate_strict_isolation(self):
        a = evaluate_patent(build_cases()["cer_substitution"]["extraction"],
                            build_cases()["cer_substitution"]["reference"], reference_level="A")
        b = evaluate_patent(build_cases()["reference_coverage_gap_used"]["extraction"],
                            build_cases()["reference_coverage_gap_used"]["reference"], reference_level="B")
        with self.assertRaises(ValueError):
            aggregate([a, b])
        c = evaluate_patent(build_cases()["cer_insertion"]["extraction"],
                            build_cases()["cer_insertion"]["reference"], reference_level="A")
        agg = aggregate([a, c])
        self.assertEqual(agg["group_count"], 1)
        self.assertEqual(agg["groups"][0]["patents"], 2)
        self.assertIsNotNone(agg["groups"][0]["small_sample_warning"])
        self.assertIn("sequence.matched_sequence_cer", agg["groups"][0]["valid_denominators"]["estimable_metrics"])

    def test_explicit_tolerance_only_when_requested(self):
        c = build_cases()["complete_record_all_correct"]
        ex = c["extraction"]
        ex["records"][0]["measurement"]["raw_value"] = "88.2"
        ref = c["reference"]
        r0 = evaluate_patent(ex, ref)
        self.assertEqual(r0["complete_record"]["complete_scientific_record"]["strict_match_rate"], 0.0)
        r1 = evaluate_patent(ex, ref, numeric_tolerance=0.5)
        self.assertEqual(r1["complete_record"]["complete_scientific_record"]["strict_match_rate"], 1.0)
        self.assertEqual(r1["complete_record"]["numeric_tolerance"], 0.5)


if __name__ == "__main__":
    unittest.main()
