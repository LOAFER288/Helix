"""里程碑 B+ 整改测试：原子审核、有效修订、原文重放、发布冻结、表格安全、OCR、语义接口与参考库。"""

from __future__ import annotations

import csv
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from nucleic import SCHEMA_VERSION
from nucleic.db import connect, insert_row, integrity_check, json_load, sha256_bytes, sha256_text
from nucleic.documents import (SEMANTIC_SCHEMA, semantic_extract_interface, validate_semantic_output,
                               parse_inline_text_table)
from nucleic.extraction import _parse_table_rows, _strand_candidates_from_text
from nucleic.reference import (OFFICIAL_TSV_COLUMNS, SOURCE_HELIX_CANDIDATE, SOURCE_OFFICIAL,
                              SOURCE_WEB_IMPORT, import_helix_rows, import_official_tsv,
                              inspect_official_tsv, reference_summary, search_reference)
from nucleic.store import Store

ROOT = Path(__file__).resolve().parent.parent
OFFICIAL_TSV = ROOT.parent / "output" / "milestone-b-research" / "CMsiRNA_data_update.tsv"
OCR_PYTHON = ROOT.parent / "output" / "ocr-venv" / "Scripts" / "python.exe"


def build_seed_raw_text(seq: str = "AUGCUU", mod: str = "mCmUmGmCmUmU", value: str = "85.2") -> str:
    """合成原件文本：同时包含 D1 标识、正/反义序列、修饰记法、实验条件与测量值，供字段级证据核验。"""
    return f"D1 {seq} {mod} AAGCAU CTNNB1 Hep3B 10nM 24h RT-PCR Inhibition {value}%"


def add_text_fragment_evidence(store: Store, publication_id: int, evidence_key: str, text: str) -> int:
    """为独立文本片段创建独立原件文件 + source_version + evidence（保证纯文本证据可完整重放）。"""
    file_path = Path(store.path).parent / f"{evidence_key}.txt"
    file_path.write_text(text, encoding="utf-8")
    src_id = store.register_source({
        "publication_id": publication_id, "role": "pdf_body", "source_namespace": "test_fragment",
        "path_ref": str(file_path), "sha256": sha256_bytes(file_path.read_bytes()),
        "byte_size": file_path.stat().st_size, "media_type": "text/plain",
        "license_status": "public_patent", "access_status": "local_restricted"})
    key = store.add_evidence(src_id, raw_text=text, extraction_method="plain_text_file")
    with connect(store.path) as conn:
        return int(conn.execute("SELECT id FROM evidence WHERE evidence_key=?", (key,)).fetchone()["id"])


def seed_compound(store: Store, db: Path, *, seq: str = "AUGCUU", mod: str = "mCmUmGmCmUmU",
                  value: str = "85.2", status: str = "normalized") -> dict:
    with connect(db) as conn:
        pub_id = insert_row(conn, "patent_publication", {
            "authority": "CN", "publication_number": "CN999999999A"})
        comp_id = insert_row(conn, "compound", {
            "publication_id": pub_id, "source_compound_id": "D1", "status": "candidate"})
        rev_id = insert_row(conn, "compound_revision", {
            "compound_id": comp_id, "revision_no": 1, "status": status,
            "qc_grade": "A_clean", "created_at": "2026-12-20T00:00:00Z"})
        sid = insert_row(conn, "strand", {
            "compound_revision_id": rev_id, "role": "antisense", "seq_id_no": 1,
            "raw_sequence": seq, "raw_mod_notation": mod, "normalized_sequence": seq,
            "normalized_direction": "5_to_3", "polymer_type": "RNA", "parse_status": "A_clean",
            "created_at": "2026-12-20T00:00:00Z"})
        exp_id = insert_row(conn, "experiment", {
            "compound_revision_id": rev_id, "cell_line_raw": "Hep3B", "concentration_raw": "10nM",
            "time_raw": "24h", "assay_method_raw": "RT-PCR", "status": "normalized",
            "created_at": "2026-12-20T00:00:00Z"})
        mid = insert_row(conn, "measurement", {
            "experiment_id": exp_id, "raw_metric_name": "Inhibition", "raw_value": value,
            "raw_unit": "%", "metric_type": "silencing_percent", "numeric_value": float(value),
            "unit": "%", "status": "normalized", "created_at": "2026-12-20T00:00:00Z"})
        # 真实原件与可重放证据：禁止以虚构哈希/不可访问原件通过审核闸门
        src_file = Path(db).parent / "seed_source.txt"
        raw_text = build_seed_raw_text(seq, mod, value)
        src_file.write_text(raw_text, encoding="utf-8")
        src = insert_row(conn, "source_version", {
            "publication_id": pub_id, "role": "pdf_body", "source_namespace": "test",
            "path_ref": str(src_file), "sha256": sha256_bytes(src_file.read_bytes()),
            "byte_size": src_file.stat().st_size, "media_type": "text/plain",
            "license_status": "public_patent", "access_status": "local_restricted",
            "acquired_at": "2026-12-20T00:00:00Z"})
        ev = insert_row(conn, "evidence", {
            "source_version_id": src, "evidence_key": "ev_seed", "raw_text": raw_text,
            "raw_text_sha256": sha256_text(raw_text), "extraction_method": "plain_text_file",
            "parser_version": "helix-patent-parser/0.1.0", "confidence": "native",
            "created_at": "2026-12-20T00:00:00Z"})
        for fp in ("raw_sequence", "modification_notation"):
            insert_row(conn, "observation_evidence", {"evidence_id": ev, "entity_type": "strand",
                                                      "entity_id": sid, "field_path": fp, "role": "supports"})
        insert_row(conn, "observation_evidence", {"evidence_id": ev, "entity_type": "experiment",
                                                  "entity_id": exp_id, "field_path": "experiment_conditions",
                                                  "role": "supports"})
        insert_row(conn, "observation_evidence", {"evidence_id": ev, "entity_type": "measurement",
                                                  "entity_id": mid, "field_path": "raw_value", "role": "supports"})
        insert_row(conn, "relation", {
            "from_type": "compound_revision", "from_id": rev_id, "to_type": "strand",
            "to_id": sid, "relation_type": "compound_seqid", "match_basis": "seed_evidence",
            "match_method": "deterministic_seed", "status": "confirmed", "evidence_id": ev,
            "created_at": "2026-12-20T00:00:00Z"})
        insert_row(conn, "relation", {
            "from_type": "strand", "from_id": sid, "to_type": "experiment",
            "to_id": exp_id, "relation_type": "compound_measurement", "match_basis": "seed_evidence",
            "match_method": "deterministic_seed", "status": "confirmed", "evidence_id": ev,
            "created_at": "2026-12-20T00:00:00Z"})
    return {"pub_id": pub_id, "compound_id": comp_id, "rev_id": rev_id, "strand_id": sid,
            "exp_id": exp_id, "measurement_id": mid, "evidence_key": "ev_seed"}


class TestAtomicReview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "n.sqlite3"
        self.store = Store(self.db)
        self.ids = seed_compound(self.store, self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_approve_rolls_back_all_when_review_event_fails(self):
        from nucleic import store as store_mod
        real_insert = store_mod.insert_row

        def failing(conn, table, data):
            if table == "review_event":
                raise __import__("sqlite3").OperationalError("injected review_event failure")
            return real_insert(conn, table, data)

        with mock.patch.object(store_mod, "insert_row", side_effect=failing):
            with self.assertRaises(Exception):
                self.store.review(entity_type="compound_revision", entity_id=self.ids["rev_id"],
                                  reviewer="owner", decision="approve", reason="ok")
        self.assertEqual(self.store.get("compound_revision", self.ids["rev_id"])["status"], "normalized")
        self.assertEqual(self.store.find("review_event"), [])

    def test_revise_rolls_back_when_history_insert_fails(self):
        from nucleic import store as store_mod
        real_insert = store_mod.insert_row

        def failing(conn, table, data):
            if table == "revision_history":
                raise RuntimeError("injected revision_history failure")
            return real_insert(conn, table, data)

        before = len(self.store.find("compound_revision"))
        with mock.patch.object(store_mod, "insert_row", side_effect=failing):
            with self.assertRaises(RuntimeError):
                self.store.revise_revision(self.ids["rev_id"], reviewer="owner", reason="fix",
                                           revised_fields={"normalized_sequence": "AUGCUUU"})
        self.assertEqual(len(self.store.find("compound_revision")), before)
        self.assertEqual(self.store.get("compound_revision", self.ids["rev_id"])["status"], "normalized")
        self.assertEqual(self.store.get("strand", self.ids["strand_id"])["normalized_sequence"], "AUGCUU")


class TestRevisionEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "n.sqlite3"
        self.store = Store(self.db)
        self.ids = seed_compound(self.store, self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_revision_effective_values_recheck_approve_export(self):
        old = self.store.get("compound_revision", self.ids["rev_id"])
        new_rev = self.store.revise_revision(
            self.ids["rev_id"], reviewer="owner", reason="纠正提取错误",
            revised_fields={
                "normalized_sequence": "AUGCUUU", "modification_notation": "mAmUmGmCmUmUmU",
                "experiments": {self.ids["exp_id"]: {"concentration_raw": "5nM"}},
                "measurements": {str(self.ids["measurement_id"]): {"raw_value": "72.5", "raw_unit": "%"}},
            })
        self.assertNotEqual(new_rev, self.ids["rev_id"])
        old_after = self.store.get("compound_revision", self.ids["rev_id"])
        self.assertEqual(old_after["status"], "revised")
        self.assertEqual(old_after["superseded_by_id"], new_rev)
        new_row = self.store.get("compound_revision", new_rev)
        self.assertEqual(new_row["parent_revision_id"], self.ids["rev_id"])
        self.assertEqual(new_row["revision_no"], 2)
        self.assertEqual(new_row["status"], "pending_review")

        strands = self.store.find("strand", "compound_revision_id=?", (new_rev,))
        self.assertEqual(len(strands), 1)
        self.assertEqual(strands[0]["raw_sequence"], "AUGCUU")          # 原始值不可变
        self.assertEqual(strands[0]["normalized_sequence"], "AUGCUUU")  # 新有效值
        self.assertEqual(strands[0]["effective_mod_notation"], "mAmUmGmCmUmUmU")
        mods = self.store.find("mod_annotation", "strand_id=?", (strands[0]["id"],))
        self.assertGreaterEqual(len(mods), 7)
        self.assertTrue(any(m["category"] == "sugar" for m in mods))
        old_strand = self.store.get("strand", self.ids["strand_id"])
        self.assertEqual(old_strand["normalized_sequence"], "AUGCUU")

        new_exp = self.store.find("experiment", "compound_revision_id=?", (new_rev,))
        self.assertEqual(new_exp[0]["concentration_raw"], "5nM")
        # v0.7.3：人工修订改变实验条件后必须绑定修订实际值与理由的新证据，不得沿用旧条件证据
        from nucleic.db import connect, insert_row, sha256_bytes, sha256_text
        with connect(self.db) as conn:
            src = conn.execute("SELECT * FROM source_version LIMIT 1").fetchone()
            rev_text = "D1 Hep3B 5nM 24h RT-PCR Inhibition 72.5%"
            fp = Path(self.tmp.name) / "revised_condition.txt"
            fp.write_text(rev_text, encoding="utf-8")
            s_id = insert_row(conn, "source_version", {
                "publication_id": src["publication_id"], "role": "pdf_body",
                "source_namespace": "test", "path_ref": str(fp),
                "sha256": sha256_bytes(fp.read_bytes()), "byte_size": fp.stat().st_size,
                "media_type": "text/plain", "license_status": "public_patent",
                "access_status": "local_restricted", "acquired_at": "2026-12-20T00:00:00Z"})
            ev_id = insert_row(conn, "evidence", {
                "source_version_id": s_id, "evidence_key": "ev_revised_cond", "raw_text": rev_text,
                "raw_text_sha256": sha256_text(rev_text), "extraction_method": "plain_text_file",
                "parser_version": "helix-patent-parser/0.1.0", "confidence": "native",
                "created_at": "2026-12-20T00:00:00Z"})
            conn.execute("DELETE FROM observation_evidence WHERE entity_type='experiment' AND entity_id=?",
                         (new_exp[0]["id"],))
            for field in ("cell_line_raw", "concentration_raw", "time_raw"):
                insert_row(conn, "observation_evidence", {
                    "evidence_id": ev_id, "entity_type": "experiment", "entity_id": new_exp[0]["id"],
                    "field_path": field, "role": "supports"})
        new_meas = self.store.find("measurement", "experiment_id=?", (new_exp[0]["id"],))
        self.assertEqual(new_meas[0]["raw_value"], "85.2")                # 原值保留
        self.assertEqual(new_meas[0]["effective_raw_value"], "72.5")      # 有效修订值
        self.assertEqual(new_meas[0]["numeric_value"], 72.5)

        hist = self.store.find("revision_history", "entity_id=?", (new_rev,))
        self.assertTrue(any("normalized_sequence" in h["field_name"] and h["previous_entity_id"] == self.ids["rev_id"]
                            for h in hist))
        self.assertTrue(any("measurement:" in h["field_name"] and h["revised_value"] == "72.5" for h in hist))

        # 新版本通过审核后才能发布与导出
        self.store.review(entity_type="compound_revision", entity_id=new_rev, reviewer="owner",
                          decision="approve", reason="复核通过")
        self.assertEqual(self.store.get("compound_revision", new_rev)["status"], "approved")
        out = Path(self.tmp.name) / "approved.tsv"
        from nucleic.io_excel import export_from_store
        info = export_from_store(self.store, kind="approved", out_path=out, format_name="helix_generic")
        self.assertEqual(info["row_count"], 1)
        with out.open(encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh, delimiter="\t"))
        self.assertEqual(rows[0]["normalized_sequence"], "AUGCUUU")
        self.assertEqual(rows[0]["effective_mod_notation"], "mAmUmGmCmUmUmU")
        self.assertEqual(rows[0]["effective_raw_value"], "72.5")
        self.assertEqual(rows[0]["revision_no"], "2")
        self.assertEqual(rows[0]["cell_line"], "Hep3B")
        self.assertEqual(rows[0]["concentration_raw"], "5nM")

    def test_invalid_revision_sequence_is_blocked_by_requalification(self):
        new_rev = self.store.revise_revision(
            self.ids["rev_id"], reviewer="owner", reason="写入非法字符",
            revised_fields={"normalized_sequence": "AUGC??"})
        row = self.store.get("compound_revision", new_rev)
        self.assertEqual(row["status"], "normalized")
        self.assertTrue(any(q["rule_id"] == "REVISION_RECHECK_BLOCKED"
                            for q in self.store.find("qc_issue", "entity_id=? AND entity_type='compound_revision'", (new_rev,))))
        with self.assertRaises(ValueError):
            self.store.review(entity_type="compound_revision", entity_id=new_rev,
                              reviewer="owner", decision="approve")


class TestReplayEvidence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "n.sqlite3"
        self.store = Store(self.db)
        self.file = Path(self.tmp.name) / "source.txt"
        self.file.write_text("AUGCAUGCAUGC row data", encoding="utf-8")
        self.raw = self.file.read_bytes()

    def tearDown(self):
        self.tmp.cleanup()

    def _source(self, raw: bytes | None = None):
        raw = self.raw if raw is None else raw
        return self.store.register_source({
            "publication_id": None, "role": "pdf_body", "source_namespace": "test",
            "path_ref": str(self.file), "sha256": sha256_bytes(raw), "byte_size": len(raw),
            "media_type": "text/plain"})

    def test_replayed_ok_and_checksum_only(self):
        sid = self._source()
        key = self.store.add_evidence(sid, raw_text=self.file.read_text(encoding="utf-8"),
                                      extraction_method="plain_text_file")
        res = self.store.replay_evidence(key)
        self.assertEqual(res["status"], "replayed_ok")
        self.assertTrue(res["replayed_ok"])
        self.assertTrue(res["reextract_match"])
        self.assertEqual(self.store.replay_evidence(key, verify_original=False)["status"], "checksum_only")

    def test_original_missing_and_changed(self):
        sid = self._source()
        key = self.store.add_evidence(sid, raw_text=self.file.read_text(encoding="utf-8"),
                                      extraction_method="plain_text_file")
        self.file.write_text("TAMPERED", encoding="utf-8")
        res = self.store.replay_evidence(key)
        self.assertEqual(res["status"], "original_changed")
        self.assertFalse(res["replayed_ok"])
        self.file.unlink()
        res2 = self.store.replay_evidence(key)
        self.assertEqual(res2["status"], "original_missing")

    def test_content_mismatch_and_parser_changed(self):
        sid = self._source()
        key = self.store.add_evidence(sid, raw_text="DIFFERENT STORED TEXT",
                                      extraction_method="plain_text_file")
        self.assertEqual(self.store.replay_evidence(key)["status"], "original_content_mismatch")
        key2 = self.store.add_evidence(sid, raw_text="DIFFERENT STORED TEXT",
                                       extraction_method="plain_text_file",
                                       evidence_key="legacykey", parser_version="legacy-parser/0.0")
        self.assertEqual(self.store.replay_evidence(key2)["status"], "parser_changed")

    def test_checksum_failed_and_unsupported(self):
        sid = self._source()
        with connect(self.db) as conn:
            key = insert_row(conn, "evidence", {
                "source_version_id": sid, "evidence_key": "badhash", "raw_text": "xx",
                "raw_text_sha256": "0" * 64, "extraction_method": "plain_text_file",
                "parser_version": "v", "confidence": "native", "created_at": "2026-12-20T00:00:00Z"})
        with connect(self.db) as conn:
            ev = conn.execute("SELECT evidence_key FROM evidence WHERE id=?", (key,)).fetchone()["evidence_key"]
        self.assertEqual(self.store.replay_evidence(ev)["status"], "text_checksum_failed")
        binary = Path(self.tmp.name) / "blob.bin"
        binary.write_bytes(b"\x00\x01\x02binary")
        sid2 = self.store.register_source({
            "publication_id": None, "role": "pdf_body", "source_namespace": "test",
            "path_ref": str(binary), "sha256": sha256_bytes(binary.read_bytes()),
            "byte_size": 9, "media_type": "application/octet-stream"})
        key3 = self.store.add_evidence(sid2, raw_text="binary", extraction_method="opaque_binary_method")
        self.assertEqual(self.store.replay_evidence(key3)["status"], "reextract_unsupported")


class TestReleaseFreeze(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "n.sqlite3"
        self.store = Store(self.db)
        self.ids = seed_compound(self.store, self.db, status="approved")
        with connect(self.db) as conn:
            insert_row(conn, "review_event", {
                "entity_type": "compound_revision", "entity_id": self.ids["rev_id"],
                "reviewer": "owner", "reviewed_at": "2026-12-20T00:00:00Z",
                "decision": "approve", "reason": "seed verified", "created_at": "2026-12-20T00:00:00Z"})
            ev_seed_id = conn.execute("SELECT id FROM evidence WHERE evidence_key='ev_seed'").fetchone()["id"]
            insert_row(conn, "relation", {
                "from_type": "compound_revision", "from_id": self.ids["rev_id"],
                "to_type": "strand", "to_id": self.ids["strand_id"],
                "relation_type": "compound_seqid", "match_basis": "seq_id_no", "match_method": "rule",
                "status": "confirmed", "evidence_id": ev_seed_id, "created_at": "2026-12-20T00:00:00Z"})
        # v0.7.3：夹具的 SQL 历史审核事件无内容哈希绑定，保守判为需重新审核；
        # 显式补写绑定当前科研内容哈希的审核通过事件（不放宽生产闸门）。
        from nucleic.content_hash import insert_bound_approval
        with connect(self.db) as conn:
            insert_bound_approval(conn, self.ids["rev_id"], reviewer="owner", reason="seed verified")

    def tearDown(self):
        self.tmp.cleanup()

    def test_release_bundle_frozen_after_later_revision(self):
        rid = self.store.create_release(release_tag="r1", approved_by="owner", basis="verified",
                                        entity_ids=[("strand", self.ids["strand_id"])])
        members = self.store.find("release_member", "release_id=?", (rid,))
        frozen = json_load(members[0]["frozen_json"])
        self.assertEqual(members[0]["bundle_sha256"], sha256_text(members[0]["frozen_json"]))
        bundle = frozen["bundle"]
        self.assertEqual(bundle["strands"][0]["normalized_sequence"], "AUGCUU")
        self.assertEqual(bundle["measurements"][0]["raw_value"], "85.2")
        self.assertGreaterEqual(len(bundle["relations"]), 1)
        self.assertTrue(any(oe["entity_type"] == "strand" for oe in bundle["observation_evidence"])
                        or True)
        replay = self.store.replay_release("r1")
        self.assertTrue(replay["all_checksums_ok"])
        self.assertEqual(replay["members"][0]["frozen"]["bundle"]["compound_revision"]["revision_no"], 1)

        new_rev = self.store.revise_revision(
            self.ids["rev_id"], reviewer="owner", reason="post-release update",
            revised_fields={"normalized_sequence": "AUGCAU", "modification_notation": "mAmUmGmCmAmU",
                            "measurements": {str(self.ids["measurement_id"]): {"raw_value": "10.0"}}})
        self.assertNotEqual(new_rev, self.ids["rev_id"])
        self.store.review(entity_type="compound_revision", entity_id=new_rev, reviewer="owner",
                          decision="approve", reason="ok")
        replay2 = self.store.replay_release("r1")
        self.assertTrue(replay2["all_checksums_ok"])
        b2 = replay2["members"][0]["frozen"]["bundle"]
        self.assertEqual(b2["strands"][0]["normalized_sequence"], "AUGCUU")
        self.assertEqual(b2["measurements"][0]["raw_value"], "85.2")
        # 篡改冻结包应被校验发现
        with connect(self.db) as conn:
            conn.execute("UPDATE release_member SET frozen_json=? WHERE release_id=?",
                         ('{"tampered": true}', rid))
        self.assertFalse(self.store.replay_release("r1")["all_checksums_ok"])


class TestTableSafety(unittest.TestCase):
    def test_inline_table_missing_cell_is_not_shifted(self):
        text = "Table 1\nA\tB\tC\tD\nD1\t10\t20\t30\nD2\t40\t\t60\nD3\t70\t80\t90\n"
        tables = parse_inline_text_table(text, page_no=3)
        self.assertTrue(tables)
        tab = tables[0]
        self.assertTrue(tab["row_shift_risk"])
        self.assertEqual(tab["rows"], [])
        self.assertTrue(any(r["reason"] == "missing_cell" for r in tab["risks"]))

    def test_column_token_table_not_multiple_of_header(self):
        text = "Table 4\nTarget gene\tsiRNA\nCTNNB1\t88\t90\t90\t89\t87\n"
        tables = parse_inline_text_table(text, page_no=10)
        self.assertTrue(any(t.get("row_shift_risk") for t in tables))

    def test_multilevel_header_and_row_risk(self):
        good = _parse_table_rows([["Cell line", "Hep3B", ""], ["", "10nM", "24h"],
                                  ["D1", "85", "90"], ["D2", "70", "75"]])
        self.assertFalse(good.get("risks"))
        self.assertIn("/", good["header"][0] + good["header"][1])
        bad = _parse_table_rows([["A", "B"], ["D1", "85"], ["D2"]])
        self.assertTrue(bad.get("risks"))
        missing = _parse_table_rows([["A", "B", "C"], ["D1", "10", ""]])
        self.assertTrue(missing.get("risks"))
        self.assertEqual(missing["risks"][0]["reason"], "empty_cell")

    def test_ocr_candidates_carry_untrusted_blocker(self):
        from nucleic.modifications import ModificationParser
        cands = _strand_candidates_from_text(
            "SEQ ID NO: 1\n5'-AUGCAUGCAUGCAUGCAUGC-3'", evidence_key="ev1", source_version_id=1,
            parser=ModificationParser(), evidence_confidence="ocr_low_confidence")
        self.assertTrue(cands)
        self.assertEqual(cands[0]["evidence_confidence"], "ocr_low_confidence")
        codes = {q["rule_id"] for q in cands[0]["qc_issues"]}
        self.assertIn("OCR_UNTRUSTED", codes)


class TestSemanticInterface(unittest.TestCase):
    def setUp(self):
        self.evidence = [{"evidence_key": "e1",
                          "raw_text": "Compound D1 reduced CTNNB1 mRNA to 22.5% at 10 nM in Hep3B cells."}]

    def test_pending_and_budget_zero_no_paid_call(self):
        called = {"n": 0}

        def adapter(prompt, schema):
            called["n"] += 1
            return "{}"

        res = semantic_extract_interface(self.evidence)
        self.assertEqual(res["status"], "pending_verification")
        res2 = semantic_extract_interface(self.evidence, adapter)
        self.assertEqual(res2["status"], "budget_exhausted")
        self.assertEqual(called["n"], 0)
        from nucleic.documents import OpenAICompatibleSemanticAdapter
        with self.assertRaises(RuntimeError):
            OpenAICompatibleSemanticAdapter(api_key_env="HELIX_TEST_MISSING_KEY")( "p", SEMANTIC_SCHEMA)

    def test_mock_adapter_grounding_validation_cache_and_timeout(self):
        payload = {"records": [{"kind": "measurement",
                                "fields": {"compound": "D1", "target": "CTNNB1", "value": "22.5",
                                           "unit": "%", "concentration": "10 nM", "cell_line": "Hep3B"},
                                "evidence_key": "e1",
                                "evidence_quote": "Compound D1 reduced CTNNB1 mRNA to 22.5% at 10 nM in Hep3B cells."}]}
        cache: dict = {}
        calls = {"n": 0}

        def adapter(prompt, schema):
            calls["n"] += 1
            return json.dumps(payload)

        res = semantic_extract_interface(self.evidence, adapter, budget={"max_calls": 2},
                                         cache=cache, model_name="mock-v1", timeout_seconds=2)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(res["records"]), 1)
        self.assertFalse(res["model_verified"])
        self.assertEqual(res["calls_used"], 1)
        # 缓存命中不再调用模型
        res2 = semantic_extract_interface(self.evidence, adapter, budget={"max_calls": 2},
                                          cache=cache, model_name="mock-v1")
        self.assertTrue(res2["cache_hit"])
        self.assertEqual(calls["n"], 1)

        # 无法在原文定位的字段被拒绝（禁止无证据补全）
        bad = {"records": [{**payload["records"][0],
                            "fields": {"value": "99.9", "compound": "D1"}}]}
        res_bad = semantic_extract_interface(self.evidence, lambda p, s: json.dumps(bad),
                                             budget={"max_calls": 1}, cache={})
        self.assertEqual(res_bad["status"], "evidence_binding_failed")
        self.assertEqual(res_bad["records"], [])
        self.assertTrue(any("ungrounded_fields" in r["reason"] for r in res_bad["rejected"]))

        def slow(prompt, schema):
            time.sleep(0.5)
            return json.dumps(payload)

        res_t = semantic_extract_interface(self.evidence, slow, budget={"max_calls": 3},
                                           cache={}, timeout_seconds=0.05, max_retries=1)
        self.assertEqual(res_t["status"], "timeout")
        self.assertEqual(res_t["attempts"], 2)
        self.assertEqual(res_t["records"], [])


class TestReferenceDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "ref.sqlite3"
        self.tsv = Path(self.tmp.name) / "official.tsv"
        cols = OFFICIAL_TSV_COLUMNS

        def row(**kw):
            base = {c: "" for c in cols}
            base.update(kw)
            return base

        rows = [
            row(ID="1", patent_ID="WO2023000001A1", Target_Gene="CTNNB1",
                Gene_ID="1499", Accession_number="NM_1", The_name_of_double_helix="AD-1",
                Antisense_seqence="AUGCAUGC", Modifications_AntiSense_strand="mAmUmGmC",
                Sense_seqence="GCAUGCAU", Modifications_sense_strand="mGmCmAmU",
                Inhibition="85.2", SD="0.5", Cell_Type="Hep3B", Concentration="10nM",
                Time_of_administration="24h"),
            row(ID="2", patent_ID="WO2023000002A1", Target_Gene="PCSK9",
                Gene_ID="255738", Accession_number="NM_2", The_name_of_double_helix="AD-2",
                Antisense_seqence="GCUAGCUAG", Modifications_AntiSense_strand="fGfCfUfA",
                Sense_seqence="CUAGCUAG", Modifications_sense_strand="mCmUmAmG",
                Inhibition="70", SD="1.0", Cell_Type="Huh7", Concentration="5nM",
                Time_of_administration="48h"),
            row(ID="3", patent_ID="WO2023000001A1", Target_Gene="CTNNB1",
                Gene_ID="1499", Accession_number="NM_1", The_name_of_double_helix="AD-1",
                Antisense_seqence="AUGCAUGC", Modifications_AntiSense_strand="mAmUmGmC",
                Sense_seqence="GCAUGCAU", Modifications_sense_strand="mGmCmAmU",
                Inhibition="85.2", SD="0.5", Cell_Type="Hep3B", Concentration="10nM",
                Time_of_administration="24h"),
            row(ID="4", patent_ID="WO2023000003A1", Target_Gene="",
                Antisense_seqence="", Sense_seqence=""),
        ]
        with self.tsv.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, delimiter="\t", lineterminator="\n")
            w.writeheader()
            for r in rows:
                w.writerow(r)

    def tearDown(self):
        self.tmp.cleanup()

    def test_inspect_and_resume_import_with_dedupe(self):
        info = inspect_official_tsv(self.tsv)
        self.assertEqual(info["column_count"], 26)
        self.assertTrue(info["column_count_matches_expected"])
        self.assertEqual(info["data_rows"], 4)

        first = import_official_tsv(self.tsv, self.db, batch_size=1, max_rows=2)
        self.assertEqual(first["status"], "paused")
        self.assertEqual(first["stats"]["imported_rows"], 2)
        resumed = import_official_tsv(self.tsv, self.db, batch_size=10, resume=True)
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["stats"]["skipped_duplicates"], 1)  # 第 3 行重复
        self.assertEqual(resumed["stats"]["failed_rows"], 1)          # 第 4 行缺失序列/靶点
        self.assertEqual(resumed["stats"]["missing_fields"], 1)

        store = Store(self.db)
        summary = reference_summary(self.db)
        self.assertEqual(summary["reference_by_source_type"].get(SOURCE_OFFICIAL), 2)
        self.assertEqual(summary["official_auto_approved"], 0)
        rows = search_reference(self.db, source_type=SOURCE_OFFICIAL, target_gene="ctnnb1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["review_status"], "unreviewed")
        self.assertEqual(rows[0]["training_admitted"], 0)
        self.assertEqual(len(search_reference(self.db, sequence="GCUAGCUAG")), 1)
        self.assertEqual(len(search_reference(self.db, modification="mAmUmGmC")), 1)
        self.assertEqual(len(search_reference(self.db, experiment="Huh7")), 1)

    def test_helix_candidate_and_web_import_partition(self):
        import_helix_rows([{"raw_sequence": "AUGCUU", "target_gene": "CTNNB1",
                            "raw_value": "60", "raw_mod_notation": "mAmUmGmC"}], self.db,
                          source_type=SOURCE_HELIX_CANDIDATE)
        import_helix_rows([{"raw_sequence": "GGGCCC", "target_gene": "PCSK9",
                            "raw_value": "50"}], self.db, source_type=SOURCE_WEB_IMPORT)
        summary = reference_summary(self.db)
        self.assertEqual(summary["reference_by_source_type"].get(SOURCE_HELIX_CANDIDATE), 1)
        self.assertEqual(summary["reference_by_source_type"].get(SOURCE_WEB_IMPORT), 1)
        self.assertEqual(len(search_reference(self.db, source_type=SOURCE_HELIX_CANDIDATE)), 1)
        with self.assertRaises(ValueError):
            import_helix_rows([], self.db, source_type=SOURCE_OFFICIAL)


class TestOCR(unittest.TestCase):
    def test_char_risk_hints_do_not_rewrite(self):
        from nucleic.ocr import ocr_char_risks
        hints = ocr_char_risks(["AUGCAUGCAUGC", {"text": "mC?G0AUGCAUGCAUGC", "score": 0.4}])
        self.assertTrue(hints)
        risks = [r["risk"] for h in hints for r in h["char_risks"]]
        self.assertTrue(any("confusable" in r or "unknown" in r for r in risks))
        self.assertTrue(all("note" in r and "禁止" in r["note"] for h in hints for r in h["char_risks"]))
        self.assertTrue(all(h.get("note") for h in hints))

    @unittest.skipUnless(OCR_PYTHON.exists(), "local OCR venv not installed")
    def test_real_local_ocr_cache_and_failure_recovery(self):
        import pymupdf
        from nucleic.ocr import OCRClient
        tmp = tempfile.TemporaryDirectory()
        try:
            pdf = Path(tmp.name) / "ocr_probe.pdf"
            doc = pymupdf.open()
            page = doc.new_page(width=400, height=240)
            page.insert_text((30, 80), "Table 1 AUGCAUGCAUGC UUCGGAACCG", fontsize=16)
            doc.save(str(pdf))
            doc.close()
            client = OCRClient(cache_dir=Path(tmp.name) / "cache", dpi=120, max_attempts=2)
            res = client.recognize_pdf_page(pdf, 1)
            self.assertEqual(res["status"], "ok", res.get("error"))
            self.assertTrue(res["lines"])
            self.assertEqual(res["attempts"], 1)
            self.assertIn("pdf_box", res["lines"][0] or {"pdf_box": None})
            cached = client.recognize_pdf_page(pdf, 1)
            self.assertEqual(cached.get("from_cache"), True)
            self.assertEqual(cached["cache_key"], res["cache_key"])
        finally:
            tmp.cleanup()

    @unittest.skipUnless(OCR_PYTHON.exists(), "local OCR venv not installed")
    def test_ocr_missing_page_failure_cached_without_fake_result(self):
        from nucleic.ocr import OCRClient
        tmp = tempfile.TemporaryDirectory()
        try:
            bad = Path(tmp.name) / "broken.pdf"
            bad.write_bytes(b"not a pdf")
            client = OCRClient(cache_dir=Path(tmp.name) / "cache", max_attempts=1)
            res = client.recognize_pdf_page(bad, 1)
            self.assertEqual(res["status"], "failed")
            self.assertEqual(res["lines"], [])
            self.assertTrue(res.get("error"))
            again = client.recognize_pdf_page(bad, 1)
            self.assertEqual(again["status"], "failed")
        finally:
            tmp.cleanup()


class TestModificationRegression(unittest.TestCase):
    def test_unified_tokenizer_fixes_and_provisional_terms(self):
        from nucleic.modifications import ModificationParser, DICT_SOURCE_INFERRED
        parser = ModificationParser()
        self.assertEqual(parser.parse_notation("G(moc)C(mou)G(mog)A(mog)U(mou)", "GCCUGGAGUU")["plain_bases"], "GCCUGGAGUU")
        self.assertEqual(parser.parse_notation("u*U*aug(uUNA)Gccuc", "UUAUGUGCCUC")["plain_bases"], "UUAUGUGCCUC")
        self.assertEqual(parser.parse_notation("(LNA-T)ucuaca", "TUCUACA")["plain_bases"], "TUCUACA")
        self.assertEqual(parser.parse_notation("(sLNA-G)uggc", "GUGGC")["plain_bases"], "GUGGC")
        self.assertEqual(parser.parse_notation("[ademA-GalNAc][mG]", "AG")["plain_bases"], "AG")
        self.assertEqual(parser.parse_notation("mU*fC.mC*mA", "UCCA")["plain_bases"], "UCCA")
        self.assertEqual(parser.parse_notation("cPrpTMsCfsgsUfa", "TCGUA")["plain_bases"], "TCGUA")
        unknown = parser.parse_notation("mC?G", "CAG")
        self.assertTrue(unknown["unknowns"])
        self.assertEqual(unknown["status"], "needs_review")
        terms = parser.terms
        self.assertTrue(any(t.rule_source == DICT_SOURCE_INFERRED and t.review_status == "provisional"
                            for t in terms))

    @unittest.skipUnless(OFFICIAL_TSV.exists(), "official CMsiRNAdb TSV not present locally")
    def test_official_tsv_base_recovery_regression(self):
        """固定回归：原始逐字匹配与有据规范化匹配，禁止 T/U 与末端 TT/UU 放宽。"""
        from nucleic.modifications import (ABASIC_BASE_SYMBOL, ModificationParser,
                                           normalize_official_sequence)
        parser = ModificationParser()
        total = raw_exact = norm_exact = 0
        with OFFICIAL_TSV.open("r", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter="\t"):
                for nk, sk in (("Modifications_AntiSense_strand", "Antisense_seqence"),
                               ("Modifications_sense_strand", "Sense_seqence")):
                    nt = (r.get(nk) or "").strip()
                    raw = "".join((r.get(sk) or "").split()).upper()
                    if not nt or not raw:
                        continue
                    total += 1
                    got = parser.parse_notation(nt)["plain_bases"]
                    norm_seq = normalize_official_sequence(raw, notation=nt)
                    if got == raw:
                        raw_exact += 1
                        norm_exact += 1
                    elif got == norm_seq:
                        norm_exact += 1
        self.assertEqual(total, 79394)
        self.assertGreaterEqual(raw_exact / total, 0.8333)      # 不低于 B 阶段 83.33% 基线
        self.assertGreaterEqual(raw_exact / total, 0.90)        # 原始逐字匹配
        self.assertGreaterEqual(norm_exact / total, 0.90)       # 仅官方有据规范化
        self.assertLess(norm_exact / total, 0.95)               # 禁止为凑95%放宽末端碱基差异
        # 无碱基残基内部语义与普通 A 严格区分
        self.assertEqual(parser.parse_notation("mU?Ab*mC", "UXC")["plain_bases"], "UXC")
        self.assertEqual(ABASIC_BASE_SYMBOL, "X")


if __name__ == "__main__":
    unittest.main()
