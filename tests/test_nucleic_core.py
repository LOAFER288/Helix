"""B1/B3/B7 核心单元测试：数据库不可变性、序列精确校验、修饰词典与 QC。"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from nucleic.db import connect, integrity_check, init_db, insert_row, sha256_bytes, sha256_text
from nucleic.modifications import ModificationParser, build_dictionary
from nucleic.qc import build_grouping_map, can_transition, quality_grade, risk_tags, run_qc, training_admission
from nucleic.sequence import (analyze_sequence, reverse_complement_edit_distance,
                              sequence_fingerprint, strip_modification_notation)
from nucleic.store import Store


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "n.sqlite3"
        self.store = Store(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_schema_and_integrity(self):
        info = integrity_check(self.db)
        self.assertEqual(info["integrity"], "ok")
        self.assertEqual(info["foreign_key_violations"], [])
        self.assertEqual(info["schema_version"], 4)
        for table in ("patent_family", "patent_publication", "source_version", "evidence",
                      "gene", "transcript", "compound", "compound_revision", "strand",
                      "mod_annotation", "experiment", "measurement", "relation",
                      "observation_evidence", "review_event", "revision_history",
                      "qc_issue", "extraction_profile", "extraction_task", "task_step",
                      "task_log", "release", "release_member", "export_run"):
            self.assertIn(table, info["counts"])
        self.assertEqual(init_db(self.db)["applied"], [])

    def test_raw_immutability_triggers(self):
        src = self.store.register_source({
            "publication_id": None, "role": "pdf_body", "source_namespace": "test",
            "sha256": "a" * 64, "byte_size": 10, "media_type": "application/pdf",
        })
        with self.assertRaises(sqlite3.IntegrityError):
            with connect(self.db) as conn:
                conn.execute("UPDATE source_version SET sha256=? WHERE id=?", ("b" * 64, src))
        ev = self.store.add_evidence(src, raw_text="原始文本", extraction_method="test")
        with self.assertRaises(sqlite3.IntegrityError):
            with connect(self.db) as conn:
                conn.execute("UPDATE evidence SET raw_text=? WHERE evidence_key=?", ("改写", ev))
        replay = self.store.replay_evidence(ev)
        self.assertTrue(replay["checksum_ok"])
        self.assertEqual(replay["raw_text"], "原始文本")

    def test_status_machine_requires_review_before_publish(self):
        self.assertFalse(can_transition("candidate", "approved"))
        self.assertFalse(can_transition("normalized", "published"))
        self.assertTrue(can_transition("normalized", "pending_review"))
        self.assertTrue(can_transition("pending_review", "approved"))
        self.assertTrue(can_transition("approved", "published"))

    def test_review_blocked_by_qc_and_release_requires_approval(self):
        src_file = Path(self.tmp.name) / "seed.txt"
        src_file.write_text("seed evidence D1 AUGCUU", encoding="utf-8")
        with connect(self.db) as conn:
            pub_id = insert_row(conn, "patent_publication", {"authority": "CN", "publication_number": "CN111111111A"})
            comp_id = insert_row(conn, "compound", {"publication_id": pub_id, "source_compound_id": "D1"})
            rev_id = insert_row(conn, "compound_revision", {
                "compound_id": comp_id, "status": "normalized",
                "created_at": "2026-12-19T00:00:00Z"})
            sid = insert_row(conn, "strand", {"compound_revision_id": rev_id, "role": "antisense",
                                              "raw_sequence": "AUGCUU", "normalized_sequence": "AUGCUU",
                                              "created_at": "2026-12-19T00:00:00Z"})
            src = insert_row(conn, "source_version", {
                "publication_id": pub_id, "role": "pdf_body", "source_namespace": "test",
                "path_ref": str(src_file), "sha256": sha256_bytes(src_file.read_bytes()),
                "byte_size": src_file.stat().st_size, "media_type": "text/plain",
                "license_status": "public_patent", "access_status": "local_restricted",
                "media_type": "text/plain", "acquired_at": "2026-12-19T00:00:00Z"})
            ev = insert_row(conn, "evidence", {
                "source_version_id": src, "evidence_key": "core_seed",
                "raw_text": "seed evidence D1 AUGCUU", "raw_text_sha256": sha256_text("seed evidence D1 AUGCUU"),
                "extraction_method": "plain_text_file", "parser_version": "v", "confidence": "native",
                "created_at": "2026-12-19T00:00:00Z"})
            insert_row(conn, "observation_evidence", {"evidence_id": ev, "entity_type": "strand",
                                                      "entity_id": sid, "field_path": "raw_sequence",
                                                      "role": "supports"})
            insert_row(conn, "relation", {
                "from_type": "compound_revision", "from_id": rev_id, "to_type": "strand",
                "to_id": sid, "relation_type": "compound_seqid", "match_basis": "seed",
                "match_method": "unit_test", "status": "confirmed", "evidence_id": ev,
                "created_at": "2026-12-19T00:00:00Z"})
            insert_row(conn, "qc_issue", {"entity_type": "compound_revision", "entity_id": rev_id,
                                          "rule_id": "TEST", "severity": "blocker", "message": "blocked",
                                          "created_at": "2026-12-19T00:00:00Z"})
        with self.assertRaises(ValueError):
            self.store.review(entity_type="compound_revision", entity_id=rev_id,
                              reviewer="owner", decision="approve")
        with connect(self.db) as conn:
            conn.execute("UPDATE qc_issue SET status='resolved' WHERE entity_id=?", (rev_id,))
        self.store.set_status("compound_revision", rev_id, "pending_review")
        self.store.review(entity_type="compound_revision", entity_id=rev_id,
                          reviewer="owner", decision="approve", reason="verified")
        with self.assertRaises(ValueError):
            self.store.create_release(release_tag="r1", approved_by="owner", basis="bad",
                                      entity_ids=[("strand", 9999)])
        rid = self.store.create_release(release_tag="r1", approved_by="owner", basis="ok",
                                        entity_ids=[("compound_revision", rev_id)])
        self.assertEqual(len(self.store.find("release_member", "release_id=?", (rid,))), 1)
        self.assertEqual(self.store.get("compound_revision", rev_id)["status"], "published")


class TestSequence(unittest.TestCase):
    def test_rna_dna_and_ambiguity_not_padding(self):
        rna = analyze_sequence("5'-AUGCUU-3'", declared_moltype="RNA")
        self.assertEqual(rna["polymer_type"], "RNA")
        self.assertEqual(rna["normalized_sequence"], "AUGCUU")
        self.assertEqual(rna["direction"], "5_to_3")
        dna = analyze_sequence("ATCGTTT", declared_moltype="DNA")
        self.assertEqual(dna["polymer_type"], "DNA")
        x = analyze_sequence("AUGCXU")
        self.assertIn("ABASIC_OR_UNKNOWN", [i["code"] for i in x["issues"]])
        self.assertNotIn("X", "AUGCU")  # 不自动删除或解释 X
        self.assertEqual(x["normalized_sequence"], "AUGCXU")

    def test_no_automatic_t_to_u_or_reverse(self):
        mixed = analyze_sequence("AUGCTU", declared_moltype="RNA", declared_direction="5_to_3")
        self.assertEqual(mixed["normalized_sequence"], "AUGCTU")
        self.assertTrue(any(s["kind"] == "t_to_u_candidate" for s in mixed["suggestions"]))
        rev = analyze_sequence("AUGC", declared_direction="3_to_5")
        self.assertEqual(rev["normalized_sequence"], "AUGC")
        self.assertEqual(rev["suggestions"][0]["proposal"], "CGUA")
        self.assertEqual(rev["suggestions"][0]["status"], "suggestion_pending_review")

    def test_unknown_char_and_ocr_uncertain(self):
        bad = analyze_sequence("AUG?ZU", source_kind="ocr_low_confidence")
        self.assertEqual(bad["status"], "invalid")
        codes = {i["code"] for i in bad["issues"]}
        self.assertIn("UNKNOWN_CHAR", codes)
        self.assertIn("OCR_LOW_CONFIDENCE", codes)

    def test_complementarity_only_for_relation_evidence(self):
        self.assertEqual(reverse_complement_edit_distance(
            "CAGUUAUGGUCCAUCAGCUUUCUAA", "UUAGAAAGCUGAUGGACCAUAACUG"), 0)
        self.assertIsNone(reverse_complement_edit_distance("AUGC", "UUUUUUUUUUUUUUU"))
        self.assertEqual(sequence_fingerprint("AUGCU"), sequence_fingerprint("AUGCT"))

    def test_strip_modification_notation_real_cmsirnadb(self):
        notation = "UmsUfsUmAmGmAf(-)hmpNA(C)CmAmAfGmGmAmGfAmAfAmCmGmsGmsCm"
        plain = strip_modification_notation(notation)["plain_bases"]
        self.assertEqual(len(plain), 21)
        self.assertEqual(plain[:6], "UUUAGA")


class TestModifications(unittest.TestCase):
    def test_dictionary_fields_and_sources(self):
        terms = build_dictionary()
        self.assertGreater(len(terms), 40)
        self.assertTrue(all(t.raw_name and t.standard_id and t.category and t.rule_source
                            and t.dict_version and t.review_status for t in terms))
        sources = {t.rule_source for t in terms}
        self.assertTrue(any("CMsiRNAdb" in s for s in sources))
        self.assertTrue(any("FENNEC" in s for s in sources))

    def test_trie_longest_prefix_and_categories(self):
        parser = ModificationParser()
        res = parser.parse_notation("mCsAmGfUmsA", "CAGUA")
        self.assertEqual(res["plain_bases"], "CAGUA")
        self.assertEqual(res["coverage"], "match")
        cats = {a["category"] for a in res["annotations"]}
        self.assertIn("sugar", cats)
        self.assertIn("backbone", cats)
        self.assertTrue(all(0 <= a["position"] <= 5 for a in res["annotations"]))

    def test_unknown_modifier_preserved_and_mismatch_flagged(self):
        parser = ModificationParser()
        res = parser.parse_notation("mC?G", "CAG")
        self.assertEqual(res["status"], "needs_review")
        self.assertTrue(res["unknowns"])
        mismatch = parser.parse_notation("mCmA", "AAA")
        self.assertEqual(mismatch["coverage"], "mismatch")

    def test_cmsirnadb_official_notation_coverage(self):
        tsv = Path("E:/云端RAG智能体系统/output/milestone-b-research/CMsiRNA_data_update.tsv")
        if not tsv.exists():
            self.skipTest("official CMsiRNAdb TSV not present locally")
        import csv
        parser = ModificationParser()
        tot = ok = 0
        with tsv.open(encoding="utf-8") as f:
            for row in csv.DictReader(f, delimiter="\t"):
                for key, seq_key in (("Modifications_AntiSense_strand", "Antisense_seqence"),
                                     ("Modifications_sense_strand", "Sense_seqence")):
                    notation = row[key].strip()
                    seq = "".join(row[seq_key].split())
                    if not notation or not seq:
                        continue
                    tot += 1
                    if parser.parse_notation(notation, seq)["plain_bases"] == seq:
                        ok += 1
        self.assertGreaterEqual(ok / tot, 0.70, "确定性还原率低于已记录基线")


class TestQC(unittest.TestCase):
    def test_all_core_rules(self):
        issues = run_qc({"normalized_sequence": "AUGCX?", "declared_length": 99,
                         "direction": "unknown", "seq_id_conflict": True,
                         "mod_position_out_of_range": True, "unknown_modifiers": ["?"],
                         "raw_value": "abc12", "cell_line_raw": "", "concentration_raw": "",
                         "time_raw": "", "table_row_shift_risk": True, "family_duplicate": True,
                         "cross_source_duplicate": True, "relation_status": "conflict",
                         "evidence_confidence": "ocr_low_confidence"})
        codes = {i["rule_id"] for i in issues}
        for expected in ("ILLEGAL_SEQUENCE_CHAR", "ABASIC_OR_UNKNOWN_SYMBOL", "SEQUENCE_LENGTH_MISMATCH",
                         "DIRECTION_UNCERTAIN", "SEQ_ID_CONFLICT", "MOD_POSITION_OUT_OF_RANGE",
                         "UNKNOWN_MODIFICATION", "MEASUREMENT_PARSE_FAILED", "MISSING_EXPERIMENT_CONDITION",
                         "TABLE_ROW_SHIFT_RISK", "FAMILY_DUPLICATE", "CROSS_SOURCE_DUPLICATE",
                         "RELATION_CONFLICT", "OCR_UNTRUSTED"):
            self.assertIn(expected, codes)
        self.assertEqual(quality_grade(issues), "D_blocked")
        self.assertIn("SEQ_ID_CONFLICT", risk_tags(issues))

    def test_training_admission_and_grouping(self):
        base = {"normalized_sequence": "AUGCUU", "raw_mod_notation": "mA",
                "mod_annotations": [{"standard_code": "2OMe_A", "position": 1}], "target_gene": "AGT",
                "cell_line_raw": "HeLa", "concentration_raw": "10nM", "time_raw": "24h",
                "assay_definition": "RT-PCR", "numeric_value": 80.0, "evidence_id": "E1",
                "review_status": "approved", "qc_grade": "A_clean",
                "sequence_fingerprint": "fp1", "patent_family_id": "fam1"}
        self.assertTrue(training_admission(base)["admitted"])
        self.assertFalse(training_admission({**base, "review_status": "normalized"})["admitted"])
        self.assertFalse(training_admission({**base, "duplicate_risk": True})["admitted"])
        groups = build_grouping_map([base, {**base, "target_gene": "PCSK9"}])
        self.assertEqual(groups["sequence_similarity_group"]["fp1"], [0, 1])


if __name__ == "__main__":
    unittest.main()
