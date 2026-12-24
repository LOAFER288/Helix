"""BR-4 描述文本层候选入库测试：证据可登记、原始值保留、不绕过审核闸门。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nucleic.br_description_ingest import ingest_description_sequences
from nucleic.db import init_db, integrity_check
from nucleic.store import Store

HTML = """<html><body><section itemprop="description">
<table><tr><td>Sense (SEQ ID NO: 1)</td><td>5′-mAmGmCUUAGCAUCAGUdTdT-3′</td></tr>
<tr><td>Antisense (SEQ ID NO: 2)</td><td>5′-mAAGCUGAUGCUAAGCUmU-3′</td></tr>
</section></body></html>"""


class TestDescriptionIngest(unittest.TestCase):
    def test_registers_replayable_evidence_and_raw_candidates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            html = root / "pub.html"
            html.write_text(HTML, encoding="utf-8")
            db = root / "test.sqlite3"
            init_db(db)
            store = Store(db)
            bundle = {"sequences": [], "measurements": [], "relations": [], "evidence_keys": [],
                      "br_pipeline": {"source_url": "https://patents.google.com/patent/TEST/en"}}
            stats = ingest_description_sequences(store, bundle, html_aux_path=html, max_sequences=10)
            self.assertEqual(stats["sequences_added"], 2)
            self.assertEqual(len(bundle["sequences"]), 2)
            self.assertEqual(bundle["sequences"][0]["extraction_method"], "publisher_html_table")
            self.assertEqual(bundle["sequences"][0]["role"], "unknown")
            self.assertTrue(isinstance(bundle["sequences"][0]["qc_grade"], str) and bundle["sequences"][0]["qc_grade"])
            self.assertEqual(bundle["sequences"][0]["source_version_id"], stats["source_version_id"])
            rep = store.replay_evidence(bundle["sequences"][0]["evidence_key"])
            self.assertTrue(rep["checksum_ok"])
            self.assertIn(rep["status"], ("replayed_ok", "reextract_unsupported"))
            self.assertEqual(integrity_check(db)["integrity"], "ok")


if __name__ == "__main__":
    unittest.main()
