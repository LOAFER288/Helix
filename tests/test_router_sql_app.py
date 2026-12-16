#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""路由、SQL 模板、SQL 校验与执行、统一问答入口和 Streamlit 页面的单元测试。

不联网、不调用真实大模型：SQL 模板路径直接用临时数据库真实执行；需要大模型
的部分注入假 llm；页面用 streamlit.testing.v1.AppTest 无头运行。
运行方式（仓库根目录）：
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402
import database  # noqa: E402
from rag import agent, qa, router, sql_agent  # noqa: E402
from rag.chunking import build_index_text  # noqa: E402

PIPELINE_ROWS = [
    ("Patisiran", "TTR", "hATTR amyloidosis with polyneuropathy", "Lipid nanoparticle (LNP)", "Alnylam Pharmaceuticals", "Approved", "Approved", 2018, "NCT00000010", "https://example.test/p1"),
    ("Inclisiran", "PCSK9", "Hypercholesterolemia", "GalNAc conjugate", "Novartis", "Approved", "Approved", 2021, "NCT00000011", "https://example.test/p2"),
    ("Zilebesiran", "AGT", "Hypertension", "GalNAc conjugate", "Alnylam Pharmaceuticals", "Phase 3", "Active", None, "NCT00000012", "https://example.test/p3"),
    ("Belcesiran (DCR-A1AT)", "SERPINA1", "Alpha-1 antitrypsin deficiency", "GalNAc conjugate", "Novo Nordisk", "Phase 2", "Terminated", None, "NCT00000013", "https://example.test/p4"),
    ("ALN-KHK", "KHK", "Type 2 diabetes mellitus", "GalNAc conjugate", "Alnylam Pharmaceuticals", "Phase 2", "Terminated", None, "NCT00000014", "https://example.test/p5"),
]

TRIAL_ROWS = [
    ("NCT00000001", "A Trial of Patisiran in Hepatitis B", "TERMINATED", "Sponsor decision", "PHASE2", "Hepatitis B", "Drug: Patisiran", "Sponsor A", 10, "2020-01-01", "2021-01-01", "https://clinicaltrials.gov/study/NCT00000001", "Patisiran siRNA trial."),
    ("NCT00000002", "A Trial of Inclisiran in Hypercholesterolemia", "COMPLETED", "", "PHASE3", "Hypercholesterolemia", "Drug: Inclisiran", "Sponsor B", 100, "2019-01-01", "2021-06-01", "https://clinicaltrials.gov/study/NCT00000002", "Inclisiran siRNA trial."),
    ("NCT00000003", "A Trial of STP705 in Solid Tumor", "RECRUITING", "", "PHASE1", "Solid tumor", "Drug: STP705", "Sponsor C", 20, "2023-01-01", "", "https://clinicaltrials.gov/study/NCT00000003", "STP705 siRNA trial."),
    ("NCT00000004", "A Trial of ALN-XDH in Gout", "WITHDRAWN", "Study cancelled", "NA", "Gout", "Drug: ALN-XDH", "Sponsor D", None, "2022-01-01", "", "https://clinicaltrials.gov/study/NCT00000004", "ALN-XDH siRNA trial."),
]

DOC_BODY = (
    "GalNAc-siRNA conjugates can cause hepatotoxicity driven by seed-mediated off-target effects. "
    "In this clinical trial, the siRNA was terminated early because of off-target hepatotoxicity. "
    "Chemical modifications such as 2'-5'-RNA reduce off-target binding."
)


class FakeLLM:
    """假的大模型客户端：依次返回预设文本，并记录收到的消息。"""

    model = "deepseek-chat"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def chat(self, messages, temperature=0.0, **kwargs):
        self.calls.append({"messages": messages, "temperature": temperature, "kwargs": kwargs})
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return {
            "content": item,
            "model": self.model,
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "latency_ms": 1,
        }


class SqlFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_root = Path(self._tmp.name) / "测试库"
        self.tmp_root.mkdir(parents=True, exist_ok=True)
        self.db_path = str(self.tmp_root / "测试.db")
        with contextlib.redirect_stdout(io.StringIO()):
            database.init_database(self.db_path)
        conn = database.connect(self.db_path)
        try:
            conn.executemany(
                "INSERT INTO pipeline(drug_name, target_gene, indications, delivery_system, company, highest_phase, status, "
                "approved_year, nct_ids, source_url) VALUES (?,?,?,?,?,?,?,?,?,?)",
                PIPELINE_ROWS,
            )
            conn.executemany(
                "INSERT INTO trials(nct_id, title, status, why_stopped, phase, conditions, interventions, sponsor, enrollment, "
                "start_date, completion_date, url, summary) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                TRIAL_ROWS,
            )
            conn.execute(
                "INSERT INTO documents(doc_id, title, source_type, year, pmid, doi, url, license, content_hash, ingested_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("pmid:111", "GalNAc siRNA hepatotoxicity and off-target effects", "literature", 2024, "111", "", "https://pubmed.ncbi.nlm.nih.gov/111/", "PubMed abstract", "a" * 64, "2026-01-01T00:00:00+00:00"),
            )
            conn.execute(
                "INSERT INTO chunks_fts(doc_id, chunk_id, text) VALUES (?,?,?)",
                ("pmid:111", "pmid:111:000", build_index_text("GalNAc siRNA hepatotoxicity and off-target effects", "Abstract", DOC_BODY)),
            )
            conn.commit()
        finally:
            conn.close()

    def tearDown(self):
        self._tmp.cleanup()

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


class RouterRuleTests(unittest.TestCase):
    def test_structured_questions_route_to_sql(self):
        for query in (
            "已获批的 siRNA 药物有哪些？",
            "靶向 AGT 的在研管线有哪些？",
            "GalNAc 偶联的 siRNA 药物有哪些？",
            "哪些 siRNA 临床试验被终止了？",
            "NCT01234567 是什么试验？",
            "patisiran 有哪些临床试验？",
            "各阶段的管线数量分布",
            "Alnylam 有哪些在研管线？",
        ):
            decision = router.classify_by_rules(query)
            self.assertEqual(decision["route"], "sql", msg=f"{query} -> {decision}")
            self.assertEqual(decision["method"], "rule")

    def test_explanation_questions_route_to_hybrid(self):
        decision = router.classify_by_rules("哪些 siRNA 临床试验被终止了，可能的原因是什么？")
        self.assertEqual(decision["route"], "hybrid")
        self.assertEqual(decision["method"], "rule")
        self.assertIn("原因", decision["reason"])

    def test_literature_questions_route_to_rag(self):
        for query in (
            "patisiran 说明书批准用于治疗什么疾病？",
            "GalNAc-siRNA 的肝毒性机制是什么？如何降低？",
            "量子计算机超导量子比特的工作原理是什么？",
        ):
            decision = router.classify_by_rules(query)
            self.assertEqual(decision["route"], "rag", msg=f"{query} -> {decision}")
            self.assertEqual(decision["method"], "rule")
        # 不含任何关键词的普通问句：默认 rag（交给大模型兜底或直接检索）
        decision = router.classify_by_rules("siRNA 的种子区是第几位到第几位？")
        self.assertEqual(decision["route"], "rag")
        self.assertEqual(decision["method"], "default")

    def test_uncertain_question_defaults_to_rag(self):
        for query in ("法式马卡龙怎么做", "量子计算机超导量子比特是什么", "今天天气怎么样"):
            decision = router.classify_by_rules(query)
            self.assertEqual(decision["route"], "rag", msg=query)
        decision = router.classify_by_rules("法式马卡龙怎么做")
        self.assertEqual(decision["route"], "rag")
        self.assertEqual(decision["method"], "default")
        empty = router.classify_by_rules("   ")
        self.assertEqual(empty["route"], "rag")
        self.assertEqual(empty["method"], "default")

    def test_llm_fallback_only_when_rules_uncertain(self):
        fake = FakeLLM([json.dumps({"route": "sql", "reason": "统计类问题"})])
        decision = router.classify_route("公司整体情况帮我看看", llm=fake)
        self.assertEqual(decision["route"], "sql")
        self.assertEqual(decision["method"], "llm")
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]["kwargs"].get("response_format"), {"type": "json_object"})

        # 规则明确命中时不应该调用大模型
        fake2 = FakeLLM([json.dumps({"route": "sql", "reason": "x"})])
        rule_decision = router.classify_route("已获批的 siRNA 药物有哪些？", llm=fake2)
        self.assertEqual(rule_decision["method"], "rule")
        self.assertEqual(len(fake2.calls), 0)

    def test_llm_fallback_invalid_or_error(self):
        bad = FakeLLM(["不是 JSON"])
        decision = router.classify_route("随便看看", llm=bad)
        self.assertEqual(decision["route"], "rag")
        self.assertEqual(decision["method"], "llm_fallback")

        broken = FakeLLM([RuntimeError("network down")])
        decision2 = router.classify_route("随便看看", llm=broken)
        self.assertEqual(decision2["route"], "rag")
        self.assertEqual(decision2["method"], "default")
        self.assertIn("RuntimeError", decision2["reason"])


class ExtractTests(unittest.TestCase):
    def test_extract_phase(self):
        self.assertEqual(sql_agent.extract_phase("三期临床"), ("3", None))
        self.assertEqual(sql_agent.extract_phase("III期"), ("3", None))
        self.assertEqual(sql_agent.extract_phase("phase 2"), ("2", None))
        self.assertEqual(sql_agent.extract_phase("1/2期"), ("1", "2"))
        self.assertEqual(sql_agent.extract_phase("Phase 1/2"), ("1", "2"))
        self.assertIsNone(sql_agent.extract_phase("已获批的药物"))

    def test_extract_trial_status_priority(self):
        self.assertEqual(sql_agent.extract_trial_status("尚未招募的试验"), "NOT_YET_RECRUITING")
        self.assertEqual(sql_agent.extract_trial_status("正在招募的试验"), "RECRUITING")
        self.assertEqual(sql_agent.extract_trial_status("已完成的试验"), "COMPLETED")
        self.assertEqual(sql_agent.extract_trial_status("被终止的试验"), "TERMINATED")
        self.assertIsNone(sql_agent.extract_trial_status("所有试验"))

    def test_extract_drug_target_delivery_company(self):
        self.assertEqual(sql_agent.extract_drug("patisiran 的管线信息"), "Patisiran")
        self.assertEqual(sql_agent.extract_drug("ALN-TTRSC04 是什么"), "Nucresiran (ALN-TTRSC04)")
        self.assertEqual(sql_agent.extract_drug("靶向 PCSK9 的管线"), None)
        self.assertEqual(sql_agent.extract_target("靶向 PCSK9 的药物"), "PCSK9")
        self.assertIsNone(sql_agent.extract_target("ATTR 淀粉样变"))
        self.assertEqual(sql_agent.extract_delivery("GalNAc 偶联药物"), "GalNAc")
        self.assertEqual(sql_agent.extract_delivery("脂质纳米颗粒递送"), "Lipid nanoparticle")
        self.assertEqual(sql_agent.extract_company("Alnylam 的管线"), "Alnylam")
        self.assertEqual(sql_agent.extract_indication_keyword("治疗高胆固醇的管线"), "cholesterol")


class TemplateTests(SqlFixture):
    def test_template_matching(self):
        cases = {
            "已获批的 siRNA 药物有哪些？": ("pipeline_approved", ()),
            "靶向 AGT 的在研管线有哪些？": ("pipeline_by_target", ("%AGT%",)),
            "GalNAc 偶联的 siRNA 药物有哪些？": ("pipeline_by_delivery", ("%GalNAc%",)),
            "Alnylam 有哪些在研管线？": ("pipeline_by_company", ("%Alnylam%",)),
            "管线中哪些项目被终止了？": ("pipeline_terminated", ()),
            "管线状态分布": ("pipeline_status_distribution", ()),
            "各阶段的管线数量分布": ("pipeline_phase_distribution", ()),
            "一共有多少个 siRNA 管线项目？": ("pipeline_count", ()),
            "三期临床阶段的管线有多少个？": ("pipeline_count_filtered", ("Phase 3",)),
            "三期临床阶段的管线有哪些？": ("pipeline_by_phase", ("Phase 3",)),
            "治疗高胆固醇的管线有哪些？": ("pipeline_by_indication", ("%cholesterol%",)),
            "patisiran 的管线信息": ("pipeline_drug_detail", ("Patisiran",)),
            "NCT00000001 是什么试验？": ("trial_by_nct", ("NCT00000001",)),
            "patisiran 有哪些临床试验？": ("trials_by_drug", ("%Patisiran%", "%Patisiran%", "%Patisiran%")),
            "哪些 siRNA 临床试验被终止了？": ("trials_terminated", ()),
            "正在招募的临床试验有哪些？": ("trials_by_status", ("RECRUITING",)),
            "已完成的三期临床试验有多少项？": ("trials_count_filtered", ("COMPLETED", "%PHASE3%")),
            "有多少个终止的临床试验？": ("trials_count_filtered", ("TERMINATED",)),
            "临床试验按分期分布情况": ("trials_phase_distribution", ()),
            "siRNA 临床试验有哪些": ("trials_list", ()),
        }
        for query, (name, params) in cases.items():
            match = sql_agent.match_template(query)
            self.assertIsNotNone(match, msg=query)
            self.assertEqual(match.name, name, msg=query)
            self.assertEqual(tuple(match.params), params, msg=query)
        self.assertIsNone(sql_agent.match_template("请把管线按公司分组统计数量"))

    def test_answer_sql_question_with_templates(self):
        result = sql_agent.answer_sql_question("已获批的 siRNA 药物有哪些？", db_path=self.db_path, log=False)
        self.assertTrue(result["ok"])
        self.assertEqual(result["template"], "pipeline_approved")
        self.assertEqual(result["row_count"], 2)
        self.assertFalse(result["used_llm"])
        self.assertIn("Patisiran", result["answer"])
        self.assertIn("Inclisiran", result["answer"])
        self.assertIn("LIMIT", result["sql"].upper())

        dist = sql_agent.answer_sql_question("各阶段的管线数量分布", db_path=self.db_path, log=False)
        self.assertTrue(dist["ok"])
        self.assertIn("Phase 2：2", dist["answer"])
        self.assertIn("Approved：2", dist["answer"])

        count = sql_agent.answer_sql_question("一共有多少个 siRNA 管线项目？", db_path=self.db_path, log=False)
        self.assertIn("5", count["answer"])

        filtered_count = sql_agent.answer_sql_question("已完成的三期临床试验有多少项？", db_path=self.db_path, log=False)
        self.assertTrue(filtered_count["ok"])
        self.assertEqual(filtered_count["rows"][0]["试验数量"], 1)
        self.assertIn("1", filtered_count["answer"])

        detail = sql_agent.answer_sql_question("patisiran 的管线信息", db_path=self.db_path, log=False)
        self.assertTrue(detail["ok"])
        self.assertIn("Alnylam", detail["answer"])

        trials = sql_agent.answer_sql_question("哪些 siRNA 临床试验被终止了？", db_path=self.db_path, log=False)
        self.assertEqual(trials["row_count"], 1)
        self.assertIn("NCT00000001", trials["answer"])
        self.assertNotIn("NCT00000004", trials["answer"])

    def test_sql_query_writes_chat_and_tool_logs(self):
        result = sql_agent.answer_sql_question("已获批的 siRNA 药物有哪些？", db_path=self.db_path, session_id="s1", log=True)
        self.assertTrue(result["ok"])
        self.assertIsNotNone(result["log_id"])
        self.assertIsNotNone(result["tool_log_id"])
        logs = self.query("SELECT route, session_id, user_query, sources FROM chat_logs WHERE id = ?", (result["log_id"],))
        self.assertEqual(logs[0][0], "sql")
        self.assertEqual(logs[0][1], "s1")
        self.assertEqual(logs[0][2], "已获批的 siRNA 药物有哪些？")
        self.assertIn("pipeline_approved", logs[0][3])
        tool = self.query("SELECT log_id, sql_ok, row_count, error FROM tool_logs WHERE id = ?", (result["tool_log_id"],))
        self.assertEqual(tool[0], (result["log_id"], 1, 2, ""))

    def test_empty_question_raises(self):
        with self.assertRaises(ValueError):
            sql_agent.answer_sql_question("   ", db_path=self.db_path, log=False)


class ValidateSqlTests(unittest.TestCase):
    def test_adds_or_clamps_limit(self):
        sql, err = sql_agent.validate_sql("SELECT drug_name FROM pipeline")
        self.assertEqual(err, "")
        self.assertTrue(sql.endswith("LIMIT 100"))
        sql2, err2 = sql_agent.validate_sql("SELECT * FROM pipeline LIMIT 9999")
        self.assertEqual(err2, "")
        self.assertTrue(sql2.endswith("LIMIT 200"))
        sql3, err3 = sql_agent.validate_sql("SELECT * FROM pipeline ORDER BY drug_name LIMIT 5")
        self.assertEqual(err3, "")
        self.assertTrue(sql3.endswith("LIMIT 5"))

    def test_strips_code_fence_and_semicolon(self):
        sql, err = sql_agent.validate_sql("```sql\nSELECT COUNT(*) AS n FROM trials;\n```")
        self.assertEqual(err, "")
        self.assertIn("SELECT COUNT(*)", sql)
        self.assertTrue(sql.endswith("LIMIT 100"))
        self.assertNotIn("```", sql)

    def test_allows_with_select(self):
        sql, err = sql_agent.validate_sql("WITH t AS (SELECT * FROM pipeline) SELECT COUNT(*) FROM t")
        self.assertEqual(err, "")
        self.assertTrue(sql.upper().startswith("WITH"))

    def test_rejects_writes_and_dangerous_statements(self):
        for bad in (
            "DELETE FROM pipeline",
            "UPDATE pipeline SET status='x'",
            "INSERT INTO pipeline(drug_name) VALUES ('x')",
            "DROP TABLE pipeline",
            "PRAGMA table_info(pipeline)",
            "ATTACH DATABASE 'x.db' AS x",
            "SELECT * FROM pipeline; DROP TABLE pipeline",
            "SELECT * FROM pipeline WHERE drug_name='x'; SELECT 1",
            "CREATE TABLE x(a int)",
            "ALTER TABLE pipeline ADD COLUMN x TEXT",
            "REPLACE INTO pipeline(drug_name) VALUES ('x')",
        ):
            sql, err = sql_agent.validate_sql(bad)
            self.assertEqual(sql, "", msg=bad)
            self.assertTrue(err, msg=bad)

    def test_rejects_empty_and_syntax_errors(self):
        self.assertTrue(sql_agent.validate_sql("")[1])
        self.assertTrue(sql_agent.validate_sql("SELECT * FROM")[1])
        self.assertTrue(sql_agent.validate_sql("EXPLAIN SELECT * FROM pipeline")[1])


class ExecuteSqlTests(SqlFixture):
    def test_select_returns_rows_and_columns(self):
        result = sql_agent.execute_sql("SELECT drug_name, highest_phase FROM pipeline ORDER BY drug_name LIMIT 2", db_path=self.db_path)
        self.assertTrue(result["ok"])
        self.assertEqual(result["columns"], ["drug_name", "highest_phase"])
        self.assertEqual(len(result["rows"]), 2)
        self.assertFalse(result["truncated"])
        self.assertEqual(result["error"], "")

    def test_truncation_flag(self):
        result = sql_agent.execute_sql("SELECT * FROM pipeline ORDER BY drug_name", db_path=self.db_path, max_rows=2)
        self.assertTrue(result["ok"])
        self.assertEqual(result["row_count"], 2)
        self.assertTrue(result["truncated"])

    def test_readonly_connection_blocks_writes(self):
        result = sql_agent.execute_sql("DELETE FROM pipeline", db_path=self.db_path)
        self.assertFalse(result["ok"])
        self.assertTrue(result["error"])
        conn = sqlite3.connect(self.db_path)
        try:
            count = conn.execute("SELECT COUNT(*) FROM pipeline").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 5)

    def test_bad_table_and_missing_db_are_reported(self):
        bad_table = sql_agent.execute_sql("SELECT * FROM no_such_table", db_path=self.db_path)
        self.assertFalse(bad_table["ok"])
        self.assertIn("no such table", bad_table["error"])

        missing = sql_agent.execute_sql("SELECT * FROM pipeline", db_path=str(self.tmp_root / "不存在.db"))
        self.assertFalse(missing["ok"])
        self.assertTrue(missing["error"])

    def test_timeout_interrupts_slow_query(self):
        slow = (
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 100000000) "
            "SELECT COUNT(*) FROM c"
        )
        result = sql_agent.execute_sql(slow, db_path=self.db_path, timeout_ops=100)
        self.assertFalse(result["ok"])
        self.assertIn("超时", result["error"])


class LlmSqlTests(SqlFixture):
    def test_llm_generates_sql_for_uncovered_question(self):
        fake = FakeLLM([json.dumps({"sql": "SELECT company, COUNT(*) AS n FROM pipeline GROUP BY company", "explanation": "按公司统计数量"})])
        result = sql_agent.answer_sql_question("请把管线按公司分组统计数量", db_path=self.db_path, llm=fake, log=False)
        self.assertTrue(result["ok"])
        self.assertTrue(result["used_llm"])
        self.assertEqual(result["template"], "llm_generated")
        self.assertEqual(result["row_count"], 3)
        self.assertIn("Alnylam", result["answer"])
        self.assertTrue(result["sql"].endswith("LIMIT 100"))
        self.assertIn("json", fake.calls[0]["messages"][0]["content"])
        self.assertIn("pipeline(", fake.calls[0]["messages"][0]["content"])
        self.assertEqual(fake.calls[0]["kwargs"].get("response_format"), {"type": "json_object"})

    def test_retry_with_error_feedback_then_succeeds(self):
        fake = FakeLLM([
            json.dumps({"sql": "DELETE FROM pipeline", "explanation": "错误示例"}),
            json.dumps({"sql": "SELECT COUNT(*) AS n FROM pipeline", "explanation": "总数"}),
        ])
        result = sql_agent.answer_sql_question("请把管线按公司分组统计数量", db_path=self.db_path, llm=fake, log=False)
        self.assertTrue(result["ok"])
        self.assertEqual(len(fake.calls), 2)
        self.assertIn("只允许只读 SELECT", fake.calls[1]["messages"][1]["content"])
        self.assertEqual(result["rows"][0]["n"], 5)

    def test_two_failures_reported_and_logged(self):
        fake = FakeLLM([json.dumps({"sql": "DELETE FROM pipeline", "explanation": "bad"})])
        result = sql_agent.answer_sql_question("请把管线按公司分组统计数量", db_path=self.db_path, llm=fake, log=True)
        self.assertFalse(result["ok"])
        self.assertEqual(len(fake.calls), 2)
        self.assertIn("只允许只读 SELECT", result["error"])
        self.assertIsNotNone(result["log_id"])
        tool = self.query("SELECT sql_ok, error FROM tool_logs WHERE log_id = ?", (result["log_id"],))
        self.assertEqual(tool[0][0], 0)
        self.assertIn("只允许只读 SELECT", tool[0][1])

    def test_missing_key_without_template_raises_llm_error(self):
        with mock.patch("rag.llm.get_env", side_effect=lambda name, default="": default):
            with self.assertRaises(Exception) as ctx:
                sql_agent.answer_sql_question("请把管线按公司分组统计数量", db_path=self.db_path, llm=None, log=False)
        self.assertIn("DEEPSEEK_API_KEY", str(ctx.exception))


class AgentTests(SqlFixture):
    def test_sql_route_end_to_end(self):
        result = agent.answer_query("已获批的 siRNA 药物有哪些？", db_path=self.db_path, log=True)
        self.assertEqual(result["route"], "sql")
        self.assertTrue(result["ok"])
        self.assertEqual(result["row_count"], 2)
        self.assertEqual(result["routing"]["method"], "rule")
        self.assertIsNotNone(result["log_id"])
        self.assertIsNotNone(result["tool_log_id"])
        logs = self.query("SELECT route FROM chat_logs WHERE id = ?", (result["log_id"],))
        self.assertEqual(logs[0][0], "sql")

    def test_rag_route_with_fake_llm(self):
        fake = FakeLLM(["GalNAc-siRNA 的肝毒性可能与脱靶效应有关 [S1]。"])
        result = agent.answer_query(
            "GalNAc-siRNA 的肝毒性机制是什么？",
            db_path=self.db_path,
            llm=fake,
            use_vector=False,
            log=True,
        )
        self.assertEqual(result["route"], "rag")
        self.assertTrue(result["ok"])
        self.assertTrue(result["used_llm"])
        self.assertIn("[S1]", result["answer"])
        self.assertTrue(result["sources"])
        self.assertTrue(result["sources"][0]["cited"])
        self.assertEqual(self.query("SELECT route FROM chat_logs WHERE id = ?", (result["log_id"],))[0][0], "rag")
        self.assertEqual(len(fake.calls), 1)

    def test_hybrid_route_combines_sql_and_literature(self):
        fake = FakeLLM(["终止可能的原因包括申办方决定 [SQL]，文献提示脱靶肝毒性也是终止原因之一 [S1]。"])
        result = agent.answer_query(
            "哪些临床试验被终止了，可能的原因是什么？",
            db_path=self.db_path,
            llm=fake,
            use_vector=False,
            log=True,
        )
        self.assertEqual(result["route"], "hybrid")
        self.assertTrue(result["ok"])
        self.assertTrue(result["sql_ok"])
        self.assertTrue(result["rag_ok"])
        self.assertEqual(result["row_count"], 1)
        self.assertIn("NCT00000001", result["answer"])
        self.assertIn("文献提示", result["answer"])
        self.assertIn("[SQL]", result["answer"])
        self.assertTrue(result["sources"])
        # SQL 结果与参考资料都进入了模型提示词
        user_prompt = fake.calls[0]["messages"][1]["content"]
        self.assertIn("【数据库查询结果", user_prompt)
        self.assertIn("NCT00000001", user_prompt)
        self.assertIn("[S1]", user_prompt)
        logs = self.query("SELECT route, sources FROM chat_logs WHERE id = ?", (result["log_id"],))
        self.assertEqual(logs[0][0], "hybrid")
        self.assertIn("sql", logs[0][1])
        tool = self.query("SELECT sql_ok, row_count FROM tool_logs WHERE id = ?", (result["tool_log_id"],))
        self.assertEqual(tool[0], (1, 1))

    def test_hybrid_without_llm_key_returns_sql_answer_with_note(self):
        with mock.patch("rag.llm.get_env", side_effect=lambda name, default="": default):
            result = agent.answer_query(
                "哪些临床试验被终止了，可能的原因是什么？",
                db_path=self.db_path,
                llm=None,
                use_vector=False,
                log=True,
            )
        self.assertEqual(result["route"], "hybrid")
        self.assertTrue(result["ok"])
        self.assertTrue(result["sql_ok"])
        self.assertFalse(result["rag_ok"])
        self.assertFalse(result["used_llm"])
        self.assertIn("NCT00000001", result["answer"])
        self.assertIn("文献解释未能生成", result["answer"])
        self.assertEqual(self.query("SELECT route FROM chat_logs WHERE id = ?", (result["log_id"],))[0][0], "hybrid")

    def test_sql_route_failure_without_key_is_graceful(self):
        with mock.patch("rag.llm.get_env", side_effect=lambda name, default="": default):
            result = agent.answer_query("请把管线按公司分组统计数量", db_path=self.db_path, llm=None, log=False)
        self.assertEqual(result["route"], "sql")
        self.assertFalse(result["ok"])
        self.assertIn("DEEPSEEK_API_KEY", result["error"])
        self.assertIn("结构化查询失败", result["answer"])

    def test_rag_route_failure_without_key_is_graceful(self):
        with mock.patch("rag.llm.get_env", side_effect=lambda name, default="": default):
            result = agent.answer_query("GalNAc-siRNA 的肝毒性机制是什么？", db_path=self.db_path, llm=None, use_vector=False, log=False)
        self.assertEqual(result["route"], "rag")
        self.assertFalse(result["ok"])
        self.assertIn("DEEPSEEK_API_KEY", result["error"])
        self.assertIn("文献问答失败", result["answer"])

    def test_empty_query_raises(self):
        with self.assertRaises(ValueError):
            agent.answer_query("  ", db_path=self.db_path)


class AppHelperTests(unittest.TestCase):
    def test_filter_pipeline(self):
        rows = [
            {"drug_name": "Patisiran", "target_gene": "TTR", "indications": "amyloidosis", "delivery_system": "Lipid nanoparticle (LNP)", "company": "Alnylam", "highest_phase": "Approved", "status": "Approved", "approved_year": 2018, "nct_ids": "NCT1", "source_url": "u"},
            {"drug_name": "Zilebesiran", "target_gene": "AGT", "indications": "Hypertension", "delivery_system": "GalNAc conjugate", "company": "Alnylam", "highest_phase": "Phase 3", "status": "Active", "approved_year": None, "nct_ids": "NCT2", "source_url": "u"},
        ]
        self.assertEqual(len(app_module.filter_pipeline(rows)), 2)
        self.assertEqual([r["drug_name"] for r in app_module.filter_pipeline(rows, phase="Phase 3")], ["Zilebesiran"])
        self.assertEqual([r["drug_name"] for r in app_module.filter_pipeline(rows, status="Approved")], ["Patisiran"])
        self.assertEqual([r["drug_name"] for r in app_module.filter_pipeline(rows, keyword="galnac")], ["Zilebesiran"])
        self.assertEqual([r["drug_name"] for r in app_module.filter_pipeline(rows, keyword="不存在")], [])

    def test_filter_trials_and_counts(self):
        rows = [
            {"nct_id": "NCT1", "title": "Trial A", "status": "TERMINATED", "phase": "PHASE2", "sponsor": "S", "conditions": "c", "interventions": "i", "why_stopped": "Sponsor decision"},
            {"nct_id": "NCT2", "title": "Trial B", "status": "COMPLETED", "phase": "PHASE3", "sponsor": "S", "conditions": "c", "interventions": "i", "why_stopped": ""},
            {"nct_id": "NCT3", "title": "Trial C", "status": "TERMINATED", "phase": "", "sponsor": "S", "conditions": "c", "interventions": "i", "why_stopped": ""},
        ]
        self.assertEqual(len(app_module.filter_trials(rows, status="TERMINATED")), 2)
        self.assertEqual([r["nct_id"] for r in app_module.filter_trials(rows, phase="PHASE3")], ["NCT2"])
        self.assertEqual([r["nct_id"] for r in app_module.filter_trials(rows, keyword="trial c")], ["NCT3"])
        counts = app_module.table_counts(rows, "status")
        self.assertEqual(counts[0], ("TERMINATED", 2))
        phase_counts = app_module.table_counts(rows, "phase")
        self.assertIn(("（空）", 1), phase_counts)

    def test_rows_to_csv_has_bom_and_header(self):
        rows = [{"drug_name": "Patisiran", "approved_year": 2018}]
        text = app_module.rows_to_csv(rows, [("drug_name", "药物"), ("approved_year", "获批年份")])
        self.assertTrue(text.startswith("\ufeff"))
        lines = text.lstrip("\ufeff").splitlines()
        self.assertEqual(lines[0], "药物,获批年份")
        self.assertEqual(lines[1], "Patisiran,2018")

    def test_pair_messages_groups_qa_and_keeps_orphans(self):
        messages = [
            {"role": "user", "content": "Q1"},
            {"role": "assistant", "result": {"answer": "A1"}},
            {"role": "user", "content": "Q2"},
            {"role": "assistant", "result": {"answer": "A2"}},
            {"role": "user", "content": "Q3"},
        ]
        pairs = app_module._pair_messages(messages)
        self.assertEqual(
            [(p["query"], p["message"] is not None) for p in pairs],
            [("Q1", True), ("Q2", True), ("Q3", False)],
        )
        self.assertEqual(pairs[0]["message"]["result"]["answer"], "A1")
        self.assertEqual(app_module._pair_messages([]), [])


class AppTestTests(SqlFixture):
    def setUp(self):
        super().setUp()
        # 整个测试期间都要保持环境变量生效（AppTest 的每次 rerun 都会重新读环境变量）
        self._env_patch = mock.patch.dict(
            os.environ, {"SIRNA_DB_PATH": self.db_path, "APP_PASSWORD": "", "ADMIN_PASSWORD": "",
                         "ALLOW_LOCAL_DEMO": "1"}, clear=False
        )
        import streamlit as st
        original_option = st.get_option
        address = mock.patch.object(
            st, "get_option", side_effect=lambda key: "127.0.0.1" if key == "server.address" else original_option(key)
        )
        address.start()
        self.addCleanup(address.stop)
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)

    def _run_app(self, env: dict):
        from streamlit.testing.v1 import AppTest

        os.environ.update(env)
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=90)
        at.run()
        return at

    def test_app_renders_and_answers_sql_question_with_feedback(self):
        at = self._run_app({"SIRNA_DB_PATH": self.db_path, "APP_PASSWORD": ""})
        self.assertEqual(list(at.exception), [])
        self.assertEqual([t.label for t in at.tabs], ["智能问答", "管线速查", "试验复盘"])
        metrics = {m.label: m.value for m in at.metric}
        self.assertEqual(metrics["试验总数"], "4")
        self.assertNotIn("问答日志", metrics)
        self.assertTrue(any("共 5 条" in c.value for c in at.caption))
        self.assertEqual(metrics["已终止 + 已撤回"], "2")

        at.text_input(key="qa_input").set_value("已获批的 siRNA 药物有哪些？")
        submit = [b for b in at.button if b.label == "提问"][0]
        submit.click()
        at.run()
        self.assertEqual(list(at.exception), [])
        markdown_text = "\n".join(m.value for m in at.markdown)
        self.assertIn("Patisiran", markdown_text)
        self.assertIn("Inclisiran", markdown_text)
        # 路线标签现由彩色徽章（st.html）渲染，不再是 caption
        self.assertTrue(any("结构化查询（SQL）" in h.value for h in at.html))

        feedback_buttons = [b for b in at.button if b.label == "有用"]
        self.assertEqual(len(feedback_buttons), 1)
        feedback_buttons[0].click()
        at.run()
        self.assertEqual(list(at.exception), [])
        self.assertTrue(any("已反馈：有用" in c.value for c in at.caption))
        feedback_rows = self.query("SELECT rating FROM feedback")
        self.assertEqual(feedback_rows, [("up",)])
        chat_rows = self.query("SELECT route, user_query FROM chat_logs ORDER BY id")
        self.assertEqual(chat_rows, [("sql", "已获批的 siRNA 药物有哪些？")])

    def test_newest_answer_first_and_history_collapsed(self):
        at = self._run_app({"SIRNA_DB_PATH": self.db_path, "APP_PASSWORD": "", "DEEPSEEK_API_KEY": "", "DASHSCOPE_API_KEY": ""})
        for question in ("已获批的 siRNA 药物有哪些？", "NCT00000001 是什么试验？"):
            at.text_input(key="qa_input").set_value(question)
            [b for b in at.button if b.label == "提问"][0].click()
            at.run()
            self.assertEqual(list(at.exception), [])
        # 最新一问的 markdown 出现在最前面，旧问题排在其后（位于折叠的历史面板内）
        markdowns = [m.value for m in at.markdown]
        self.assertTrue(markdowns[0].startswith("**问：** NCT00000001 是什么试验？"))
        old_index = next(i for i, text in enumerate(markdowns) if "已获批的 siRNA 药物有哪些？" in text)
        self.assertGreater(old_index, 0)
        # 历史记录放在默认折叠的 expander 中
        history_expanders = [e for e in at.expander if "历史问答" in (e.label or "")]
        self.assertEqual(len(history_expanders), 1)
        self.assertIn("历史问答（1 条", history_expanders[0].label)

    def test_denies_missing_or_example_password_and_shared_admin(self):
        for password, admin in [("", ""), ("change-me", ""), ("same", "same")]:
            at = self._run_app({"APP_PASSWORD": password, "ADMIN_PASSWORD": admin, "ALLOW_LOCAL_DEMO": "0"})
            self.assertFalse(at.exception)
            self.assertTrue(at.error)
            self.assertFalse(at.tabs)

    def test_admin_can_log_out_and_return_as_user(self):
        at = self._run_app({"APP_PASSWORD": "访问密码", "ADMIN_PASSWORD": "管理员密码"})
        for password, is_admin in [("管理员密码", True), ("访问密码", False)]:
            at.text_input(key="login_password").set_value(password)
            next(b for b in at.button if b.label == "进入系统").click().run()
            self.assertFalse(at.exception)
            self.assertEqual("系统日志" in [t.label for t in at.tabs], is_admin)
            self.assertEqual(any(m.label == "问答日志" for m in at.metric), is_admin)
            at.button(key="logout").click().run()
            self.assertFalse(at.exception)
            self.assertFalse(at.tabs)
            self.assertNotIn("qa_messages", at.session_state)

    def test_followup_and_new_session(self):
        at = self._run_app({"DEEPSEEK_API_KEY": "", "DASHSCOPE_API_KEY": ""})
        first_session = at.session_state["qa_session_id"]
        for query in ("已完成的临床试验有哪些？", "其中三期的有多少项？"):
            at.text_input(key="qa_input").set_value(query)
            next(b for b in at.button if b.label == "提问").click().run()
            self.assertFalse(at.exception)
        self.assertTrue(any("结合上文" in c.value and "已完成" in c.value for c in at.caption))
        self.assertEqual(at.session_state["qa_messages"][-1]["result"]["rows"], [{"试验数量": 1}])
        at.button(key="new_chat").click().run()
        self.assertFalse(at.exception)
        self.assertNotEqual(first_session, at.session_state["qa_session_id"])
        self.assertEqual(at.session_state["qa_messages"], [])
        self.assertEqual(self.query("SELECT COUNT(*) FROM chat_logs"), [(2,)])

    def test_password_gate(self):
        at = self._run_app({"SIRNA_DB_PATH": self.db_path, "APP_PASSWORD": "secret-123"})
        self.assertEqual(list(at.exception), [])
        self.assertEqual(len(at.tabs), 0)
        self.assertTrue(any("访问验证" in s.value for s in at.subheader))

        at.text_input(key="login_password").set_value("wrong")
        login_button = [b for b in at.button if b.label == "进入系统"][0]
        login_button.click()
        at.run()
        self.assertTrue(any("密码不正确" in e.value for e in at.error))
        self.assertEqual(len(at.tabs), 0)

        at.text_input(key="login_password").set_value("secret-123")
        login_button = [b for b in at.button if b.label == "进入系统"][0]
        login_button.click()
        at.run()
        self.assertEqual(list(at.exception), [])
        self.assertEqual([t.label for t in at.tabs], ["智能问答", "管线速查", "试验复盘"])


if __name__ == "__main__":
    unittest.main()
