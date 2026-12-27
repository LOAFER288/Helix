"""Tests for full-text-primary main QA retrieval on the 548-paper corpus."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rag.expansion_qa import augment_hits, fulltext_limit_for_context
from rag.qa import answer_question
from test_topic_cards_and_fulltext_qa import _published_store


def _core_hits(n=6):
    return [{"chunk_id": f"core-{i}", "doc_id": f"doc-{i}", "title": f"核心摘要 {i}",
             "text": "siRNA delivery mechanism", "source_type": "literature",
             "retrievers": ["bm25"]} for i in range(n)]


class FulltextPrimaryQaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = _published_store(self.tmp)
        self.env = patch.dict(os.environ, {"HELIX_LITERATURE_HUB": "1",
                                           "HELIX_LITERATURE_ROOT": self.tmp}, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_fulltext_primary_mode(self):
        with patch("rag.expansion_qa._CLIENT_CACHE", {}):
            hits, info = augment_hits(_core_hits(), "什么是 siRNA？")
        self.assertEqual(info["enabled"], True)
        self.assertEqual(info["mode"], "fulltext_primary")
        self.assertEqual(info["limit"], 8)
        self.assertEqual(info["core_kept"], 4)
        fulltext = [h for h in hits if h["source_type"] == "开放获取全文"]
        self.assertGreater(len(fulltext), 0)
        self.assertEqual(hits[:len(fulltext)], fulltext)
        self.assertEqual(hits[len(fulltext):], _core_hits()[:4])
        self.assertTrue(all(h.get("sha256") and h.get("chunk_id") for h in fulltext))

    def test_structured_sql_route_keeps_core_first(self):
        limit, core_first = fulltext_limit_for_context("已获批的 siRNA 药物有哪些？")
        self.assertEqual((limit, core_first), (4, True))
        limit2, core_first2 = fulltext_limit_for_context("（结构化查询未成功：无匹配模板）")
        self.assertEqual((limit2, core_first2), (8, False))
        with patch("rag.expansion_qa._CLIENT_CACHE", {}):
            hits, info = augment_hits(_core_hits(), "什么是 siRNA？", limit=limit,
                                      core_first=core_first)
        self.assertEqual(info["mode"], "core_primary")
        self.assertEqual(hits[0]["chunk_id"], "core-0")
        self.assertIn("开放获取全文", [h["source_type"] for h in hits])

    def test_env_overrides_and_disable(self):
        with patch.dict(os.environ, {"HELIX_QA_FULLTEXT_LIMIT": "3", "HELIX_QA_CORE_KEEP": "2"}):
            with patch("rag.expansion_qa._CLIENT_CACHE", {}):
                hits, info = augment_hits(_core_hits(), "什么是 siRNA？")
        self.assertEqual(info["limit"], 3)
        self.assertEqual(info["core_kept"], 2)
        self.assertLessEqual(len(hits), 5)
        with patch.dict(os.environ, {"HELIX_QA_FULLTEXT": "0"}):
            hits, info = augment_hits(_core_hits(), "什么是 siRNA？")
        self.assertEqual(hits, _core_hits())
        self.assertFalse(info["enabled"])

    def test_answer_question_injects_fulltext_primary(self):
        class _FakeLLM:
            def chat(self, messages, **kwargs):
                return {"content": "依据 [S1] 与 [S2] 的说明。", "model": "mock"}

        with patch("rag.expansion_qa._CLIENT_CACHE", {}), \
                patch("rag.qa.retrieve", return_value=(_core_hits(5),
                      {"mode": "hybrid", "bm25_hits": 5, "vector_hits": 0, "vector_error": ""})), \
                patch("rag.llm.DeepSeekClient", return_value=_FakeLLM()):
            result = answer_question("什么是 siRNA？", log=False)
        self.assertEqual(result["retrieval"]["fulltext"]["mode"], "fulltext_primary")
        self.assertEqual(result["sources"][0]["source_type"], "开放获取全文")
        self.assertEqual(len(result["sources"][0]["sha256"]), 64)
        self.assertEqual(result["citations"], [1, 2])


if __name__ == "__main__":
    unittest.main()
