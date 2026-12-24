"""BR-6 批量提取工作台、页面缓存与审核队列单元测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pymupdf

from nucleic.br_batch import BrBatchWorkbench, cached_page_classification, review_queue_summary
from nucleic.db import init_db
from nucleic.store import Store


def make_pdf(path: Path, text: str = "Patent description 5'-GUCAGUCAGUCAGUCAGUCAG-3'") -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=500, height=400)
    page.insert_text((30, 60), text, fontsize=11)
    doc.save(str(path))
    doc.close()
    return path


class TestBrBatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "batch.sqlite3"
        init_db(self.db)
        self.store = Store(self.db)
        self.pdf = make_pdf(self.root / "P1.pdf")
        self.cache = self.root / "page_cache"

    def tearDown(self):
        self.tmp.cleanup()

    def test_page_classification_cache_and_invalidation(self):
        r1 = cached_page_classification(self.pdf, cache_dir=self.cache)
        self.assertFalse(r1["from_cache"])
        self.assertEqual(r1["pages"], 1)
        r2 = cached_page_classification(self.pdf, cache_dir=self.cache)
        self.assertTrue(r2["from_cache"])
        self.assertEqual(r2["pdf_sha256"], r1["pdf_sha256"])
        make_pdf(self.pdf, "Different content on page 1")
        r3 = cached_page_classification(self.pdf, cache_dir=self.cache)
        self.assertFalse(r3["from_cache"])
        self.assertNotEqual(r3["pdf_sha256"], r1["pdf_sha256"])

    def test_enqueue_dedup_run_pause_resume_and_status(self):
        wb = BrBatchWorkbench(self.store, job_path=self.root / "jobs.json",
                              page_cache_dir=self.cache)
        items = [{"publication": "TEST1", "pdf_path": str(self.pdf)}]
        r1 = wb.enqueue(items)
        r2 = wb.enqueue(items)
        self.assertEqual((r1["created"], r2["reused"]), (1, 1))
        st = wb.status()
        self.assertEqual(st["total"], 1)
        self.assertEqual(st["counts"].get("queued"), 1)
        task_id = st["items"][0]["task_id"]
        wb.pause(task_id)
        self.assertEqual(wb.status()["items"][0]["status"], "cancelled")
        resumed = wb.retry_failed()
        self.assertEqual(resumed["resumed"], [task_id])
        out = wb.run_next()
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["result"]["publication"], "TEST1")
        self.assertEqual(wb.status()["counts"].get("succeeded"), 1)
        self.assertEqual(wb.run_next()["status"], "empty")

    def test_review_queue_summary_reports_policy_and_counts(self):
        wb = BrBatchWorkbench(self.store, job_path=self.root / "jobs.json",
                              page_cache_dir=self.cache)
        wb.enqueue([{"publication": "TEST1", "pdf_path": str(self.pdf)}])
        wb.run_next()
        summary = review_queue_summary(self.store)
        self.assertIn("admission_policy", summary)
        self.assertIn("内容哈希", summary["admission_policy"])
        self.assertGreaterEqual(summary["succeeded_tasks"], 1)
        self.assertIsInstance(summary["table_counts"], dict)


if __name__ == "__main__":
    unittest.main()
