"""里程碑 B++ 专项测试：三个 P0 对抗、修饰口径、FENNEC 式工作流、混合语义预算与导出粒度。"""

from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nucleic.db import connect, insert_row, integrity_check, sha256_bytes, sha256_text
from nucleic.documents import (SEMANTIC_SCHEMA, semantic_extract_interface,
                               split_ocr_tables_by_caption)
from nucleic.evidence_gate import evaluate_evidence_gate
from nucleic.extraction import persist_candidates
from nucleic.io_excel import (CMSIRNADB_COLUMNS, _export_rows, build_cm_sirnadb_rows,
                              export_from_store, to_cm_sirnadb_row)
from nucleic.modifications import ABASIC_BASE_SYMBOL, ModificationParser, normalize_official_sequence
from nucleic.semantic_budget import PersistentSemanticCache, SemanticBudgetController, check_egress_authorization
from nucleic.store import Store
from nucleic.workflow import (SOURCE_PRIORITY, evidence_supports_duplex,
                              reconcile_sources, verify_relations)
from tests.test_milestone_b_plus import build_seed_raw_text, seed_compound


class TestP0StrandExport(unittest.TestCase):
    def test_sense_never_written_into_antisense_and_unknown_not_guessed(self):
        sense = to_cm_sirnadb_row({"strand_role": "sense", "raw_sequence": "CAGUA",
                                   "raw_mod_notation": "mCmAmGmUmA"})
        self.assertEqual(sense["Antisense_seqence"], "")
        self.assertEqual(sense["Sense_seqence"], "CAGUA")
        self.assertEqual(sense["Modifications_AntiSense_strand"], "")
        self.assertEqual(sense["Modifications_sense_strand"], "mCmAmGmUmA")
        self.assertEqual(sense["length_anti_sense_strand"], "")
        unknown = to_cm_sirnadb_row({"strand_role": "unknown", "raw_sequence": "AUGCU"})
        self.assertEqual(unknown["Antisense_seqence"], "")
        self.assertEqual(unknown["Sense_seqence"], "")
        anti = to_cm_sirnadb_row({"strand_role": "antisense", "raw_sequence": "AUGCU",
                                  "raw_mod_notation": "mAmUmGmCmU"})
        self.assertEqual(anti["Antisense_seqence"], "AUGCU")
        self.assertEqual(anti["Sense_seqence"], "")

    def test_duplex_pairing_requires_confirmed_evidence_in_formal_export(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            db = Path(tmp.name) / "n.sqlite3"
            store = Store(db)
            ids = seed_compound(store, db, status="approved", seq="AUGCUU")
            with connect(db) as conn:
                # 再建一条 sense 链但无已确认 duplex_pair 关系
                ev_seed_id = conn.execute("SELECT id FROM evidence WHERE evidence_key='ev_seed'").fetchone()["id"]
                ss = insert_row(conn, "strand", {
                    "compound_revision_id": ids["rev_id"], "role": "sense", "role_raw": None,
                    "raw_sequence": "AAGCAU", "normalized_sequence": "AAGCAU",
                    "normalized_direction": "5_to_3", "polymer_type": "RNA",
                    "created_at": "2026-12-20T00:00:00Z"})
                insert_row(conn, "observation_evidence", {
                    "evidence_id": ev_seed_id, "entity_type": "strand", "entity_id": ss,
                    "field_path": "raw_sequence", "role": "supports"})
                insert_row(conn, "relation", {
                    "from_type": "compound_revision", "from_id": ids["rev_id"], "to_type": "strand",
                    "to_id": ss, "relation_type": "compound_seqid", "match_basis": "seq_id_no",
                    "match_method": "rule", "status": "confirmed", "evidence_id": ev_seed_id,
                    "created_at": "2026-12-20T00:00:00Z"})
                insert_row(conn, "review_event", {
                    "entity_type": "compound_revision", "entity_id": ids["rev_id"],
                    "reviewer": "owner", "reviewed_at": "2026-12-20T00:00:00Z",
                    "decision": "approve", "reason": "verified", "created_at": "2026-12-20T00:00:00Z"})
            # v0.7.2 收紧：修订内存在 sense+anti 但无已确认 duplex_pair 时，不再“丢弃正义链只导反义链”，
            # 而是整条修订拒绝正式导出（避免把不完整/未配对双链当作已核验双链数据发布）；候选仍保留在 raw 导出。
            gate = evaluate_evidence_gate(store, "compound_revision", ids["rev_id"])
            self.assertFalse(gate["ok"])
            self.assertTrue(any("duplex_pair" in f for f in gate["failures"]), gate["failures"])
            rows = build_cm_sirnadb_rows(store, kind="approved")
            self.assertEqual(rows, [])
            raw_rows = _export_rows(store, "raw")
            self.assertEqual(len(raw_rows), 2)
        finally:
            tmp.cleanup()

    def test_verified_duplex_pair_populates_sense_in_formal_export(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            db = Path(tmp.name) / "n.sqlite3"
            store = Store(db)
            ids = seed_compound(store, db, status="approved", seq="AUGCUU")
            with connect(db) as conn:
                ev_id = conn.execute("SELECT id FROM evidence WHERE evidence_key='ev_seed'").fetchone()["id"]
                ss = insert_row(conn, "strand", {
                    "compound_revision_id": ids["rev_id"], "role": "sense", "role_raw": None,
                    "raw_sequence": "AAGCAU", "normalized_sequence": "AAGCAU",
                    "normalized_direction": "5_to_3", "polymer_type": "RNA",
                    "created_at": "2026-12-20T00:00:00Z"})
                insert_row(conn, "observation_evidence", {
                    "evidence_id": ev_id, "entity_type": "strand", "entity_id": ss,
                    "field_path": "raw_sequence", "role": "supports"})
                insert_row(conn, "relation", {
                    "from_type": "compound_revision", "from_id": ids["rev_id"], "to_type": "strand",
                    "to_id": ss, "relation_type": "compound_seqid", "match_basis": "seq_id_no",
                    "match_method": "rule", "status": "confirmed", "evidence_id": ev_id,
                    "created_at": "2026-12-20T00:00:00Z"})
                insert_row(conn, "relation", {
                    "from_type": "strand", "from_id": ids["strand_id"], "to_type": "strand",
                    "to_id": ss, "relation_type": "duplex_pair", "status": "confirmed",
                    "match_basis": "reviewer_verified", "match_method": "reviewer_confirmed",
                    "evidence_id": ev_id, "created_at": "2026-12-20T00:00:00Z"})
                insert_row(conn, "review_event", {
                    "entity_type": "compound_revision", "entity_id": ids["rev_id"],
                    "reviewer": "owner", "reviewed_at": "2026-12-20T00:00:00Z",
                    "decision": "approve", "reason": "verified", "created_at": "2026-12-20T00:00:00Z"})
            rows = build_cm_sirnadb_rows(store, kind="approved")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["Antisense_seqence"], "AUGCUU")
            self.assertEqual(rows[0]["Sense_seqence"], "AAGCAU")
            info = export_from_store(store, kind="approved",
                                     out_path=Path(tmp.name) / "out.tsv", format_name="cm_sirnadb_tsv")
            self.assertEqual(info["row_count"], 1)  # 不得二次映射造成重复行
            with (Path(tmp.name) / "out.tsv").open(encoding="utf-8-sig") as f:
                exported = list(csv.DictReader(f, delimiter="\t"))
            self.assertEqual(len(exported), 1)
            self.assertEqual(exported[0]["Sense_seqence"], "AAGCAU")
        finally:
            tmp.cleanup()


class TestP0MultiMeasurementExport(unittest.TestCase):
    def test_one_compound_multi_strand_multi_experiment_all_measurements_kept(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            db = Path(tmp.name) / "n.sqlite3"
            store = Store(db)
            ids = seed_compound(store, db, status="approved", value="85.2")
            with connect(db) as conn:
                insert_row(conn, "review_event", {
                    "entity_type": "compound_revision", "entity_id": ids["rev_id"],
                    "reviewer": "owner", "reviewed_at": "2026-12-20T00:00:00Z",
                    "decision": "approve", "reason": "verified", "created_at": "2026-12-20T00:00:00Z"})
                ss = insert_row(conn, "strand", {
                    "compound_revision_id": ids["rev_id"], "role": "sense",
                    "raw_sequence": "AAGCAU", "normalized_sequence": "AAGCAU",
                    "created_at": "2026-12-20T00:00:00Z"})
                ev_id = conn.execute("SELECT id FROM evidence WHERE evidence_key='ev_seed'").fetchone()["id"]
                src_id = conn.execute("SELECT source_version_id FROM evidence WHERE id=?", (ev_id,)).fetchone()[0]
                insert_row(conn, "observation_evidence", {"evidence_id": ev_id, "entity_type": "strand",
                                                          "entity_id": ss, "field_path": "raw_sequence",
                                                          "role": "supports"})
                insert_row(conn, "relation", {
                    "from_type": "compound_revision", "from_id": ids["rev_id"], "to_type": "strand",
                    "to_id": ss, "relation_type": "compound_seqid", "match_basis": "seq_id_no",
                    "match_method": "rule", "status": "confirmed", "evidence_id": ev_id,
                    "created_at": "2026-12-20T00:00:00Z"})
                insert_row(conn, "relation", {
                    "from_type": "strand", "from_id": ids["strand_id"], "to_type": "strand",
                    "to_id": ss, "relation_type": "duplex_pair", "status": "confirmed",
                    "match_basis": "duplex_verified", "match_method": "reviewer_verified",
                    "evidence_id": ev_id, "created_at": "2026-12-20T00:00:00Z"})

                def mk_ev(key: str, text: str) -> int:
                    # 每条独立证据对应独立可重放文本文件，严禁拿同一段无关可重放文本顶替不同字段值；
                    # 复用当前 conn 避免外层未提交写事务与内层连接产生 SQLite 写锁冲突
                    fp = Path(db).parent / f"{key}.txt"
                    fp.write_text(text, encoding="utf-8")
                    s_id = insert_row(conn, "source_version", {
                        "publication_id": ids["pub_id"], "role": "pdf_body", "source_namespace": "test_fragment",
                        "path_ref": str(fp), "sha256": sha256_bytes(fp.read_bytes()),
                        "byte_size": fp.stat().st_size, "media_type": "text/plain",
                        "license_status": "public_patent", "access_status": "local_restricted",
                        "acquired_at": "2026-12-20T00:00:00Z", "created_at": "2026-12-20T00:00:00Z"})
                    return insert_row(conn, "evidence", {
                        "source_version_id": s_id, "evidence_key": key, "raw_text": text,
                        "raw_text_sha256": sha256_text(text), "extraction_method": "plain_text_file",
                        "parser_version": "helix-patent-parser/0.1.0", "confidence": "native",
                        "created_at": "2026-12-20T00:00:00Z"})

                for idx, (cell, conc, tm, vals) in enumerate([
                        ("Hep3B", "10nM", "24h", ["90.1", "88.4"]),
                        ("Huh7", "50nM", "48h", ["71.5", "69.0", "66.2"])]):
                    eid = insert_row(conn, "experiment", {
                        "compound_revision_id": ids["rev_id"], "cell_line_raw": cell,
                        "concentration_raw": conc, "time_raw": tm, "assay_method_raw": "qPCR",
                        "status": "normalized", "created_at": "2026-12-20T00:00:00Z"})
                    cond_ev = mk_ev(f"ev_cond_{idx}", f"D1 {cell} {conc} {tm} qPCR {' '.join(vals)}")
                    insert_row(conn, "observation_evidence", {"evidence_id": cond_ev, "entity_type": "experiment",
                                                              "entity_id": eid, "field_path": "experiment_conditions",
                                                              "role": "supports"})
                    first_m_ev = None
                    for j, v in enumerate(vals):
                        mid = insert_row(conn, "measurement", {
                            "experiment_id": eid, "raw_metric_name": "Inhibition", "raw_value": v,
                            "raw_unit": "%", "metric_type": "silencing_percent",
                            "numeric_value": float(v), "unit": "%", "status": "normalized",
                            "created_at": "2026-12-20T00:00:00Z"})
                        m_ev = mk_ev(f"ev_m_{idx}_{j}", f"D1 {cell} {conc} {tm} Inhibition {v}%")
                        first_m_ev = first_m_ev or m_ev
                        insert_row(conn, "observation_evidence", {"evidence_id": m_ev,
                                                                  "entity_type": "measurement",
                                                                  "entity_id": mid, "field_path": "raw_value",
                                                                  "role": "supports"})
                    insert_row(conn, "relation", {
                        "from_type": "strand", "from_id": ids["strand_id"], "to_type": "experiment",
                        "to_id": eid, "relation_type": "compound_measurement", "match_basis": "verified",
                        "match_method": "reviewer_verified", "status": "confirmed", "evidence_id": first_m_ev,
                        "created_at": "2026-12-20T00:00:00Z"})
            rows = _export_rows(store, "approved")
            # 2 条链 × 6 条测量（每条链都对应全部测量，不覆盖、不合并跨条件）
            self.assertEqual(len(rows), 12)
            values = {r["effective_raw_value"] for r in rows}
            self.assertEqual(values, {"85.2", "90.1", "88.4", "71.5", "69.0", "66.2"})
            conds = {(r["cell_line"], r["concentration_raw"], r["time_raw"], r["effective_raw_value"])
                     for r in rows}
            self.assertEqual(len(conds), 6)
            self.assertTrue(all(r["export_grain"] == "strand_x_measurement" for r in rows))
            self.assertTrue(all(r["reviewer"] == "owner" for r in rows))
            # 候选/异常导出也保留粒度字段，正式导出才要求闸门
            self.assertTrue(all("export_grain" in r for r in _export_rows(store, "raw")))
            self.assertTrue(all("export_grain" in r for r in _export_rows(store, "exceptions")))
        finally:
            tmp.cleanup()


class TestP0EvidenceGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "n.sqlite3"
        self.store = Store(self.db)
        self.ids = seed_compound(self.store, self.db, status="normalized")
        with connect(self.db) as conn:
            insert_row(conn, "review_event", {
                "entity_type": "compound_revision", "entity_id": self.ids["rev_id"],
                "reviewer": "owner", "reviewed_at": "2026-12-20T00:00:00Z",
                "decision": "approve", "reason": "verified", "created_at": "2026-12-20T00:00:00Z"})

    def tearDown(self):
        self.tmp.cleanup()

    def _status(self, status):
        with connect(self.db) as conn:
            conn.execute("UPDATE compound_revision SET status=? WHERE id=?", (status, self.ids["rev_id"]))

    def test_direct_status_bypass_and_unverified_approved_rejected(self):
        with self.assertRaises(ValueError):
            self.store.set_status("compound_revision", self.ids["rev_id"], "approved")
        with self.assertRaises(ValueError):
            self.store.set_status("compound_revision", self.ids["rev_id"], "published")
        with self.assertRaises(ValueError):
            self.store.create_release(release_tag="r", approved_by="owner", basis="x",
                                      entity_ids=[("compound_revision", self.ids["rev_id"])])
        with connect(self.db) as conn:
            conn.execute("DELETE FROM observation_evidence WHERE entity_type='measurement'")
        self._status("approved")
        self.assertFalse(evaluate_evidence_gate(self.store, "compound_revision", self.ids["rev_id"])["ok"])
        out = Path(self.tmp.name) / "approved.tsv"
        info = export_from_store(self.store, kind="approved", out_path=out, format_name="helix_generic")
        self.assertEqual(info["row_count"], 0)  # approved 标记本身不足以导出正式数据

    def test_original_missing_changed_and_revoked_license_block_approval(self):
        src_file = Path(self.tmp.name) / "seed_source.txt"
        src_file.write_text("TAMPERED", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.review(entity_type="compound_revision", entity_id=self.ids["rev_id"],
                              reviewer="owner", decision="approve")
        src_file.write_text(build_seed_raw_text(), encoding="utf-8")
        self.store.set_status("compound_revision", self.ids["rev_id"], "pending_review")
        self.store.review(entity_type="compound_revision", entity_id=self.ids["rev_id"],
                          reviewer="owner", decision="approve")
        # 追加一个许可被撤回的来源及其证据，闸门应拒绝发布（source_version 本身不可变）
        revoked_src = self.store.register_source({
            "publication_id": None, "role": "pdf_body", "source_namespace": "revoked_test",
            "path_ref": str(src_file), "sha256": sha256_bytes(src_file.read_bytes()),
            "byte_size": src_file.stat().st_size, "media_type": "text/plain",
            "license_status": "revoked", "access_status": "local_restricted"})
        bad_key = self.store.add_evidence(revoked_src, raw_text=build_seed_raw_text(),
                                          extraction_method="plain_text_file")
        with connect(self.db) as conn:
            ev_id = conn.execute("SELECT id FROM evidence WHERE evidence_key=?", (bad_key,)).fetchone()["id"]
            sid = conn.execute("SELECT id FROM strand LIMIT 1").fetchone()["id"]
            conn.execute("DELETE FROM observation_evidence WHERE entity_type='strand' AND entity_id=?", (sid,))
            insert_row(conn, "observation_evidence", {"evidence_id": ev_id, "entity_type": "strand",
                                                      "entity_id": sid, "role": "supports"})
        with self.assertRaises(ValueError):
            self.store.create_release(release_tag="r", approved_by="owner", basis="x",
                                      entity_ids=[("compound_revision", self.ids["rev_id"])])
        self.assertIn("source_authorization", ";".join(
            evaluate_evidence_gate(self.store, "compound_revision", self.ids["rev_id"])["failures"]))

    def test_missing_field_evidence_and_relation_conflict_block_approval(self):
        with connect(self.db) as conn:
            conn.execute("DELETE FROM observation_evidence WHERE entity_type='measurement'")
        with self.assertRaises(ValueError):
            self.store.review(entity_type="compound_revision", entity_id=self.ids["rev_id"],
                              reviewer="owner", decision="approve")
        with connect(self.db) as conn:
            ev = conn.execute("SELECT id FROM evidence WHERE evidence_key='ev_seed'").fetchone()["id"]
            m = conn.execute("SELECT id FROM measurement").fetchone()["id"]
            insert_row(conn, "observation_evidence", {"evidence_id": ev, "entity_type": "measurement",
                                                      "entity_id": m, "role": "supports"})
            conn.execute("UPDATE relation SET status='conflict'")
        with self.assertRaises(ValueError):
            self.store.review(entity_type="compound_revision", entity_id=self.ids["rev_id"],
                              reviewer="owner", decision="approve")
        # 阻塞性 QC 同样拒绝
        with connect(self.db) as conn:
            conn.execute("UPDATE relation SET status='confirmed'")
            insert_row(conn, "qc_issue", {"entity_type": "compound_revision",
                                          "entity_id": self.ids["rev_id"], "rule_id": "TEST_BLOCKER",
                                          "severity": "blocker", "message": "blocked",
                                          "created_at": "2026-12-20T00:00:00Z"})
        with self.assertRaises(ValueError):
            self.store.review(entity_type="compound_revision", entity_id=self.ids["rev_id"],
                              reviewer="owner", decision="approve")


class TestModificationMetricIntegrity(unittest.TestCase):
    def test_no_tu_or_terminal_overhang_widening_and_abasic_distinct(self):
        parser = ModificationParser()
        self.assertEqual(ABASIC_BASE_SYMBOL, "X")
        self.assertEqual(parser.parse_notation("mUfUdTdT")["plain_bases"], "UUTT")
        self.assertNotEqual(parser.parse_notation("mUfUdTdT")["plain_bases"],
                            normalize_official_sequence("UUUU", notation="mUfUdTdT"))
        self.assertNotEqual(parser.parse_notation("mCAbmU")["plain_bases"],
                            parser.parse_notation("mCAmU")["plain_bases"])
        self.assertEqual(parser.parse_notation("mCAbmU")["plain_bases"], "CXU")
        self.assertEqual(normalize_official_sequence("CAGUU(invAb)", notation="mCmAmGmUfU(invAb)"), "CAGUU")


class TestFennecStyleWorkflow(unittest.TestCase):
    def test_source_priority_conflict_kept_without_override(self):
        bundle = {"sequences": [
            {"seq_id_no": 1, "normalized_sequence": "AUGCUU", "evidence_key": "e1",
             "extraction_method": "st26_xml"},
            {"seq_id_no": 1, "normalized_sequence": "AUGCUA", "evidence_key": "e2",
             "extraction_method": "publisher_html_parse"},
        ], "measurements": []}
        report = reconcile_sources(bundle, mode="hybrid")
        self.assertEqual(report["conflicts"], 1)
        self.assertEqual(bundle["sequences"][0]["source_priority"], 1)
        self.assertGreater(bundle["sequences"][1]["source_priority"], 0)
        self.assertEqual(bundle["source_conflicts"][0]["resolution"], "kept_all_sources_no_auto_override")

    def test_ocr_single_page_multi_table_split(self):
        def line(text, x, y):
            return {"text": text, "bbox": [x, y, x + 60, y + 12], "score": 0.9}
        lines = [
            line("Table 1", 10, 10),
            line("Compound", 10, 30), line("10nM", 100, 30), line("24h", 180, 30),
            line("D1", 10, 50), line("85%", 100, 50), line("90%", 180, 50),
            line("D2", 10, 70), line("70%", 100, 70), line("75%", 180, 70),
            line("Table 2", 10, 120),
            line("Cell", 10, 140), line("50nM", 100, 140), line("48h", 180, 140),
            line("D3", 10, 160), line("60%", 100, 160), line("65%", 180, 160),
            line("D4", 10, 180), line("55%", 100, 180), line("58%", 180, 180),
        ]
        tables = split_ocr_tables_by_caption(lines, page_no=5, cache_key="k")
        self.assertEqual(len(tables), 2)
        self.assertEqual([t["caption_no"] for t in tables], [1, 2])
        self.assertTrue(all(t["cells"] and t["cells"][0][0]["bbox"] for t in tables))
        self.assertNotEqual(tables[0]["table_id"], tables[1]["table_id"])

    def test_duplex_verification_requires_explicit_evidence_and_complementarity(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            store = Store(Path(tmp.name) / "n.sqlite3")
            src = store.register_source({"publication_id": None, "role": "pdf_body",
                                         "source_namespace": "test", "sha256": sha256_bytes(b"x"),
                                         "byte_size": 1, "media_type": "text/plain"})
            key = store.add_evidence(src, raw_text="Duplex: sense SEQ ID NO:1 and antisense SEQ ID NO:2",
                                     extraction_method="plain_text_file")
            ok, basis = evidence_supports_duplex(store, evidence_key=key,
                                                 seq_a="CAGUA", seq_b="UACUG")
            self.assertTrue(ok)
            self.assertIn("complementarity", basis)
            bad, reason = evidence_supports_duplex(store, evidence_key=key,
                                                   seq_a="CAGUA", seq_b="AAAAAAAAAA")
            self.assertFalse(bad)
        finally:
            tmp.cleanup()


class TestSemanticBudgetControls(unittest.TestCase):
    def test_egress_authorization_cost_cap_and_persistent_cache(self):
        ok, _ = check_egress_authorization(egress_authorized=False,
                                           source_licenses=["public_patent"], endpoint="https://api.deepseek.com")
        self.assertFalse(ok)
        ok, _ = check_egress_authorization(egress_authorized=True,
                                           source_licenses=["restricted_private"], endpoint="https://api.deepseek.com")
        self.assertFalse(ok)
        ctrl = SemanticBudgetController(max_calls=2, max_input_tokens=1000, cost_cap_cny=0.0005)
        self.assertTrue(ctrl.can_call(estimated_input_tokens=100))
        ctrl.record(input_tokens=100, output_tokens=100)
        self.assertFalse(ctrl.can_call(estimated_input_tokens=100))  # 金额上限拦截
        self.assertGreater(ctrl.cost_cny, 0)
        tmp = tempfile.TemporaryDirectory()
        try:
            cache = PersistentSemanticCache(Path(tmp.name) / "semantic.sqlite3")
            cache.put("k", {"status": "ok", "records": []}, input_tokens=5, output_tokens=3, cost_cny=0.001)
            self.assertEqual(cache.get("k")["status"], "ok")
            self.assertEqual(cache.summary()["entries"], 1)
        finally:
            tmp.cleanup()

    def test_cancel_check_blocks_call(self):
        called = []
        res = semantic_extract_interface(
            [{"evidence_key": "e1", "raw_text": "D1 inhibited 22.5% in Hep3B."}],
            lambda p, s: called.append(1) or json.dumps({"records": []}),
            budget={"max_calls": 3}, cache={}, cancel_check=lambda: True)
        self.assertEqual(res["status"], "cancelled")
        self.assertEqual(called, [])


class TestIdempotentReimport(unittest.TestCase):
    def test_same_original_reimport_reuses_source_and_advances_revision(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            db = Path(tmp.name) / "n.sqlite3"
            store = Store(db)
            src = {"role": "pdf_body", "source_namespace": "patent_office",
                   "media_type": "application/pdf", "license_status": "public_patent",
                   "access_status": "local_restricted"}
            first = store.register_source(src, raw_bytes=b"same-patent-original")
            second = store.register_source(src, raw_bytes=b"same-patent-original")
            self.assertEqual(first, second)
            ev_key = store.add_evidence(first, raw_text="AUGCUU",
                                        extraction_method="plain_text_file")
            with connect(db) as conn:
                pub = insert_row(conn, "patent_publication", {
                    "authority": "CN", "publication_number": "CN999999998A"})
            bundle = {
                "publication_id": pub, "sequences": [{
                    "compound_id": "D1", "raw_sequence": "AUGCUU",
                    "normalized_sequence": "AUGCUU", "direction": "5_to_3",
                    "polymer_type": "RNA", "qc_grade": "A_clean", "risk_tags": [],
                    "source_version_id": first, "evidence_key": ev_key,
                    "mod_result": {"annotations": []}, "qc_issues": [],
                }], "measurements": [], "relations": [], "table_issues": [],
                "source_conflicts": [],
            }
            c1 = persist_candidates(store, bundle)
            c2 = persist_candidates(store, bundle)
            self.assertEqual(c1["strand"], c2["strand"])
            self.assertEqual(c1["compound"], 1)
            self.assertEqual(c2["compound"], 0)
            with connect(db) as conn:
                revs = [r["revision_no"] for r in conn.execute(
                    "SELECT revision_no FROM compound_revision ORDER BY revision_no")]
            self.assertEqual(revs, [1, 2])
            self.assertEqual(integrity_check(db)["integrity"], "ok")
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
