"""BR-5 模型辅助接口与不确定性分级单元测试（全程离线，0 付费调用）。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from nucleic import db
from nucleic.br_model_assist import (BrMockModelAdapter, build_br_evidence_windows,
                                     evidence_from_store, grade_br_candidate,
                                     run_br_model_assist)
from nucleic.semantic_budget import PersistentSemanticCache


class TestBrModelAssist(unittest.TestCase):
    def setUp(self):
        self.evidence = [
            {"evidence_key": "br_ev:1", "evidence_id": 1,
             "raw_text": "AD-288094.1 | 66.8 | 0.1nM的百分比(%)",
             "extraction_method": "pdf_ocr_table", "physical_page": 212},
            {"evidence_key": "br_ev:2", "evidence_id": 2,
             "raw_text": "SEQ ID NO: 12 | 5'-GUCAGUCAGUCAGUCAGUCAG-3'",
             "extraction_method": "publisher_html_table", "table_id": "desc_t3"},
        ]

    def test_default_mock_is_offline_and_grounded(self):
        res = run_br_model_assist(self.evidence)
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["is_mock"])
        self.assertFalse(res["model_verified"])
        self.assertEqual(res["network_requests"], 0)
        self.assertEqual(res["estimated_cost_cny"], 0.0)
        self.assertEqual(len(res["records"]), 1)
        rec = res["records"][0]
        self.assertEqual(rec["uncertainty_grade"], "L2_model_assisted_candidate")
        self.assertFalse(rec["confirmed"])
        self.assertEqual(rec["evidence_id"], 1)
        self.assertEqual(rec["physical_page"], 212)
        self.assertIn("admission_policy", res)
        texts = {e["evidence_key"]: e["raw_text"].lower() for e in self.evidence}
        self.assertIn(rec["evidence_quote"].lower(), texts[rec["evidence_key"]])

    def test_ungrounded_and_missing_quote_rejected(self):
        def bad_adapter(prompt, schema=None):
            return json.dumps({"records": [
                {"kind": "measurement",
                 "fields": {"raw_value": "66.8", "cell_line_raw": "HeLa"},
                 "evidence_key": "br_ev:1", "evidence_quote": "66.8"},
                {"kind": "measurement",
                 "fields": {"raw_value": "12.3"},
                 "evidence_key": "br_ev:1", "evidence_quote": "not-in-original"},
            ]}, ensure_ascii=False)
        res = run_br_model_assist(self.evidence, bad_adapter,
                                  budget={"max_calls": 1},
                                  model_name="bad_mock_offline")
        self.assertEqual(res["status"], "evidence_binding_failed")
        self.assertEqual(len(res["records"]), 0)
        self.assertEqual(len(res["rejected"]), 2)
        self.assertEqual({r["uncertainty_grade"] for r in res["rejected"]}, {"L3_rejected"})
        reasons = " ".join(str(r["reason"]) for r in res["rejected"])
        self.assertIn("ungrounded_fields:['cell_line_raw']", reasons)
        self.assertIn("evidence_quote_not_found_in_evidence", reasons)

    def test_paid_adapter_requires_egress_authorization(self):
        from nucleic.documents import OpenAICompatibleSemanticAdapter

        evidence = self.evidence

        class _FakePaidAdapter(OpenAICompatibleSemanticAdapter):
            def __call__(self, prompt, schema=None):
                return BrMockModelAdapter(evidence)(prompt, schema)

        adapter = _FakePaidAdapter()
        res = run_br_model_assist(self.evidence, adapter, egress_authorized=False,
                                  cost_cap_cny=None, model_name="external_test")
        self.assertEqual(res["status"], "egress_not_authorized")
        self.assertEqual(res["records"], [])
        self.assertEqual(res["network_requests"], 0)
        res2 = run_br_model_assist(self.evidence, adapter, egress_authorized=True,
                                   source_licenses=["public_patent"], cost_cap_cny=0.01,
                                   budget={"max_calls": 1}, model_name="external_test")
        self.assertEqual(res2["status"], "ok")
        self.assertEqual(res2["network_requests"], 1)
        self.assertFalse(res2["model_verified"])

    def test_uncertainty_grading_never_promotes_auxiliary(self):
        self.assertEqual(grade_br_candidate({"extraction_method": "pdf_ocr_table"}),
                         "L1_auxiliary_ocr_or_html")
        self.assertEqual(grade_br_candidate({"br_origin": "publisher_html_description"}),
                         "L1_auxiliary_ocr_or_html")
        self.assertEqual(grade_br_candidate({"model_assisted": True, "confirmed": True}),
                         "L2_model_assisted_candidate")
        self.assertEqual(grade_br_candidate({"confirmed": True, "content_hash_bound": True}),
                         "L0_deterministic_confirmed")

    def test_evidence_windows_and_store_evidence_id(self):
        bundle = {"br_pipeline": {"description_sequence_entries": [
            {"table_id": "desc_t1", "row_text": "SEQ ID NO: 1 | 5'-GUCAGUCAGUCAGUCAGUCAG-3'"}]}}
        wins = build_br_evidence_windows(bundle)
        self.assertEqual(len(wins), 1)
        self.assertIn("desc_t1", wins[0]["evidence_key"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ev.sqlite3"
            db.init_db(path)
            with db.connect(path) as conn:
                sv = db.utc_now()
                conn.execute(
                    "INSERT INTO source_version (id, role, source_namespace, sha256, byte_size, media_type, path_ref, acquired_at) "
                    "VALUES (?,?,?,?,?,?,?,?)", (1, "publisher_html", "helix", "abc", 100, "text/html", "x.html", sv))
                conn.execute(
                    "INSERT INTO evidence (source_version_id, evidence_key, raw_text, raw_text_sha256, "
                    "extraction_method, parser_version, confidence, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (1, "ev_br_1", "AD-288094.1 | 66.8", db.sha256_text("AD-288094.1 | 66.8"),
                     "pdf_ocr_table", "br-scan-ingest-v0.8.0", "ocr_low_confidence", sv))
                conn.commit()
            store = type("S", (), {"conn": None})()
            import sqlite3
            store.conn = sqlite3.connect(str(path))
            store.conn.row_factory = sqlite3.Row
            got = evidence_from_store(store, source_version_id=1)
            self.assertEqual(len(got), 1)
            self.assertIsInstance(got[0]["evidence_id"], int)
            self.assertEqual(got[0]["extraction_method"], "pdf_ocr_table")
            store.conn.close()

    def test_persistent_cache_prevents_second_adapter_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = PersistentSemanticCache(Path(tmp) / "semantic.sqlite3")
            calls = {"n": 0}

            def adapter(prompt, schema=None):
                calls["n"] += 1
                return json.dumps({"records": [{
                    "kind": "measurement", "fields": {"raw_value": "66.8"},
                    "evidence_key": "br_ev:1", "evidence_quote": "66.8"}]}, ensure_ascii=False)

            r1 = run_br_model_assist(self.evidence, adapter, persistent_cache=cache,
                                     budget={"max_calls": 1}, model_name="cache_test_offline")
            r2 = run_br_model_assist(self.evidence, adapter, persistent_cache=cache,
                                     budget={"max_calls": 1}, model_name="cache_test_offline")
            self.assertEqual(calls["n"], 1)
            self.assertTrue(r2["cache_hit"])


if __name__ == "__main__":
    unittest.main()
