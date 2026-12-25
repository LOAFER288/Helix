"""BR-2 分层评测器单元测试：分母口径、不可估计、额外候选分类与宏/微平均。"""

from __future__ import annotations

import unittest

from nucleic.br_eval import UNESTIMABLE, aggregate, evaluate_patent, prf, safe_div, sequence_cer


class TestBrEval(unittest.TestCase):
    def test_safe_div_and_prf_unestimable(self):
        self.assertEqual(safe_div(1, 0), UNESTIMABLE)
        self.assertEqual(prf(0, 0, 0)["f1"], UNESTIMABLE)
        self.assertAlmostEqual(prf(2, 1, 1)["precision"], 2 / 3, places=6)
        self.assertAlmostEqual(prf(2, 1, 1)["f1"], 2 / 3, places=6)

    def test_sequence_cer_explicit_denominator(self):
        r = sequence_cer("AGCAA", "AGCXA")
        self.assertEqual(r["denominator"], 5)
        self.assertEqual(r["edits"], 1)
        self.assertEqual(r["cer"], 0.2)
        self.assertEqual(sequence_cer("", "A")["cer"], UNESTIMABLE)

    def test_evaluate_patent_separates_extra_candidates_and_levels(self):
        extraction = {
            "metadata": {"publication_number": "TEST1"},
            "sequences": [
                {"raw_sequence": "AGCAA", "role": "antisense", "compound_name": "D1",
                 "mod_annotations": [{"category": "2OMe", "position": 2}]},
                {"raw_sequence": "IGCAA", "role": "sense", "compound_name": "D1"},
            ],
            "measurements": [], "relations": [], "evidence_keys": ["e1"], "table_issues": [],
        }
        ref = {"publication": "TEST1", "reference_complete": False,
               "sequences": [{"sequence": "AGCAA", "role": "antisense", "compound_name": "D1",
                              "mod_annotations": [{"category": "2OMe", "position": 2}]}]}
        r = evaluate_patent(extraction, ref, reference_level="B", runtime_s=1.5)
        self.assertEqual(r["reference_level"], "B")
        self.assertEqual(r["sequence"]["all_candidates"]["tp"], 1)
        self.assertEqual(r["sequence"]["all_candidates"]["fn"], 0)
        self.assertEqual(r["sequence"]["extra_candidate_buckets"]["confirmed_error"], 1)
        self.assertEqual(r["sequence"]["matched_sequence_cer"], 0.0)
        self.assertEqual(r["sequence"]["cer_denominator_bases"], 5)
        self.assertEqual(r["strand_role_accuracy"], 1.0)
        self.assertEqual(r["table_detection"], UNESTIMABLE)

    def test_aggregate_micro_macro_and_strict_isolation(self):
        e1 = evaluate_patent(
            {"metadata": {"publication_number": "P1"},
             "sequences": [{"raw_sequence": "AGCAA", "role": "antisense", "compound_name": "D1"}]},
            {"publication": "P1", "sequences": [{"sequence": "AGCAA", "role": "antisense", "compound_name": "D1"}]},
            runtime_s=2.0)
        e2 = evaluate_patent(
            {"metadata": {"publication_number": "P2"}, "sequences": []},
            {"publication": "P2", "sequences": []}, runtime_s=3.0)
        agg = aggregate([e1, e2])
        self.assertEqual(agg["groups"][0]["patents"], 2)
        self.assertEqual(agg["micro"]["sequence"]["all_candidates"]["recall"], 1.0)
        self.assertEqual(agg["runtime_total_s"], 5.0)
        self.assertEqual(agg["runtime_mean_s"], 2.5)
        self.assertIn("sequence.all_candidates.f1", agg["macro"])
        # v0.8.1 严格隔离：有参考与无参考不得静默混合
        e3 = evaluate_patent({"metadata": {"publication_number": "P3"}, "sequences": []}, None)
        with self.assertRaises(ValueError):
            aggregate([e1, e3])


if __name__ == "__main__":
    unittest.main()
