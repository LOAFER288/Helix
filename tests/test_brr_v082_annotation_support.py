"""BR-R1.5：等级细分、盲法隔离、字段级交叉验证、差异仲裁与人工抽查测试。"""
from __future__ import annotations

import unittest

from nucleic.brr_diff_arbitration import analyze_differences
from nucleic.brr_field_verification import (cross_validate_fields, verify_condition_and_measurement,
                                            verify_modification_entries, verify_sequence_pair)
from nucleic.brr_human_sampling import design_sampling_plan, record_human_check, summarize_high_risk_categories
from nucleic.brr_reference_grades import (assert_no_grade_escalation, build_blind_package_check,
                                          build_grade_card, strict_aggregate_by_grade)


class TestReferenceGrades(unittest.TestCase):
    def test_grade_card_orthogonal_fields(self):
        a1 = build_grade_card("A1", source="independent_human",
                              human_confirmation="per_record_complete", field_verification="source_supported")
        self.assertTrue(a1["counted_as_real_A_level"])
        self.assertEqual(a1["legacy_level_equivalent"], "A")
        c1 = build_grade_card("C1", source="independent_ai", field_verification="source_supported")
        self.assertFalse(c1["counted_as_real_A_level"])
        bad = build_grade_card("A1", source="independent_ai", human_confirmation="none")
        self.assertFalse(bad["counted_as_real_A_level"])
        self.assertTrue(bad["admission_flags"])

    def test_no_silent_c1_to_a2_escalation(self):
        assert_no_grade_escalation("C2", "C1")
        with self.assertRaises(ValueError):
            assert_no_grade_escalation("C1", "A2")
        with self.assertRaises(ValueError):
            assert_no_grade_escalation("D", "A1")

    def test_strict_aggregate_rejects_mixed_grades(self):
        with self.assertRaises(ValueError):
            strict_aggregate_by_grade([{"reference_grade": "A1", "reference_scope": "scoped_complete"},
                                       {"reference_grade": "C1", "reference_scope": "scoped_complete"}])
        out = strict_aggregate_by_grade([{"reference_grade": "C1", "reference_scope": "partially_verified"}])
        self.assertEqual(out["grade"], "C1")

    def test_blind_package_isolation(self):
        clean = build_blind_package_check(
            {"blind_annotation": True, "generative_reconstruction_used": False,
             "source_manifest_sha256": "a" * 64, "materials_provided_to_annotator": ["original_pdf"]})
        self.assertTrue(clean["blind_isolation_ok"])
        leak = build_blind_package_check(
            {"blind_annotation": True, "generative_reconstruction_used": False,
             "source_manifest_sha256": "a" * 64, "materials_provided_to_annotator": ["helix_prediction"]})
        self.assertFalse(leak["blind_isolation_ok"])
        self.assertIn("helix_prediction", leak["forbidden_content_hits"])


class TestFieldVerification(unittest.TestCase):
    def test_sequence_complementarity_is_advisory_only(self):
        res = verify_sequence_pair("AUGCUAGCAAAAAAAAAAA", "GCUAGCAUUUUUUUUUUU",
                                   source_text="AUGCUAGCAAAAAAAAAAA")
        self.assertEqual(res["verification_status"], "source_supported")
        self.assertTrue(res["checks"]["complementarity"]["advisory_only"])
        self.assertFalse(res["auto_corrected"])
        bad = verify_sequence_pair("AUGCIAGC", "GCUAGCAU")
        self.assertEqual(bad["verification_status"], "ambiguous")
        self.assertIn("I", bad["checks"]["sense"]["illegal_chars"])

    def test_modification_position_and_linkage(self):
        mods = [{"coordinate_type": "nucleotide", "position": "2", "mod_type": "2OMe", "raw_notation": "mC"},
                {"coordinate_type": "internucleotide_linkage", "position": "link:3-4", "mod_type": "PS"}]
        res = verify_modification_entries(mods, strand_length=10, source_text="mC")
        self.assertEqual(res["verification_status"], "source_supported")
        bad = verify_modification_entries([{"coordinate_type": "nucleotide", "position": "99"}], strand_length=10)
        self.assertEqual(bad["verification_status"], "ambiguous")

    def test_condition_metric_isolation(self):
        res = verify_condition_and_measurement(
            {"concentration_raw": "0.1 μM", "time_raw": "2 days"},
            {"metric_type": "inhibition_pct", "raw_value": "88", "raw_unit": "%"},
            source_text="0.1 μM 88")
        self.assertEqual(res["verification_status"], "source_supported")
        self.assertEqual(res["metric_isolation"], "remaining_expression_pct_never_equated_to_inhibition_pct")

    def test_sequence_verification_does_not_verify_modifications(self):
        rec = {"publication": "CN107365771B", "sequence": {
            "sense": {"raw": "AUGCUAGCAAAAAAAAAAA",
                      "modifications": [{"coordinate_type": "nucleotide", "position": "99"}]},
            "antisense": {"raw": "GCUAGCAUUUUUUUUUUU"}},
            "experiment": {"concentration_raw": "100 nM", "time_raw": "48 h"},
            "measurement": {"metric_type": "inhibition_pct", "raw_value": "88", "raw_unit": "%"}}
        out = cross_validate_fields(rec, source_text="AUGCUAGCAAAAAAAAAAA 88")
        self.assertEqual(out["fields"]["sequence"]["verification_status"], "source_supported")
        self.assertEqual(out["fields"]["modification"]["verification_status"], "ambiguous")
        self.assertNotEqual(out["overall_status"], "independently_verified")


class TestDiffAndSampling(unittest.TestCase):
    def test_difference_taxonomy_and_arbitration_queue(self):
        ref = {"publication": "P1", "records": [{"annotation_id": "R1", "compound_id": "D1",
               "sequence": {"sense": {"raw": "AUGCUAGC", "role": "sense", "direction": "5to3",
                                      "modifications": [{"strand_id": "sense", "position": "2",
                                                         "mod_type": "2OMe", "coordinate_type": "nucleotide"}]}},
               "experiment": {"experiment_id": "E1", "cell_line_raw": "HeLa", "concentration_raw": "100 nM",
                              "time_raw": "48 h"},
               "measurement": {"metric_type": "inhibition_pct", "raw_value": "88", "raw_unit": "%"},
               "association": {"status": "confirmed"},
               "field_status": {"field_evidence": "reported"}}], "relations": []}
        pred = {"publication": "P1", "records": [{"annotation_id": "R1", "compound_id": "D1",
                "sequence": {"sense": {"raw": "AUGCUGGC", "role": "sense", "direction": "5to3",
                                       "modifications": [{"strand_id": "sense", "position": "2",
                                                          "mod_type": "LNA", "coordinate_type": "nucleotide"}]}},
                "experiment": {"experiment_id": "E1", "cell_line_raw": "HepG2", "concentration_raw": "999 nM",
                               "time_raw": "99 h"},
                "measurement": {"metric_type": "inhibition_pct", "raw_value": "20", "raw_unit": "%"},
                "association": {"status": "confirmed"},
                "field_status": {"field_evidence": "reported"}}], "relations": []}
        d = analyze_differences(pred, ref)
        types = {i["diff_type"] for i in d["items"]}
        self.assertIn("single_base_substitution", types)
        self.assertIn("modification_type_conflict", types)
        self.assertIn("measurement_value_conflict", types)
        self.assertIn("experiment_condition_conflict", types)
        self.assertTrue(d["queue_for_human"])
        self.assertEqual(d["items"][0]["arbitration"]["decision"], "")

    def test_sampling_methods_and_no_scope_extension(self):
        recs = [{"record_id": f"R{i}", "table_type": "native" if i % 2 else "scan",
                 "risk_level": "high" if i == 0 else "low"} for i in range(20)]
        rnd = design_sampling_plan(recs, method="random", sample_size=5, seed=7, reference_version="v1")
        self.assertTrue(rnd["unbiased_population_estimate_allowed"])
        self.assertEqual(rnd["random_seed"], 7)
        risk = design_sampling_plan(recs, method="risk_oriented", sample_size=5, reference_version="v1")
        self.assertFalse(risk["unbiased_population_estimate_allowed"])
        self.assertEqual(risk["sample_record_ids"][0], "R0")
        with self.assertRaises(ValueError):
            record_human_check(rnd, "R999", field="sequence", decision="confirmed_correct",
                               reviewer="X", date="2026-12-25", basis="test")
        ok = record_human_check(rnd, rnd["sample_record_ids"][0], field="sequence",
                                decision="confirmed_correct", reviewer="X", date="2026-12-25", basis="test")
        self.assertFalse(ok["auto_extended_to_unsampled_records"])
        self.assertEqual(summarize_high_risk_categories(
            [{"risk_level": "high", "diff_type": "single_base_substitution"}])["high_risk_count"], 1)


if __name__ == "__main__":
    unittest.main()
