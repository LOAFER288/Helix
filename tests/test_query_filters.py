"""用临时 SQLite 库核对同一组筛选条件在列表、计数和分布中的含义。"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

import database
from rag import sql_agent


class FilterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "filters.db")
        with contextlib.redirect_stdout(io.StringIO()):
            database.init_database(self.path)
        with contextlib.closing(database.connect(self.path)) as conn:
            conn.executemany(
                "INSERT INTO pipeline(drug_name, target_gene, delivery_system, company, highest_phase, status) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                [
                    ("A", "PCSK9", "GalNAc", "Novartis", "Approved", "Approved"),
                    ("B", "TTR", "Lipid nanoparticle", "Alnylam", "Approved", "Approved"),
                    ("C", "PCSK9", "GalNAc", "Alnylam", "Phase 3", "Active"),
                    ("D", "TTR", "GalNAc", "Alnylam", "Phase 2", "Active"),
                    ("E", "TTR", "GalNAc", "Alnylam", "Phase 3", "Completed"),
                ],
            )
            conn.executemany(
                "INSERT INTO trials(nct_id, title, status, phase) VALUES(?, ?, ?, ?)",
                [
                    ("NCT00000001", "Inclisiran", "COMPLETED", "PHASE3"),
                    ("NCT00000002", "Inclisiran", "COMPLETED", "PHASE2"),
                    ("NCT00000003", "Inclisiran", "TERMINATED", "PHASE3"),
                    ("NCT00000004", "Other", "WITHDRAWN", "PHASE3"),
                    ("NCT00000005", "Other", "COMPLETED", "PHASE3"),
                ],
            )
            conn.commit()

    def ask(self, text, **kwargs):
        # 模板未命中时直接报错，禁止测试发起真实模型请求。
        result = sql_agent.answer_sql_question(text, db_path=self.path, llm=object(), log=False, **kwargs)
        self.assertTrue(result["ok"], result["error"])
        self.assertFalse(result["used_llm"])
        return result

    def test_pipeline_filters_and_counts(self):
        cases = {
            "已获批的 PCSK9 靶向药物": ["A"],
            "Alnylam 的三期在研管线": ["C"],
            "TTR 靶点的在研管线": ["D"],
            "已获批的 GalNAc 管线": ["A"],
            "已获批的 Alnylam GalNAc 管线": [],
        }
        for subject, expected in cases.items():
            with self.subTest(subject=subject):
                listing = self.ask(subject + "有哪些？")
                self.assertEqual([row["drug_name"] for row in listing["rows"]], expected)
                self.assertEqual(self.ask(subject + "有几条？")["rows"], [{"管线数量": len(expected)}])

    def test_trial_list_and_count(self):
        listing = self.ask("已完成的三期临床试验有哪些？")
        self.assertEqual([row["nct_id"] for row in listing["rows"]], ["NCT00000001", "NCT00000005"])
        count = self.ask("已完成的三期临床试验有多少项？")
        self.assertEqual(count["rows"], [{"试验数量": 2}])
        self.assertIn("**2**", count["answer"])
        self.assertNotIn("**1**", count["answer"])
        specific = self.ask("Inclisiran 已完成的三期临床试验有哪些？")
        self.assertEqual([row["nct_id"] for row in specific["rows"]], ["NCT00000001"])

    def test_status_filters(self):
        for status, expected in (("终止", ["TERMINATED"]), ("撤回", ["WITHDRAWN"]),
                                 ("终止或撤回", ["TERMINATED", "WITHDRAWN"])):
            with self.subTest(status=status):
                listing = self.ask(status + "的临床试验有哪些？")
                self.assertEqual([row["status"] for row in listing["rows"]], expected)
                self.assertEqual(self.ask(status + "的临床试验有几项？")["rows"], [{"试验数量": len(expected)}])

    def test_grouping_preserves_filters(self):
        result = self.ask("已完成的临床试验分期分布")
        self.assertEqual(result["rows"], [{"分期": "PHASE3", "数量": 2}, {"分期": "PHASE2", "数量": 1}])
        result = self.ask("Alnylam 三期管线的状态分布")
        self.assertEqual(result["rows"], [{"状态": "Active", "数量": 1}, {"状态": "Completed", "数量": 1}])

    def test_total_before_query_limit_and_display_limit(self):
        with contextlib.closing(database.connect(self.path)) as conn:
            conn.executemany("INSERT INTO trials(nct_id, title) VALUES(?, ?)",
                             [(f"NCT{idx:08d}", "Extra") for idx in range(6, 121)])
            conn.commit()
        for cap, returned in ((200, 100), (3, 3)):
            with self.subTest(cap=cap):
                result = self.ask("列出全部临床试验", max_rows=cap)
                self.assertEqual(result["total_count"], 120)
                self.assertEqual(result["row_count"], returned)
                self.assertEqual(len(result["rows"]), returned)
                self.assertTrue(result["truncated"])
                self.assertIn("**120**", result["answer"])
                self.assertIn(f"前 {min(20, returned)} 条", result["answer"])
                self.assertNotIn("_matched_total", result["columns"])
                self.assertNotIn("_matched_total", result["rows"][0])

    def test_queries_cannot_read_private_tables(self):
        for query in ("SELECT user_query FROM chat_logs", "SELECT COUNT(*) FROM tool_logs",
                      "WITH t AS (SELECT comment FROM feedback) SELECT * FROM t"):
            with self.subTest(query=query):
                result = sql_agent.execute_sql(query, db_path=self.path)
                self.assertFalse(result["ok"])
                self.assertEqual(result["rows"], [])

    def test_followup_keeps_original_question_in_both_logs(self):
        sql_agent.answer_sql_question("已获批的 PCSK9 靶向药物有哪些？", db_path=self.path,
                                      llm=object(), original_query="其中已获批的呢？")
        with contextlib.closing(database.connect(self.path, readonly=True)) as conn:
            row = conn.execute(
                "SELECT user_query, nl_query FROM chat_logs JOIN tool_logs ON chat_logs.id=tool_logs.log_id"
            ).fetchone()
            self.assertEqual(tuple(row), ("其中已获批的呢？", "其中已获批的呢？"))
