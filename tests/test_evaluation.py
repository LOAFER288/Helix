"""验证离线题集的来源和判分规则。"""

import unittest
from collections import Counter
from unittest.mock import patch

from evaluation import ablation, eval as evaluation, smoke


class EvaluationTests(unittest.TestCase):
    def test_answer_must_cite_the_expected_source(self):
        item = dict(id="case", query="示例", expected_doc_ids=["correct"], expected_keywords=["结果"])
        answer = dict(answer="结果", hits=[{"doc_id": "other"}, {"doc_id": "correct"}],
                      retrieval={"mode": "bm25"}, used_llm=True, invalid_citations=[],
                      latency_ms=1, uncited_refs=[])
        with patch.object(smoke.json, "loads", return_value=[item]), patch.object(
                smoke.qa, "answer_question", return_value=answer):
            for citations in ([], [1], [2]):
                answer["citations"] = citations
                self.assertEqual(smoke.run_smoke(with_llm=True)["passed"], int(citations == [2]))

    def test_dataset(self):
        items = evaluation.questions()
        self.assertEqual(Counter(item["route"] for item in items), {"rag": 20, "sql": 15, "hybrid": 15})
        self.assertEqual(len({item["id"] for item in items}), 50)
        self.assertEqual(len({item["query"] for item in items}), 50)
        for item in items:
            if item["route"] != "rag":
                self.assertTrue(item["column"])
                self.assertIsInstance(item["expected"], list)
            if item["route"] != "sql":
                self.assertTrue(item["expected_doc_ids"])
                for doc in item["expected_doc_ids"]:
                    kind, name = doc.split(":")
                    folder = {"pmid": "literature", "label": "regulatory"}[kind]
                    self.assertTrue((evaluation.ROOT / "data" / folder / (name + ".md")).is_file(), doc)

    def test_hybrid_checks_both_components_even_if_misrouted(self):
        item = dict(id="test", route="hybrid", query="示例", column="name", expected=["a", "b"],
                    expected_doc_ids=["doc1", "doc2"])
        result = dict(ok=True, rows=[{"name": "b"}, {"name": "a"}], columns=["name"], truncated=False, error="")
        with patch.object(evaluation, "match_template", return_value=object()), \
             patch.object(evaluation, "answer_sql_question", return_value=result) as sql, \
             patch.object(evaluation, "retrieve", return_value=([{"doc_id": "doc2"}], {})) as retrieve, \
             patch.object(evaluation, "classify_route", return_value={"route": "rag"}) as route:
            row = evaluation.score(item, "temp")
            self.assertTrue(row["sql_ok"] and row["hit"])
            self.assertFalse(row["passed"])
            self.assertFalse(sql.call_args.kwargs["log"])
            self.assertFalse(retrieve.call_args.kwargs["use_vector"])
            route.return_value = {"route": "hybrid"}
            self.assertTrue(evaluation.score(item, "temp")["passed"])
            result["rows"].append({"name": "a"})
            self.assertFalse(evaluation.score(item, "temp")["sql_ok"])
            result["rows"].pop()
            retrieve.return_value = ([], {})
            self.assertFalse(evaluation.score(item, "temp")["passed"])

    def test_unknown_sql_never_falls_back_to_model(self):
        item = dict(id="test", route="sql", query="示例", column="x", expected=[1])
        with patch.object(evaluation, "match_template", return_value=None), \
             patch.object(evaluation, "answer_sql_question") as sql:
            row = evaluation.score(item, "temp")
            sql.assert_not_called()
            self.assertFalse(row["sql_ok"])
            self.assertIsNone(row["hit"])
            self.assertIn(("查表题 SQL 结果", 0, 1), list(evaluation.metrics([row])))
            self.assertIn(("混合题 SQL 结果", 0, 0), list(evaluation.metrics([row])))

    def test_ablation_metrics_and_literature_subset(self):
        items = ablation.literature_questions()
        self.assertEqual(len(items), 35)
        self.assertTrue(all(item["expected_doc_ids"] for item in items))
        sample = [
            {"expected_doc_ids": ["d1"]},
            {"expected_doc_ids": ["d2"]},
            {"expected_doc_ids": ["d3"]},
        ]
        stats = ablation.summarize(sample, [["d1"], ["x", "d2"], ["x"] * 10 + ["d3"]])
        self.assertEqual((stats["questions"], stats["hit5"], stats["hit10"]), (3, 2, 2))
        self.assertAlmostEqual(stats["mrr10"], 0.5)
        with self.assertRaises(ValueError):
            ablation.summarize([], [])
        with self.assertRaises(ValueError):
            ablation.summarize(sample, [["d1"]])
