"""里程碑 B 流水线定向测试：解析、Profile、任务、导入导出、关系与网页集成。"""

from __future__ import annotations

import csv
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nucleic.db import connect, insert_row, integrity_check
from nucleic.documents import (DocumentParseError, inspect_pdf, parse_inline_text_table,
                               parse_publisher_html, parse_st25, parse_st26_xml,
                               parse_tabular, semantic_extract_interface)
from nucleic.extraction import (detect_patent_metadata, extract_experiment_context,
                                match_relations)
from nucleic.io_excel import (CMSIRNADB_COLUMNS, HELIX_GENERIC_COLUMNS,
                              build_cm_sirnadb_rows, export_from_store, export_rows,
                              preview_import, to_cm_sirnadb_row)
from nucleic.profiles import AVAILABLE_FIELDS, PRESETS, make_profile, nl_to_profile, validate_profile
from nucleic.store import Store
from nucleic.tasks import TaskCancelled, TaskLimitExceeded, TaskRunner, create_task

ROOT = Path(__file__).resolve().parent.parent
PILOT_DIR = ROOT.parent / "output" / "milestone-b-pilot"
RESEARCH_DIR = ROOT.parent / "output" / "milestone-b-research"
ST25_SAMPLE = """<210> 1
<211> 21
<212> RNA
<213> Homo sapiens
<400> 1
UGGACUUUAGUCUUGGAUGUU 21

<210> 2
<211> 4
<212> DNA
<400> 2
ATCG 4
"""
ST26_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<ST26SequencePublication>
  <Sequence>
    <SequenceID>1</SequenceID>
    <SequenceLength>6</SequenceLength>
    <SequenceType>RNA</SequenceType>
    <OrganismName>Synthetic</OrganismName>
    <Feature><SequenceData>UGGACU</SequenceData></Feature>
  </Sequence>
</ST26SequencePublication>
"""


class TestDocuments(unittest.TestCase):
    def test_st25_tags_and_page_resolver(self):
        entries = parse_st25(ST25_SAMPLE, page_resolver=lambda off: 1 if off < 50 else 2)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["seq_id_no"], 1)
        self.assertEqual(entries[0]["sequence"], "UGGACUUUAGUCUUGGAUGUU")
        self.assertEqual(entries[0]["declared_length"], 21)
        self.assertEqual(entries[0]["moltype"], "RNA")
        self.assertEqual(entries[1]["physical_page"], 2)

    def test_st25_plain_seq_id_form(self):
        entries = parse_st25("SEQ ID NO: 7: UGGACUUUAGUCUUGGAUGUU")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["seq_id_no"], 7)

    def test_st26_xml_and_entity_rejection(self):
        entries = parse_st26_xml(ST26_SAMPLE)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["sequence"], "UGGACU")
        self.assertEqual(entries[0]["declared_length"], 6)
        evil = '<!DOCTYPE x [<!ENTITY xx "AAAAAAAAAA">]><x>&xx;</x>'
        with self.assertRaises(DocumentParseError):
            parse_st26_xml(evil)

    def test_publisher_html_is_auxiliary_only(self):
        html = """<html><head>
        <meta name="citation_patent_number" content="WO2023138663A1">
        <meta name="citation_title" content="siRNA compositions">
        </head><body><p>SEQ ID NO: 1 UGGACUUUAGUCUUGGAUGUU</p>
        <table><tr><td>D1</td><td>80%</td></tr></table>
        <script>var secret = "ignore me"</script></body></html>"""
        res = parse_publisher_html(html)
        self.assertEqual(res["publication_number"], "WO2023138663A1")
        self.assertIn("UGGACUUUAGUCUUGGAUGUU", res["text"])
        self.assertNotIn("ignore me", res["text"])
        self.assertEqual(res["tables"], [[["D1", "80%"]]])

    def test_inline_text_table(self):
        text = ("表4 不同siRNA对HeLa细胞AGT mRNA的抑制率\n"
                "化合物\t浓度\t抑制率\n"
                "D1\t100\t72.5%\nD2\t100\t65.1%\n")
        tables = parse_inline_text_table(text, page_no=3)
        self.assertTrue(tables)
        self.assertEqual(tables[0]["physical_page"], 3)
        self.assertIn("表4", tables[0]["caption"])
        self.assertEqual(tables[0]["header"], ["化合物", "浓度", "抑制率"])

    def test_semantic_interface_not_fabricated(self):
        out = semantic_extract_interface([{"evidence_key": "E1", "raw_text": "some text"}])
        self.assertEqual(out["status"], "pending_verification")
        self.assertEqual(out["evidence_count"], 1)

    def test_inspect_real_pilot_pdf_if_present(self):
        pdfs = sorted((PILOT_DIR / "patents").glob("*.pdf"))
        if not pdfs:
            self.skipTest("real pilot PDFs not present")
        info = inspect_pdf(pdfs[0])
        self.assertGreater(info["page_count"], 0)
        self.assertIn(info["document_type"], ("text", "mixed", "scanned"))
        self.assertEqual(len(info["pages"]), info["page_count"])


class TestProfiles(unittest.TestCase):
    def test_all_presets_and_overrides(self):
        for key in PRESETS:
            cfg = make_profile(key)
            self.assertTrue(cfg["config_sha256"])
            self.assertTrue(set(cfg["target_fields"]) <= set(AVAILABLE_FIELDS))
        cfg = make_profile("siRNA_only", overrides={"page_range": [1, 10],
                                                    "table_ids": ["表4"],
                                                    "output_format": "cm_sirnadb_tsv"})
        self.assertEqual(cfg["page_range"], [1, 10])
        self.assertEqual(cfg["table_ids"], ["表4"])

    def test_invalid_profile_rejected(self):
        with self.assertRaises(ValueError):
            make_profile("not_a_preset")
        with self.assertRaises(ValueError):
            make_profile("siRNA_only", overrides={"target_fields": ["nonexistent"]})
        with self.assertRaises(ValueError):
            make_profile("siRNA_only", overrides={"page_range": [9, 2]})
        with self.assertRaises(ValueError):
            validate_profile({"profile_key": "x", "name": "x"})

    def test_nl_to_profile_is_deterministic_draft(self):
        cfg = nl_to_profile("提取 WO2023138663A1 第 1-5 页的序列与化学修饰")
        self.assertEqual(cfg["patent_scope"], ["WO2023138663A1"])
        self.assertEqual(cfg["page_range"], [1, 5])
        self.assertEqual(cfg["draft_status"], "requires_owner_confirmation")
        self.assertEqual(cfg["profile_key"], "nl_draft_sequence_and_modification")


class TestTasks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "task.sqlite3")
        self.sample = Path(self.tmp.name) / "input.txt"
        self.sample.write_text("sample", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_idempotency_and_checkpoint_resume(self):
        kw = dict(task_id="t1", profile_key="siRNA_only", input_paths=[self.sample])
        created = create_task(self.store, **kw)
        again = create_task(self.store, **dict(kw, task_id="t2"))
        self.assertTrue(created["created"])
        self.assertFalse(again["created"])
        self.assertEqual(created["task"]["task_id"], again["task"]["task_id"])
        runner = TaskRunner(self.store, "t1")
        calls = []

        def work(r: TaskRunner):
            calls.append(1)
            if r.step_status("inspect") != "done":
                r.checkpoint("inspect", "done", {"n": 1})
            return {"ok": True}

        self.assertEqual(runner.run(work), {"ok": True})
        self.assertEqual(TaskRunner(self.store, "t1").run(work), {"ok": True})
        self.assertEqual(len(calls), 2)  # work 总会调用，但 inspect 检查点已写入
        self.assertEqual(runner.step_status("inspect"), "done")

    def test_bounded_retry_and_failure_log(self):
        create_task(self.store, task_id="tf", profile_key="siRNA_only",
                    input_paths=[self.sample], limits={"max_attempts": 2, "timeout_seconds": 10})
        runner = TaskRunner(self.store, "tf")
        attempts = []

        def always_fail(r: TaskRunner):
            attempts.append(1)
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            runner.run(always_fail)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(self.store.find("extraction_task", "task_id=?", ("tf",))[0]["status"], "failed")
        logs = self.store.find("task_log", "task_id=?", (runner.row["id"],))
        self.assertTrue(any("boom" in l["message"] for l in logs))

    def test_cancel_and_resource_limit(self):
        create_task(self.store, task_id="tc", profile_key="siRNA_only", input_paths=[self.sample])
        runner = TaskRunner(self.store, "tc")
        runner.cancel()
        with self.assertRaises(TaskCancelled):
            runner.run(lambda r: {"should": "not run"})
        limit_sample = Path(self.tmp.name) / "input_limit.txt"
        limit_sample.write_text("different input", encoding="utf-8")
        create_task(self.store, task_id="tl", profile_key="siRNA_only", input_paths=[limit_sample],
                    limits={"max_attempts": 1, "timeout_seconds": 0.00001})
        with self.assertRaises(TaskLimitExceeded):
            TaskRunner(self.store, "tl").run(lambda r: {"slow": True})


class TestIOExcel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "io.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_preview_import_csv_mapping_duplicates_and_errors(self):
        p = Path(self.tmp.name) / "sheet.csv"
        with p.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["专利号", "靶基因", "反义链", "抑制率", "细胞", "浓度", "时间"])
            w.writerow(["CN111111111A", "AGT", "UGGACUUUAGUCUUGGAUGUU", "72.5", "HeLa", "100nM", "24h"])
            w.writerow(["CN111111111A", "AGT", "UGGACUUUAGUCUUGGAUGUU", "72.5", "HeLa", "100nM", "24h"])
            w.writerow(["CN111111111A", "AGT", "AUGC?U", "abc12", "", "", ""])
        res = preview_import(p)
        self.assertEqual(res["total_rows"], 3)
        self.assertEqual(res["duplicate_count"], 1)
        self.assertEqual(res["missing_required_fields"], [])
        self.assertEqual(res["column_map"]["反义链"], "antisense_sequence")
        self.assertTrue(any(e["type"] == "duplicate" for e in res["error_report"]))
        self.assertTrue(any(e["type"] == "qc" for e in res["error_report"]))
        self.assertEqual(res["preview"][0]["qc_grade"], "B_review")
        self.assertIn("RELATION_UNCERTAIN", res["preview"][0]["risk_tags"])

    def test_export_formats_and_text_cell_protection(self):
        rows = [{"raw_sequence": "000123456", "normalized_sequence": "UGGACUUUAGUCUUGGAUGUU",
                 "patent_publication": "CN111111111A", "raw_value": "72.5"}]
        csv_path = Path(self.tmp.name) / "out.csv"
        xlsx_path = Path(self.tmp.name) / "out.xlsx"
        info = export_rows(rows, out_path=csv_path)
        self.assertEqual(info["row_count"], 1)
        self.assertEqual(info["columns"], HELIX_GENERIC_COLUMNS)
        export_rows(rows, out_path=xlsx_path, format_name="raw_extraction")
        from openpyxl import load_workbook
        wb = load_workbook(str(xlsx_path))
        ws = wb.active
        self.assertEqual(ws.cell(2, 1).value, "000123456")
        self.assertEqual(ws.cell(2, 1).number_format, "@")
        wb.close()

    def test_six_export_kinds_register_runs(self):
        src = self.store.register_source({"publication_id": None, "role": "pdf_body",
                                          "source_namespace": "test", "sha256": "c" * 64,
                                          "byte_size": 10, "media_type": "application/pdf"})
        ev = self.store.add_evidence(src, raw_text="E1", extraction_method="test")
        with connect(self.store.path) as conn:
            pub = insert_row(conn, "patent_publication", {"authority": "CN", "publication_number": "CN111111111A"})
            comp = insert_row(conn, "compound", {"publication_id": pub, "source_compound_id": "D1"})
            rev = insert_row(conn, "compound_revision", {"compound_id": comp, "status": "approved",
                                                         "created_at": "2026-12-19T00:00:00Z"})
            insert_row(conn, "strand", {"compound_revision_id": rev, "role": "antisense",
                                        "raw_sequence": "UGGACUUUAGUCUUGGAUGUU",
                                        "normalized_sequence": "UGGACUUUAGUCUUGGAUGUU",
                                        "created_at": "2026-12-19T00:00:00Z"})
        for kind in ("raw", "normalized", "approved", "training", "exceptions", "evidence"):
            out = Path(self.tmp.name) / f"{kind}.csv"
            info = export_from_store(self.store, kind=kind, out_path=out, format_name="raw_extraction")
            self.assertTrue(out.exists())
            self.assertGreaterEqual(info["row_count"], 0)
        runs = self.store.find("export_run", "1=1")
        self.assertEqual(len(runs), 6)

    def test_cm_sirnadb_adapter_against_real_official_row(self):
        tsv = RESEARCH_DIR / "CMsiRNA_data_update.tsv"
        if not tsv.exists():
            self.skipTest("official CMsiRNAdb TSV not present locally")
        with tsv.open(encoding="utf-8") as f:
            official = next(csv.DictReader(f, delimiter="\t"))
        internal = {
            "ID": official["ID"], "patent_ID": official["patent_ID"],
            "Accession_number": official["Accession_number"], "Target_Gene": official["Target_Gene"],
            "The_name_of_double_helix": official["The_name_of_double_helix"],
            "Antisense_seqence": official["Antisense_seqence"],
            "Sense_seqence": official["Sense_seqence"],
            "Modifications_AntiSense_strand": official["Modifications_AntiSense_strand"],
            "Modifications_sense_strand": official["Modifications_sense_strand"],
            "Inhibition": official["Inhibition"], "SD": official["SD"],
            "Cell_Type": official["Cell_Type"], "Concentration": official["Concentration"],
            "Time_of_administration": official["Time_of_administration"], "Title": official["Title"],
            "metric_type": "silencing_percent",
        }
        mapped = to_cm_sirnadb_row(internal)
        self.assertEqual(list(mapped.keys()), CMSIRNADB_COLUMNS)
        for key, val in internal.items():
            if key in CMSIRNADB_COLUMNS and key != "SD":
                self.assertEqual(mapped[key], val, key)
        self.assertEqual(mapped["length_anti_sense_strand"], "25.0")
        self.assertEqual(mapped["length_sense_strand"], "25.0")
        self.assertEqual(mapped["Modifications_AntiSense_strand_3_5"], official["Modifications_AntiSense_strand_3_5"])
        # 未核实/未提供的字段必须留空，不得编造
        for key in ("Authorization_status", "Gene_ID", "Modification_Types_Antisense_strand",
                    "Modification_locations_Antisense_strand", "position_Antisense_strand"):
            self.assertEqual(mapped[key], "")
        out = Path(self.tmp.name) / "cm.tsv"
        export_rows([mapped], format_name="cm_sirnadb_tsv", out_path=out)
        with out.open(encoding="utf-8-sig") as f:
            header = next(csv.reader(f, delimiter="\t"))
        self.assertEqual(header, CMSIRNADB_COLUMNS)
        self.assertEqual(build_cm_sirnadb_rows(self.store), [])

    def test_cm_sirnadb_official_columns_if_tsv_present(self):
        tsv = RESEARCH_DIR / "CMsiRNA_data_update.tsv"
        if not tsv.exists():
            self.skipTest("official CMsiRNAdb TSV not present locally")
        with tsv.open(encoding="utf-8") as f:
            header = next(csv.reader(f, delimiter="\t"))
        self.assertEqual(header, CMSIRNADB_COLUMNS)


class TestExtractionHelpers(unittest.TestCase):
    def test_metadata_and_experiment_context(self):
        text = ("WO2023138663A1 relates to AGT siRNA. In HeLa cells, 100nM for 24h, "
                "qPCR showed silencing.")
        meta = detect_patent_metadata(text, filename="WO2023138663A1.pdf")
        self.assertEqual(meta["publication_number"], "WO2023138663A1")
        self.assertIn("AGT", meta["target_genes"])
        self.assertIn("HeLa", meta["cell_lines"])
        ctx = extract_experiment_context(text)
        self.assertEqual(ctx["concentration_raw"], "100nM")
        self.assertEqual(ctx["time_raw"], "24h")
        self.assertEqual(ctx["cell_line_raw"], "HeLa")
        self.assertEqual(ctx["assay_method_raw"], "qPCR")

    def test_relations_only_from_evidence_not_proximity(self):
        seqs = [
            {"seq_id_no": 1, "compound_id": "D1", "role": "sense",
             "raw_sequence": "CAGUUAUGGUCCAUCAGCUUUCUAA",
             "normalized_sequence": "CAGUUAUGGUCCAUCAGCUUUCUAA", "evidence_key": "E1"},
            {"seq_id_no": 2, "compound_id": "D1", "role": "antisense",
             "raw_sequence": "UUAGAAAGCUGAUGGACCAUAACUG",
             "normalized_sequence": "UUAGAAAGCUGAUGGACCAUAACUG", "evidence_key": "E1"},
            {"seq_id_no": 3, "compound_id": "D2", "role": "antisense",
             "raw_sequence": "AAAAAAAAAAAAAAAAAAAAAAAAA",
             "normalized_sequence": "AAAAAAAAAAAAAAAAAAAAAAAAA", "evidence_key": "E1"},
        ]
        rels = match_relations(seqs, [])
        pairs = [r for r in rels if r.get("pair") == [1, 2]]
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["edit_distance"], 0)
        self.assertEqual(pairs[0]["status"], "candidate")
        self.assertEqual(pairs[0]["match_basis"], "adjacent_seq_id_plus_complementarity")
        self.assertIn("仅", pairs[0]["note"])


class TestWorkbenchIntegration(unittest.TestCase):
    def test_milestone_b_tabs_render_with_temp_db(self):
        import contextlib
        import io
        import database
        from streamlit.testing.v1 import AppTest
        from tests.test_router_sql_app import SqlFixture
        fixture = SqlFixture()
        fixture.setUp()
        try:
            db = fixture.tmp_root
            nucleic_db = db / "nucleic_ui.sqlite3"
            Store(nucleic_db)
            env = patch.dict(os.environ, {
                "HELIX_MILESTONE_B_UI": "1", "HELIX_NUCLEIC_DB": str(nucleic_db),
                "SIRNA_DB_PATH": fixture.db_path, "SIRNA_CHROMA_DIR": str(db / "chroma"),
                "APP_PASSWORD": "test-user", "ADMIN_PASSWORD": "test-admin",
                "ALLOW_LOCAL_DEMO": "0", "DEEPSEEK_API_KEY": "", "DASHSCOPE_API_KEY": "",
            })
            env.start()
            loaded = patch("rag.env._LOADED", True)
            loaded.start()
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=90).run()
                    at.text_input(key="login_password").set_value("test-user")
                    next(b for b in at.button if b.label == "进入系统").click().run()
                self.assertFalse(at.exception)
                labels = [t.label for t in at.tabs]
                self.assertIn("小核酸数据库", labels)
                self.assertIn("专利提取工作台", labels)
                self.assertIn("人工审核工作台", labels)
            finally:
                loaded.stop()
                env.stop()
        finally:
            fixture.tearDown()


if __name__ == "__main__":
    unittest.main()
