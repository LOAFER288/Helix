"""BR-3 分层页面解析与描述文本层表格解析单元测试（纯离线夹具）。"""

from __future__ import annotations

import unittest

from nucleic.br_pipeline import (extract_description_readout_entries,
                                 extract_description_sequence_entries)
from nucleic.description_html import DESCRIPTION_PARSER_VERSION, parse_description_tables
from nucleic.page_pipeline import (PIPELINE_VERSION, detect_table_row_blocks,
                                   multiscale_sequence_recheck, reconstruct_rows_from_ocr_lines)

HTML_FIXTURE = """<html><body>
<section itemprop="description">
<p>Example 1</p>
<table><tr><td>Compound</td><td>Inhibition (%)</td><td>Concentration</td></tr>
<tr><td>D1</td><td>88</td><td>100nM</td></tr>
<tr><td>D2</td><td>90</td><td>100nM</td></tr></table>
<table><tr><td>Sense (SEQ ID NO: 1)</td><td>5′-mAmGmCUUAGCAUCAGUdTdT-3′</td></tr>
<tr><td>Antisense (SEQ ID NO: 2)</td><td>5′-mAAGCUGAUGCUAAGCUmU-3′</td></tr></table>
</section>
<table><tr><td>US1234A</td><td>Citation only</td></tr></table>
</body></html>"""


class TestDescriptionHtml(unittest.TestCase):
    def test_only_description_section_tables_are_collected(self):
        d = parse_description_tables(HTML_FIXTURE)
        self.assertTrue(d["description_found"])
        self.assertEqual(len(d["tables"]), 2)
        self.assertEqual(DESCRIPTION_PARSER_VERSION, "desc-html-v0.8.0")
        self.assertNotIn("Citation only", str(d["tables"]))

    def test_sequence_and_readout_entries(self):
        seqs = extract_description_sequence_entries(HTML_FIXTURE)
        self.assertEqual(len(seqs), 2)
        self.assertEqual(seqs[0]["seq_id_no"], 1)
        self.assertIn("mAmG", seqs[0]["sequence"])
        self.assertEqual(seqs[0]["seq_id_no"], 1)
        readouts = extract_description_readout_entries(HTML_FIXTURE)
        self.assertEqual(len(readouts), 1)
        self.assertEqual(readouts[0]["numeric_rows"], 2)


class TestPagePipeline(unittest.TestCase):
    def test_ocr_row_and_block_reconstruction(self):
        lines = [
            {"text": "D1", "pdf_bbox": [10, 20, 30, 30], "score": 0.9},
            {"text": "88", "pdf_bbox": [60, 21, 80, 30], "score": 0.9},
            {"text": "D2", "pdf_bbox": [10, 40, 30, 50], "score": 0.9},
            {"text": "90", "pdf_bbox": [60, 41, 80, 50], "score": 0.9},
        ]
        rows = reconstruct_rows_from_ocr_lines(lines)
        self.assertEqual(len(rows), 2)
        self.assertEqual([c["text"] for c in rows[0]["cells"]], ["D1", "88"])
        blocks = detect_table_row_blocks(rows)
        self.assertEqual(len(blocks), 1)

    def test_multiscale_recheck_never_auto_corrects(self):
        class _Client:
            def recognize_region(self, pdf_path, page_no, clip_rect, *, dpi=None):
                txt = "AGCAA" if dpi != 300 else "AGIAA"
                return {"status": "ok", "text": txt, "cache_key": f"k{dpi}"}

        res = multiscale_sequence_recheck(_Client(), pdf_path="x.pdf", page_no=1, clip_rect=[0, 0, 10, 10])
        self.assertIsNone(res["consensus_text"])
        self.assertIn("I", res["suspicious_chars"])
        self.assertTrue(res["requires_human_review"])
        self.assertEqual(res["policy"], "never_auto_correct_sequence_characters")
        self.assertEqual(PIPELINE_VERSION, "page-pipeline-v0.8.0")


if __name__ == "__main__":
    unittest.main()
