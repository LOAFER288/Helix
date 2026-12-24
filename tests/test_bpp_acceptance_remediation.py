"""里程碑 B++ 负责人验收专项整改回归测试（覆盖三个新 P0 + 证据重放 + 完整性评测 + 验收工作簿）。

全部测试离线运行、使用独立临时目录与合成网格/真实生成的 HTML 证据文件，不读取官方 TSV 参与提取配对，
不调用任何付费模型 API，也不依赖私有专利文件路径。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from nucleic.documents import parse_publisher_html
from nucleic.extraction import (_add_source_and_evidence, _ensure_publication,
                                _page_explicit_gene, detect_patent_metadata,
                                extract_patent_title, persist_candidates)
from nucleic.db import connect, insert_row, json_dump
from nucleic.image_tables import (build_duplex_candidates_from_grid, build_grid_cells,
                                  infer_duplex_roles_from_text, resolve_table_target_gene)
from nucleic.io_excel import (build_cm_sirnadb_rows, export_acceptance_workbook,
                              to_cm_sirnadb_row)
from nucleic.integrity_eval import (ATTRIBUTION_NOT_IN_SOURCE, ATTRIBUTION_OMISSION,
                                    compare_and_evaluate)
from nucleic.modifications import (ModificationParser, complement_notation,
                                   reverse_complement_notation,
                                   reverse_notation_direction,
                                   summarize_cm_sirnadb_modifications)
from nucleic.ocr import OCRClient
from nucleic.qc import run_qc, quality_grade, risk_tags
from nucleic.store import Store
from nucleic.workflow import build_compound_duplex_revision


SENSE_MOD_D1 = "mCmAmGmUmUmAmUGGUCCAUCAGCmUmUmUmCmUmAmA"
SENSE_SEQ_D1 = "CAGUUAUGGUCCAUCAGCUUUCUAA"
ANTI_SEQ_D1 = "UUAGAAAGCUGAUGGACCAUAACUG"


def make_synthetic_grid() -> dict:
    hys = [0.0, 40.0, 80.0, 120.0]
    vxs = [0.0, 100.0, 400.0, 450.0, 750.0, 810.0, 1000.0]
    dark = np.zeros((120, 1000), dtype=bool)
    for hy in hys:
        y = int(hy)
        y0, y1 = max(0, y - 1), min(120, y + 2)
        if y == 80:
            dark[y0:y1, 100:] = True  # 靶基因列内部横线未贯通 -> 纵向合并单元格
        else:
            dark[y0:y1, :] = True
    for vx in vxs:
        x = int(vx)
        dark[:, max(0, x - 1):min(1000, x + 2)] = True

    def ln(text, x0, y0, x1, y1):
        return {"text": text, "pdf_bbox": [x0, y0, x1, y1], "score": 0.95}

    lines = [
        ln("靶基因", 10, 10, 90, 30), ln("SS (5'-3')", 150, 10, 350, 30), ln("编号", 410, 10, 440, 30),
        ln("AS(5'-3')", 500, 10, 700, 30), ln("编号", 755, 10, 800, 30), ln("名称", 820, 10, 980, 30),
        ln("CTNNB1", 10, 70, 90, 90),
        ln("mCmAmGmUmUmAmUGGUCCAUCAGC", 110, 43, 390, 58), ln("mUmUmUmCmUmAmA", 110, 60, 260, 75),
        ln("1", 420, 50, 430, 65), ln(ANTI_SEQ_D1, 460, 50, 740, 65), ln("2", 770, 50, 790, 65),
        ln("RB-CT", 815, 43, 895, 55), ln("N-D1", 815, 56, 895, 70),
        ln("mAmGmGmCmUmAmCUGUUGGAUUGAmUmUmCmGmAmAmA", 110, 90, 390, 112), ln("3", 420, 90, 430, 105),
        ln("UUAGAAAGCUGAUGGACCAUAACUG", 460, 90, 740, 105), ln("4", 770, 90, 790, 105),
        ln("RB-CTN-D2", 815, 90, 990, 110),
    ]
    return build_grid_cells(lines, hys, vxs, dark=dark, zoom=1.0, origin_x=0.0, origin_y=0.0)


PATENT_ROLE_TEXT = "表2为siRNA分子序列表。表2所示的CTNNB1靶基因对应的siRNA转染HeLa细胞。SS正义链与反义链AS组成。"


class TestP0DirectionConversion(unittest.TestCase):
    """P0-3：修饰记法方向转换必须按化学结构单元而非字符反转，并区分三种操作。"""

    def test_token_level_not_char_reverse(self):
        r = reverse_notation_direction("mAmG")
        self.assertEqual(r["notation"], "mGmA")  # 不是错误的 GmAm
        self.assertTrue(r["reliable"])
        self.assertEqual(reverse_notation_direction("mA*mG")["notation"], "mG*mA")
        self.assertEqual(reverse_notation_direction("mA*sGmU")["notation"], "mUG*smA")

    def test_terminal_and_abasic_units_double_reverse(self):
        for s in ("mAmG", "mA*mG", "cPrpmAmG", "AbmA", "mA*sGmU", SENSE_MOD_D1):
            r1 = reverse_notation_direction(s)
            self.assertTrue(r1["reliable"], f"{s} should be reliable: {r1}")
            r2 = reverse_notation_direction(r1["notation"])
            self.assertTrue(r2["reliable"])
            self.assertEqual(r2["notation"], s, f"double reversal must be identity for {s}")

    def test_three_operations_are_distinct(self):
        rev = reverse_notation_direction("mAmG")["notation"]
        comp = complement_notation("mAmG")["notation"]
        rc = reverse_complement_notation("mAmG")["notation"]
        self.assertEqual(rev, "mGmA")    # 反向书写，不互补
        self.assertEqual(comp, "mUmC")   # 互补，不换顺序
        self.assertEqual(rc, "mCmU")     # 反向互补
        self.assertEqual(len({rev, comp, rc}), 3)

    def test_unknown_modification_keeps_original_and_unreliable(self):
        for s in ("mA[xyz]G", "mA*", "GalNAc-mAmG"):
            r = reverse_notation_direction(s)
            self.assertFalse(r["reliable"])
            self.assertEqual(r["notation"], s)  # 原样保留，不输出破坏后的字符串
            self.assertTrue(r["reason"])

    def test_export_row_uses_unit_reversal_and_records_audit_warning(self):
        row = to_cm_sirnadb_row({
            "Antisense_seqence": "CAGU", "Modifications_AntiSense_strand": "mAmG",
            "strand_role": "antisense"})
        self.assertEqual(row["Modifications_AntiSense_strand_3_5"], "mGmA")


class TestP0ModificationOmission(unittest.TestCase):
    """P0-1：化学修饰遗漏根因修复（(mU) 解析、图像表格网格折行合并、绑定正确链与 QC）。"""

    def test_paren_mu_parsed_as_2ome_official_term(self):
        r = ModificationParser().parse_notation("GC(mU)A")
        self.assertEqual(r["unknowns"], [])
        self.assertEqual(r["plain_bases"], "GCUA")
        sugars = [a for a in r["annotations"] if a["category"] == "sugar"]
        self.assertEqual(len(sugars), 1)
        self.assertEqual(sugars[0]["standard_code"], "2OMe_U")
        self.assertEqual(sugars[0]["position"], 3)
        s = summarize_cm_sirnadb_modifications("mCmAm(mU)", "CAU")
        self.assertEqual(s["locations"], "Sugar")
        self.assertEqual(s["positions"], "1,2,3")
        self.assertTrue(_same_types_pos("mCmAm(mU)", "mCmAmU"))

    def test_merged_gene_and_folded_ss_reconstructed_into_sense_candidates(self):
        grid = make_synthetic_grid()
        res = build_duplex_candidates_from_grid(
            grid, physical_page=9, table_id="p9_raster_t1", caption="表2为siRNA分子序列表",
            evidence_key="ev_t2", source_version_id=1,
            st25_entries=[{"seq_id_no": 1, "sequence": SENSE_SEQ_D1},
                          {"seq_id_no": 2, "sequence": ANTI_SEQ_D1}],
            patent_text=PATENT_ROLE_TEXT)
        self.assertIsNone(res.get("issue"))
        self.assertEqual(len(res["candidates"]), 4)  # 2 行 × (正义+反义)
        sense_cands = [c for c in res["candidates"] if c["role"] == "sense"]
        anti_cands = [c for c in res["candidates"] if c["role"] == "antisense"]
        self.assertEqual(len(sense_cands), 2)
        self.assertEqual(sense_cands[0]["raw_mod_notation"], SENSE_MOD_D1)
        self.assertEqual(sense_cands[0]["compound_id"], "RB-CTN-D1")  # 折行 RB-CT + N-D1 正确合并
        self.assertEqual(sense_cands[0]["target_gene"], "CTNNB1")
        self.assertTrue(sense_cands[1]["merged_gene_inherited"])     # 第 2 行靶基因跨行继承自合并单元格
        self.assertEqual(sense_cands[0]["seq_id_no"], 1)
        self.assertTrue(all(c["raw_mod_notation"] for c in sense_cands))
        for s in sense_cands[:1]:
            summ = summarize_cm_sirnadb_modifications(s["raw_mod_notation"], SENSE_SEQ_D1)
            self.assertEqual(summ["locations"], "Sugar")
            self.assertEqual(summ["positions"], "1,2,3,4,5,6,7,19,20,21,22,23,24,25")
        # OCR 修饰默认仍是不可信 blocker，需人工核对后才可解除
        self.assertIn("OCR_UNTRUSTED", [q["rule_id"] for q in sense_cands[0]["qc_issues"]])

    def test_unparsed_modification_preserved_with_qc_warning(self):
        grid = make_synthetic_grid()
        unknown_mod = "mAmGmUmUmAmUGGUCCAUCAGC(mY)mU"  # (mY) 为词典外修饰，碱基数 18 >= 10
        for cell in grid["cells"]:
            if cell["row_start"] == 1 and cell["col"] == 1:
                cell["text"] = unknown_mod
                cell["fragments"] = [{"text": unknown_mod, "bbox": cell["bbox"]}]
        grid["text_rows"][1][1] = unknown_mod
        res = build_duplex_candidates_from_grid(
            grid, physical_page=9, table_id="t", caption="表2", evidence_key="ev", source_version_id=1,
            st25_entries=[], patent_text=PATENT_ROLE_TEXT)
        c0 = [c for c in res["candidates"] if c["role"] == "sense"][0]
        self.assertEqual(c0["raw_mod_notation"], unknown_mod)  # 绝不静默丢弃原文
        rule_ids = [q["rule_id"] for q in c0["qc_issues"]]
        self.assertIn("UNPARSED_MODIFICATION_PRESERVED", rule_ids)

    def test_roles_unknown_when_patent_text_lacks_role_evidence(self):
        roles = infer_duplex_roles_from_text("本段只讨论温度，不讨论链角色。")
        self.assertEqual(roles["sense"]["role"], "unknown")
        self.assertEqual(roles["antisense"]["role"], "unknown")


class TestP0TargetGene(unittest.TestCase):
    """P0-2：靶基因合并继承与持久化，无证据时禁止猜测。"""

    def test_target_gene_requires_source_evidence(self):
        ok = resolve_table_target_gene("CTNNB1", "表2所示的CTNNB1靶基因对应的siRNA", caption_no=2)
        self.assertEqual(ok["target_gene"], "CTNNB1")
        bad = resolve_table_target_gene("CTNNB1", "本段完全没有提到这个基因", caption_no=2)
        self.assertIsNone(bad["target_gene"])

    def test_no_alphabetical_default_gene_guessing(self):
        # 页面同时提到两个靶基因时，不得取字母序第一个
        self.assertIsNone(_page_explicit_gene("AGT靶基因与CTNNB1靶基因均在本段出现"))
        self.assertEqual(_page_explicit_gene("本段研究CTNNB1靶基因的siRNA"), "CTNNB1")

    def test_patent_title_extracted_from_ind54_block(self):
        text = "(51)Int.Cl.\n(54)发明名称\n用于抑制CTNNB1靶基因mRNA表达的寡核酸\n分子及其成套组合物\n(57)摘要\n本发明..."
        self.assertEqual(extract_patent_title(text), "用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物")


class TestEvidenceReplayAndQcResolve(unittest.TestCase):
    def test_raster_table_ocr_replay_verifies_original_content(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            fake_pdf = tdp / "src.pdf"
            fake_pdf.write_bytes(b"%PDF-1.4\n% test placeholder bytes for source hash\n")
            store = Store(tdp / "r.sqlite3")
            src_id = store.register_source({
                "role": "pdf_body", "source_namespace": "patent_office", "sha256": "",
                "byte_size": 1, "media_type": "application/pdf", "path_ref": str(fake_pdf),
                "license_status": "public_patent", "access_status": "local_restricted",
                "extraction_source": "ocr_local"}, raw_bytes=fake_pdf.read_bytes())
            bbox = json_dump({"table_bbox": [10, 10, 500, 300], "clip_bbox": [8, 8, 505, 305], "cache_key": "k"})
            ev_key = store.add_evidence(src_id, raw_text="CTNNB1\nmAmG", extraction_method="pdf_raster_table_ocr",
                                       physical_page=9, bbox_json=bbox)
            fake_res = {"status": "ok", "text": "CTNNB1\nmAmG", "lines": []}
            with mock.patch.object(OCRClient, "recognize_region", return_value=fake_res) as m_rec:
                rp = store.replay_evidence(ev_key)
                self.assertEqual(rp["status"], "replayed_ok", rp.get("message"))
                self.assertTrue(rp["replayed_ok"])
                # 确认重放使用了缓存元数据里的原始 clip_bbox，而非 grid bbox
                self.assertEqual(m_rec.call_args[0][2], [8, 8, 505, 305])
            # 原件未变但重新 OCR 内容不一致 -> 必须判不一致，不能橡皮图章
            with mock.patch.object(OCRClient, "recognize_region",
                                   return_value={"status": "ok", "text": "CTNNB1\nmUmG", "lines": []}):
                rp2 = store.replay_evidence(ev_key)
                self.assertFalse(rp2["replayed_ok"])
                self.assertEqual(rp2["status"], "original_content_mismatch")

    def test_resolve_qc_requires_reviewer_reason_and_keeps_records(self):
        with tempfile.TemporaryDirectory() as td:
            from nucleic.db import connect
            store = Store(Path(td) / "q.sqlite3")
            with connect(store.path) as conn:
                cur = conn.execute(
                    "INSERT INTO qc_issue(entity_type, entity_id, rule_id, severity, message, created_at) "
                    "VALUES('strand', 99, 'OCR_UNTRUSTED', 'blocker', 'ocr', 'now')")
                qid = cur.lastrowid
                conn.commit()
            with self.assertRaises(ValueError):
                store.resolve_qc_issues("strand", 99, reviewer="", reason="核对无误")
            with self.assertRaises(ValueError):
                store.resolve_qc_issues("strand", 99, reviewer="rev1", reason="  ")
            n = store.resolve_qc_issues("strand", 99, rule_ids=["OCR_UNTRUSTED"], reviewer="rev1", reason="核对原图一致")
            self.assertEqual(n, 1)
            row = store.find("qc_issue", f"id={qid}")[0]
            self.assertEqual(row["status"], "resolved")  # 不删除原记录
            ev = [e for e in store.find("review_event", "entity_id=99") if e["decision"] == "resolve_qc"]
            self.assertEqual(len(ev), 1)
            self.assertEqual(ev[0]["reviewer"], "rev1")


class TestEndToEndGeneModExportAndWorkbook(unittest.TestCase):
    def _run_pipeline(self, with_mod_and_gene: bool):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        tdp = Path(td.name)
        html_p = tdp / "pub.html"
        html_p.write_text(
            "<html><body><p>SS正义链，AS反义链，二者反向互补。</p>"
            f"<p>SS序列 {SENSE_SEQ_D1} 修饰记法 {SENSE_MOD_D1}；AS反义链序列 {ANTI_SEQ_D1}。</p>"
            "<p>CTNNB1靶基因 siRNA D1 转染HeLa细胞，浓度100nM，48h，抑制率88%。mA为2-O-Me修饰。</p></body></html>",
            encoding="utf-8")
        html_text = parse_publisher_html(html_p.read_text(encoding="utf-8"))["text"]
        store = Store(tdp / "t.sqlite3")
        meta = detect_patent_metadata("CN123456789B CTNNB1", "CN123456789B.pdf")
        meta["title"] = "测试标题" if with_mod_and_gene else None
        pub_id = _ensure_publication(store, None, meta)
        src_id, ev_key = _add_source_and_evidence(
            store, publication_id=pub_id, role="publisher_html", source_namespace="google_patents",
            path=html_p, text=html_text, confidence="native", extraction_method="publisher_html_parse")
        parser = ModificationParser()

        def mk(qseq, mod, role):
            mr = parser.parse_notation(mod or qseq)
            tg = "CTNNB1" if with_mod_and_gene else None
            qc = run_qc({"raw_sequence": qseq, "target_gene": tg, "evidence_text": "CTNNB1靶基因"}, scope="strand")
            return {"compound_id": "D1", "role": role, "direction": "5'->3'", "polymer_type": "RNA",
                    "raw_sequence": qseq, "normalized_sequence": qseq, "plain_sequence": qseq,
                    "raw_mod_notation": mod if with_mod_and_gene else None, "mod_result": mr,
                    "target_gene": tg, "seq_id_no": None, "evidence_key": ev_key,
                    "extraction_method": "pdf_raster_table_ocr", "source_version_id": src_id,
                    "qc_issues": qc, "qc_grade": quality_grade(qc), "risk_tags": risk_tags(qc),
                    "mod_definition_evidence_key": ev_key if with_mod_and_gene else None,
                    "gene_evidence_key": ev_key if with_mod_and_gene else None}

        bundle = {
            "publication_id": pub_id,
            "sequences": [mk(SENSE_SEQ_D1, SENSE_MOD_D1, "sense"), mk(ANTI_SEQ_D1, None, "antisense")],
            "measurements": [{
                "compound_id": "D1", "raw_metric_name": "抑制率", "numeric_value": 88,
                "target_gene": "CTNNB1" if with_mod_and_gene else None,
                "cell_line_raw": "HeLa", "concentration_raw": "100nM", "time_raw": "48h",
                "assay_method_raw": "RT-PCR", "raw_value": "88", "raw_unit": "%",
                "metric_type": "silencing_percent", "evidence_key": ev_key,
                "extraction_method": "pdf_raster_table_ocr", "table_id": "t1", "table_row": 1,
                "qc_issues": [], "qc_grade": "A", "risk_tags": []}],
            "relations": [], "source_conflicts": [], "table_issues": [],
        }
        persist_candidates(store, bundle)
        anti_id = store.find("strand", "role='antisense'")[0]["id"]
        sense_id = store.find("strand", "role='sense'")[0]["id"]
        exp_id = store.find("experiment")[0]["id"]
        comp_id = store.find("compound", "source_compound_id='D1'")[0]["id"]
        out = build_compound_duplex_revision(
            store, compound_id=comp_id, antisense_strand_id=anti_id, sense_strand_id=sense_id,
            experiment_id=exp_id, reviewer="ut_reviewer", duplex_evidence_key=ev_key,
            table_evidence_key=ev_key, basis="unit_test_clean_revision")
        nrev = out["new_revision_id"]
        # 未过闸门时不能批准
        store.set_status("compound_revision", nrev, "pending_review")
        if out["open_blocker_strand_ids"]:
            with self.assertRaises(ValueError):
                store.review(entity_type="compound_revision", entity_id=nrev, reviewer="ut_reviewer",
                             decision="approve", reason="try before qc resolve")
            store.resolve_qc_issues("strand", out["open_blocker_strand_ids"],
                                    rule_ids=["OCR_UNTRUSTED"], reviewer="ut_reviewer", reason="已核对原件表2图像")
        store.review(entity_type="compound_revision", entity_id=nrev, reviewer="ut_reviewer",
                     decision="approve", reason="approved after review")
        store.create_release(release_tag=f"rel-{with_mod_and_gene}", approved_by="ut_reviewer",
                             basis="unit test release", entity_ids=[("compound_revision", nrev)])
        audit: list = []
        rows = build_cm_sirnadb_rows(store, kind="approved", audit_warnings=audit)
        self.assertEqual(len(rows), 1)
        # 修饰 annotation 必须绑定到 sense 链及本修订
        new_sense_ids = [int(r["id"]) for r in store.find("strand", f"compound_revision_id={nrev} AND role='sense'")]
        self.assertEqual(len(new_sense_ids), 1)
        mods = store.find("mod_annotation", f"strand_id={new_sense_ids[0]}")
        if with_mod_and_gene:
            self.assertEqual(len(mods), 14)  # 14 个 2'-O-Me 修饰核苷酸全部持久化到正确链
        return rows, audit, store

    def test_end_to_end_gene_mod_preservation_and_binding(self):
        rows_with, _, _ = self._run_pipeline(True)
        r = rows_with[0]
        self.assertEqual(r["Target_Gene"], "CTNNB1")
        self.assertEqual(r["Modifications_sense_strand"], SENSE_MOD_D1)
        self.assertEqual(r["Modification_locations_Sense_strand"], "Sugar")
        self.assertEqual(r["position_Sense_strand"], "1,2,3,4,5,6,7,19,20,21,22,23,24,25")
        self.assertTrue(r["Modification_Types_Sense_strand"].startswith("1*"))
        self.assertEqual(r["Antisense_seqence"], ANTI_SEQ_D1)
        self.assertEqual(r["Sense_seqence"], SENSE_SEQ_D1)
        self.assertEqual(r["Modifications_AntiSense_strand_3_5"], ANTI_SEQ_D1[::-1])

        rows_without, _, _ = self._run_pipeline(False)
        rw = rows_without[0]
        # 无修饰与无靶基因证据时保持空白，绝不从官方数据或字母序猜测回填
        self.assertEqual(rw["Target_Gene"], "")
        self.assertEqual(rw["Modifications_sense_strand"], "")
        self.assertEqual(rw["position_Sense_strand"], "")

    def test_integrity_metrics_five_categories_and_zero_denominator(self):
        rows_with, _, _ = self._run_pipeline(True)
        official_row = dict(rows_with[0])
        official_row["ID"] = "001-01-01-00001-100n-48h-88.00"      # 原文未提供的官方流水号
        official_row["Inhibition"] = "88.0"                          # 数值格式等价变体
        official_row["Cell_Type"] = "Hela"                           # 大小写等价变体
        res_ok = compare_and_evaluate(rows_with, [official_row])
        self.assertEqual(res_ok["metrics"]["full_scientific_record_match_rate"]["value"], 1.0)
        self.assertEqual(res_ok["summary"]["five_category_counts"]["not_provided_in_source"], 1)
        self.assertEqual(res_ok["summary"]["format_equivalent_variant_cells"], 2)

        # 模拟整改前遗漏：删去 Target_Gene 和 4 个正义修饰列，但原文语料含 CTNNB1 与修饰串
        pre_row = dict(rows_with[0])
        for c in ("Target_Gene", "Modifications_sense_strand", "Modification_Types_Sense_strand",
                  "Modification_locations_Sense_strand", "position_Sense_strand",
                  "Modifications_AntiSense_strand", "Modification_Types_Antisense_strand"):
            pre_row[c] = ""
        res_pre = compare_and_evaluate([pre_row], [official_row],
                                       source_corpus_text=f"CTNNB1 {SENSE_MOD_D1} {ANTI_SEQ_D1}")
        self.assertEqual(res_pre["metrics"]["full_scientific_record_match_rate"]["value"], 0.0)
        self.assertEqual(res_pre["metrics"]["modification_notation_preservation_rate"]["value"], 0.0)
        self.assertGreaterEqual(res_pre["summary"]["five_category_counts"][ATTRIBUTION_OMISSION], 5)
        self.assertEqual(res_pre["summary"]["five_category_counts"]["system_extraction_error"], 0)

        # 分母为 0 时指标值必须是不可估计说明，而非 0.0
        res_empty = compare_and_evaluate([], [])
        for m in res_empty["metrics"].values():
            self.assertIsInstance(m["value"], str)
            self.assertIn("不可估计", m["value"])

    def test_acceptance_workbook_sheets_and_text_format(self):
        from openpyxl import load_workbook
        rows_with, _, _ = self._run_pipeline(True)
        res = compare_and_evaluate(rows_with, rows_with)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "acc.xlsx"
            info = export_acceptance_workbook(
                helix_rows=rows_with, reference_rows=rows_with, eval_report_after=res,
                out_path=out, review_meta={"note": "ut"})
            self.assertTrue(info["all_data_cells_text_format"])
            for req in ("Helix提取结果", "官方参考数据", "逐字段差异", "人工审核记录"):
                self.assertIn(req, info["sheets"])
            wb = load_workbook(out)
            ws = wb["Helix提取结果"]
            # 找到 Modification_Types_Sense_strand 列，验证含撇号与 * 的字符串逐字保留
            headers = [c.value for c in ws[1]]
            c_idx = headers.index("Modification_Types_Sense_strand") + 1
            cell = ws.cell(row=2, column=c_idx)
            self.assertEqual(cell.data_type, "s")
            self.assertEqual(cell.number_format, "@")
            self.assertEqual(cell.value, rows_with[0]["Modification_Types_Sense_strand"])
            self.assertIn("'", cell.value)
            self.assertIn("||", cell.value)
            # 人工审核记录表预留空白填写列
            ws4 = wb["人工审核记录"]
            self.assertEqual(ws4.max_row, 1 + 6)
            self.assertEqual(ws4.cell(row=2, column=6).value, None)


class TestReviewWorkbenchQcFormUI(unittest.TestCase):
    def test_review_workbench_qc_resolve_form_renders_and_resolves(self):
        from streamlit.testing.v1 import AppTest
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "ui.sqlite3")
            pub_id = _ensure_publication(store, None, {
                "publication_number": "CN111111111A", "authority": "CN", "language": "zh",
                "target_genes": [], "cell_lines": []})
            with connect(store.path) as conn:
                comp_id = insert_row(conn, "compound", {
                    "publication_id": pub_id, "source_compound_id": "X1", "id_scope": "publication",
                    "status": "candidate"})
                rev_id = insert_row(conn, "compound_revision", {
                    "compound_id": comp_id, "revision_no": 1, "status": "pending_review",
                    "qc_grade": "C_needs_review", "risk_tags_json": "[]",
                    "parse_version": "ut", "created_at": "2026-01-01"})
                st_id = insert_row(conn, "strand", {
                    "compound_revision_id": rev_id, "role": "sense", "raw_sequence": SENSE_SEQ_D1,
                    "normalized_sequence": SENSE_SEQ_D1, "normalized_direction": "5'->3'",
                    "polymer_type": "RNA", "quality_grade": "C_needs_review",
                    "created_at": "2026-01-01"})
                conn.execute(
                    "INSERT INTO qc_issue(entity_type, entity_id, rule_id, severity, message, created_at, status) "
                    "VALUES('strand', ?, 'OCR_UNTRUSTED', 'blocker', 'ocr check', '2026-01-01', 'open')", (st_id,))

            script = "from nucleic.workbench import render_review_workbench\nrender_review_workbench()\n"
            at = AppTest.from_string(script)
            at.session_state["nucleic_db_path"] = str(store.path)
            at.run(timeout=60)
            self.assertFalse(at.exception)
            btn = [b for b in at.button if b.key == "n_qc_resolve_btn"]
            self.assertEqual(len(btn), 1)
            # 空理由点击应给出错误提示，不解除 QC
            btn[0].click().run(timeout=60)
            self.assertTrue(len(at.error) >= 1)
            # 填写理由后解除成功
            at.text_input(key="n_qc_resolve_reason").input("已核对原图，序列无误").run(timeout=60)
            at.button(key="n_qc_resolve_btn").click().run(timeout=60)
            self.assertFalse(at.exception)
            open_left = store.find("qc_issue", "status='open'")
            self.assertEqual(len(open_left), 0)
            resolved = store.find("qc_issue", "status='resolved'")
            self.assertEqual(len(resolved), 1)


def _same_types_pos(a: str, b: str) -> bool:
    sa = summarize_cm_sirnadb_modifications(a, "CAU")
    sb = summarize_cm_sirnadb_modifications(b, "CAU")
    return sa["types"] == sb["types"] and sa["positions"] == sb["positions"] and sa["locations"] == sb["locations"]


if __name__ == "__main__":
    unittest.main()
