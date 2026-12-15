#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""database.py、init_db.py 与 scripts/load_data.py 的单元测试（标准库 unittest）。

运行方式（在仓库根目录）：
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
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

import database  # noqa: E402  （需先把仓库根加入 sys.path）


def _load_scripts_module(name: str, rel_path: str):
    """按文件路径加载 scripts/ 下的脚本模块（scripts 不是包，不依赖 __init__.py）。"""
    path = ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - 路径错误时尽早暴露
        raise ImportError(f"无法加载模块：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


load_data = _load_scripts_module("load_data", "scripts/load_data.py")

EXPECTED_TABLES = {
    "trials",
    "pipeline",
    "documents",
    "chunks_fts",
    "chat_logs",
    "tool_logs",
    "feedback",
    "ingest_log",
}

EXPECTED_COLUMNS = {
    "trials": [
        "nct_id", "title", "status", "why_stopped", "phase", "conditions",
        "interventions", "sponsor", "enrollment", "start_date", "completion_date",
        "url", "summary",
    ],
    "pipeline": [
        "drug_name", "target_gene", "indications", "delivery_system", "company",
        "highest_phase", "status", "approved_year", "nct_ids", "source_url",
    ],
    "documents": [
        "doc_id", "title", "source_type", "year", "pmid", "doi", "url", "license",
        "content_hash", "ingested_at",
    ],
    "chunks_fts": ["doc_id", "chunk_id", "text"],
    "chat_logs": [
        "id", "ts", "session_id", "user_query", "route", "retrieved_context",
        "sources", "bot_response", "latency_ms",
    ],
    "tool_logs": [
        "id", "log_id", "nl_query", "sql_text", "sql_ok", "row_count", "error", "ts",
    ],
    "feedback": ["id", "log_id", "rating", "comment", "ts"],
    "ingest_log": ["id", "batch_id", "doc_id", "content_hash", "action", "chunks", "ts"],
}


class DatabaseTestCase(unittest.TestCase):
    """公共夹具：每个用例一个含中文目录名的临时目录，库文件放在其中。"""

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="sirna_test_")
        self.addCleanup(self._tmp_dir.cleanup)
        self.tmp_root = Path(self._tmp_dir.name)
        # 目录名故意含中文，用于验证只读 URI 的百分号编码与中文路径读写
        self.db_dir = self.tmp_root / "云端RAG测试库"
        self.db_path = self.db_dir / "system_logs.db"

    def init_db_quiet(self, path=None):
        """静默调用 init_database，返回 (返回值, 标准输出文本)。"""
        target = self.db_path if path is None else path
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ret = database.init_database(target)
        return ret, out.getvalue()

    def query_readonly(self, sql, params=(), db_path=None):
        """用只读连接执行查询并返回全部行。"""
        conn = database.connect(self.db_path if db_path is None else db_path, readonly=True)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


class InitDatabaseTests(DatabaseTestCase):
    def test_init_database_creates_eight_tables(self):
        ret, output = self.init_db_quiet()
        self.assertIsNone(ret)
        self.assertIn("初始化成功", output)
        self.assertIn(str(self.db_path.resolve()), output)
        self.assertTrue(self.db_path.exists())

        tables = database.list_tables(self.db_path)
        self.assertEqual(len(tables), 8)
        self.assertEqual(set(tables), EXPECTED_TABLES)
        self.assertEqual(tables, sorted(tables))
        self.assertIn("chunks_fts", tables)

        # 重复初始化幂等：表清单不变
        self.init_db_quiet()
        self.assertEqual(database.list_tables(self.db_path), tables)

    def test_schema_columns_and_indexes_match_spec(self):
        self.init_db_quiet()
        conn = database.connect(self.db_path, readonly=True)
        try:
            for table, expected in EXPECTED_COLUMNS.items():
                columns = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]
                self.assertEqual(columns, expected, msg=f"{table} 表字段与要求不一致")

            # 主键与 NOT NULL 约束
            trials_info = {row["name"]: row for row in conn.execute("PRAGMA table_info(trials)")}
            self.assertEqual(trials_info["nct_id"]["pk"], 1)
            self.assertEqual(trials_info["title"]["notnull"], 1)
            chat_info = {row["name"]: row for row in conn.execute("PRAGMA table_info(chat_logs)")}
            self.assertEqual(chat_info["id"]["pk"], 1)
            self.assertIn("datetime('now')", chat_info["ts"]["dflt_value"])

            indexes = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_%'"
                )
            }
            self.assertEqual(
                indexes,
                {
                    "idx_trials_status",
                    "idx_trials_phase",
                    "idx_pipeline_target",
                    "idx_chat_logs_ts",
                },
            )
        finally:
            conn.close()

    def test_chunks_fts_accepts_rows_and_matches(self):
        self.init_db_quiet()
        conn = database.connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO chunks_fts(doc_id, chunk_id, text) VALUES (?, ?, ?)",
                ("PMID:1", "PMID:1:00", "GalNAc siRNA conjugates achieve durable knockdown"),
            )
            conn.commit()
            rows = conn.execute(
                "SELECT doc_id, chunk_id FROM chunks_fts WHERE chunks_fts MATCH ?", ("GalNAc",)
            ).fetchall()
            self.assertEqual([(row["doc_id"], row["chunk_id"]) for row in rows], [("PMID:1", "PMID:1:00")])
        finally:
            conn.close()

    def test_connection_pragmas_and_row_factory(self):
        conn = database.connect(self.db_path)
        try:
            self.assertIs(conn.row_factory, sqlite3.Row)
            journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(str(journal_mode).lower(), "wal")
            self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        finally:
            conn.close()

    def test_readonly_connection_blocks_writes_and_allows_selects(self):
        self.init_db_quiet()
        conn = database.connect(self.db_path, readonly=True)
        try:
            self.assertIs(conn.row_factory, sqlite3.Row)
            row = conn.execute("SELECT COUNT(*) AS n FROM trials").fetchone()
            self.assertIsInstance(row, sqlite3.Row)
            self.assertEqual(row["n"], 0)

            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("INSERT INTO trials(nct_id, title) VALUES ('NCT00000001', 'x')")
            # 写入被拒后，只读查询仍可正常执行
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM trials").fetchone()[0], 0)
        finally:
            conn.close()

    def test_readonly_connection_does_not_create_missing_file(self):
        missing = self.db_dir / "不存在的数据库.db"
        with self.assertRaises(sqlite3.OperationalError):
            database.connect(missing, readonly=True)
        self.assertFalse(missing.exists())
        self.assertFalse(self.db_dir.exists())

    def test_default_path_env_and_repo_root(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SIRNA_DB_PATH", None)
            self.assertEqual(Path(database.default_db_path()), database.REPO_ROOT / "system_logs.db")
            self.assertEqual(database.resolve_db_path(), str(database.REPO_ROOT / "system_logs.db"))

            os.environ["SIRNA_DB_PATH"] = str(self.db_path)
            self.assertEqual(Path(database.default_db_path()), self.db_path)
            self.assertEqual(database.resolve_db_path(), str(self.db_path.resolve()))
            self.assertEqual(database.resolve_db_path(""), str(self.db_path.resolve()))


class LogHelperTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.init_db_quiet()

    def test_save_log_positional_compat_and_read_back(self):
        # 兼容实验指导手册的 save_log(user_query, retrieved_context, bot_response)
        log_id = database.save_log(
            "siRNA 的 RNAi 机制是什么？",
            "[S1] Argonaute 2 与 siRNA 反义链结合",
            "通过 RISC 切割靶 mRNA。",
            path=self.db_path,
        )
        self.assertIsInstance(log_id, int)
        self.assertGreater(log_id, 0)

        rows = self.query_readonly("SELECT * FROM chat_logs WHERE id = ?", (log_id,))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["user_query"], "siRNA 的 RNAi 机制是什么？")
        self.assertEqual(row["retrieved_context"], "[S1] Argonaute 2 与 siRNA 反义链结合")
        self.assertEqual(row["bot_response"], "通过 RISC 切割靶 mRNA。")
        self.assertTrue(row["ts"])  # 表默认值 datetime('now')
        self.assertEqual(row["session_id"], "")
        self.assertEqual(row["route"], "")
        self.assertEqual(row["sources"], "")
        self.assertIsNone(row["latency_ms"])

    def test_save_log_all_fields_and_increasing_ids(self):
        first = database.save_log("q1", path=self.db_path)
        second = database.save_log(
            "哪些管线靶向 GLP1R？",
            retrieved_context="[S1] pipeline 片段",
            bot_response="共 2 条。",
            session_id="sess-001",
            route="sql",
            sources="pipeline",
            latency_ms=321,
            path=self.db_path,
        )
        self.assertGreater(second, first)
        row = self.query_readonly("SELECT * FROM chat_logs WHERE id = ?", (second,))[0]
        self.assertEqual(row["session_id"], "sess-001")
        self.assertEqual(row["user_query"], "哪些管线靶向 GLP1R？")
        self.assertEqual(row["route"], "sql")
        self.assertEqual(row["retrieved_context"], "[S1] pipeline 片段")
        self.assertEqual(row["sources"], "pipeline")
        self.assertEqual(row["bot_response"], "共 2 条。")
        self.assertEqual(row["latency_ms"], 321)

    def test_save_tool_log(self):
        log_id = database.save_log("哪些试验终止了？", path=self.db_path)
        sql_text = "SELECT nct_id FROM trials WHERE status = 'Terminated'"
        tool_id = database.save_tool_log(log_id, "哪些试验终止了？", sql_text, True, 3, path=self.db_path)
        self.assertIsInstance(tool_id, int)
        row = self.query_readonly("SELECT * FROM tool_logs WHERE id = ?", (tool_id,))[0]
        self.assertEqual(row["log_id"], log_id)
        self.assertEqual(row["nl_query"], "哪些试验终止了？")
        self.assertEqual(row["sql_text"], sql_text)
        self.assertEqual(row["sql_ok"], 1)
        self.assertEqual(row["row_count"], 3)
        self.assertEqual(row["error"], "")
        self.assertTrue(row["ts"])

        failed_id = database.save_tool_log(
            log_id, "q", "SELECT bad_col FROM trials", False, 0, error="no such column: bad_col", path=self.db_path
        )
        failed = self.query_readonly("SELECT * FROM tool_logs WHERE id = ?", (failed_id,))[0]
        self.assertEqual(failed["sql_ok"], 0)
        self.assertEqual(failed["row_count"], 0)
        self.assertEqual(failed["error"], "no such column: bad_col")

    def test_save_feedback(self):
        log_id = database.save_log("q", path=self.db_path)
        fb_id = database.save_feedback(log_id, "down", comment="引用的文献不对", path=self.db_path)
        self.assertIsInstance(fb_id, int)
        row = self.query_readonly("SELECT * FROM feedback WHERE id = ?", (fb_id,))[0]
        self.assertEqual(row["log_id"], log_id)
        self.assertEqual(row["rating"], "down")
        self.assertEqual(row["comment"], "引用的文献不对")
        self.assertTrue(row["ts"])

        fb_id2 = database.save_feedback(log_id, "up", path=self.db_path)
        row2 = self.query_readonly("SELECT * FROM feedback WHERE id = ?", (fb_id2,))[0]
        self.assertEqual(row2["rating"], "up")
        self.assertEqual(row2["comment"], "")
        self.assertGreater(fb_id2, fb_id)

    def test_record_ingest(self):
        content_hash = "a" * 64
        ingest_id = database.record_ingest(
            "batch-20261215-001", "PMID:35000001", content_hash, "insert", 12, path=self.db_path
        )
        self.assertIsInstance(ingest_id, int)
        row = self.query_readonly("SELECT * FROM ingest_log WHERE id = ?", (ingest_id,))[0]
        self.assertEqual(row["batch_id"], "batch-20261215-001")
        self.assertEqual(row["doc_id"], "PMID:35000001")
        self.assertEqual(row["content_hash"], content_hash)
        self.assertEqual(row["action"], "insert")
        self.assertEqual(row["chunks"], 12)
        self.assertTrue(row["ts"])

    def test_log_helpers_propagate_errors(self):
        # 未建表的空库：四个写入辅助函数应把 sqlite3.OperationalError 向上抛
        empty_db = self.tmp_root / "空库.db"
        database.connect(empty_db).close()
        with self.assertRaises(sqlite3.OperationalError):
            database.save_log("q", path=empty_db)
        with self.assertRaises(sqlite3.OperationalError):
            database.save_tool_log(1, "q", "SELECT 1", True, 0, path=empty_db)
        with self.assertRaises(sqlite3.OperationalError):
            database.save_feedback(1, "up", path=empty_db)
        with self.assertRaises(sqlite3.OperationalError):
            database.record_ingest("b", "d", "h", "insert", 1, path=empty_db)


class LoadDataTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.db_path = self.db_dir / "load_test.db"
        self.data_dir = self.tmp_root / "数据"
        self.lit_dir = self.data_dir / "literature"
        self.reg_dir = self.data_dir / "regulatory"
        self.lit_dir.mkdir(parents=True)
        self.reg_dir.mkdir(parents=True)

        self.trials = [
            {
                "nct_id": "NCT01234567",
                "title": "A Study of GalNAc-siRNA in Healthy Volunteers",
                "official_title": "An Official Long Title That Is Not Stored",
                "status": "Completed",
                "why_stopped": "",
                "phase": "Phase 1",
                "conditions": ["Healthy", "Hypercholesterolemia"],
                "interventions": [
                    {"name": "Drug A", "type": "Drug", "description": "desc A"},
                    {"name": "Placebo", "type": "Other", "description": "desc B"},
                ],
                "sponsor": "Example Pharma",
                "enrollment": 48,
                "start_date": "2022-01-10",
                "completion_date": "2023-03-01",
                "primary_completion_date": "2023-01-15",
                "study_type": "Interventional",
                "url": "https://clinicaltrials.gov/study/NCT01234567",
                "query_sources": ["q1", "q2"],
            }
        ]
        (self.data_dir / "trials.json").write_text(
            json.dumps(self.trials, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        self.lit_body = "GalNAc-siRNA 偶联物通过去唾液酸糖蛋白受体进入肝细胞。\n\n第二段：knockdown 可持续数月。"
        self.lit_md = self.lit_dir / "35000001.md"
        self.lit_md.write_text(
            "---\n"
            'doc_id: "PMID:35000001"\n'
            "title: GalNAc-siRNA conjugates for hepatic delivery\n"
            "source_type: literature\n"
            "year: 2022\n"
            "pmid: '35000001'\n"
            "doi: 10.1000/example.2022.001\n"
            "url: https://europepmc.org/article/MED/35000001\n"
            "license: CC BY 4.0\n"
            "---\n"
            "\n"
            f"{self.lit_body}\n",
            encoding="utf-8",
        )

        self.reg_body = "WARNINGS: monitor hepatic function.\n\nDOSAGE: see prescribing information."
        self.reg_md = self.reg_dir / "label_galnac.md"
        self.reg_md.write_text(
            "---\n"
            "doc_id: FDA-LABEL-0001\n"
            "title: Example siRNA Injection Prescribing Information\n"
            "source_type: regulatory\n"
            "year: 2023\n"
            "pmid: ''\n"
            "doi: ''\n"
            "url: https://www.accessdata.fda.gov/example\n"
            "license: Public Domain\n"
            "---\n"
            "\n"
            f"{self.reg_body}\n",
            encoding="utf-8",
        )

        self.pipeline_csv = self.data_dir / "pipeline.csv"
        self.pipeline_csv.write_text(
            "drug_name,target_gene,indications,delivery_system,company,highest_phase,status,approved_year,nct_ids,source_url\n"
            "Patisiran,TTR,hATTR amyloidosis with polyneuropathy,Lipid nanoparticle (LNP),"
            "Alnylam Pharmaceuticals,Approved,Approved,2018,"
            "NCT01960348 | NCT03997383,https://example.org/label/patisiran\n"
            '"Zerlasiran (SLN360)",LPA,Elevated lipoprotein(a),GalNAc conjugate,'
            "Silence Therapeutics,Phase 2,Completed,,NCT05537571,"
            "https://clinicaltrials.gov/study/NCT05537571\n"
            ",,Missing drug name,,,,,,,\n",
            encoding="utf-8",
        )

    def _documents_by_id(self):
        rows = self.query_readonly("SELECT * FROM documents")
        return {row["doc_id"]: row for row in rows}

    def test_load_all_is_idempotent_and_maps_fields(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            summary = load_data.load_all(self.data_dir, self.db_path)
        self.assertIn("初始化成功", out.getvalue())
        self.assertTrue(self.db_path.exists())

        self.assertEqual(summary["db_path"], str(self.db_path.resolve()))
        self.assertEqual(summary["trials_loaded"], 1)
        self.assertEqual(summary["trials_skipped"], 0)
        self.assertEqual(summary["trials_total"], 1)
        self.assertEqual(summary["literature_loaded"], 1)
        self.assertEqual(summary["regulatory_loaded"], 1)
        self.assertEqual(summary["documents_total"], 2)
        self.assertEqual(summary["documents_skipped"], 0)
        # regulatory 文档的 pmid/doi 是空串 → 各计一次兜底；其他键齐全
        self.assertEqual(summary["missing_fields"], {"pmid": 1, "doi": 1})

        # --- trials 字段映射 ---
        trial = self.query_readonly("SELECT * FROM trials WHERE nct_id = ?", ("NCT01234567",))[0]
        self.assertEqual(trial["title"], "A Study of GalNAc-siRNA in Healthy Volunteers")
        self.assertEqual(trial["status"], "Completed")
        self.assertEqual(trial["why_stopped"], "")
        self.assertEqual(trial["phase"], "Phase 1")
        self.assertEqual(trial["conditions"], "Healthy | Hypercholesterolemia")
        self.assertEqual(trial["interventions"], "Drug: Drug A | Other: Placebo")
        self.assertEqual(trial["sponsor"], "Example Pharma")
        self.assertEqual(trial["enrollment"], 48)
        self.assertEqual(trial["start_date"], "2022-01-10")
        self.assertEqual(trial["completion_date"], "2023-03-01")
        self.assertEqual(trial["url"], "https://clinicaltrials.gov/study/NCT01234567")
        self.assertEqual(trial["summary"], "")

        # --- documents 字段与 content_hash ---
        expected_lit_hash = hashlib.sha256(self.lit_body.strip().encode("utf-8")).hexdigest()
        expected_reg_hash = hashlib.sha256(self.reg_body.strip().encode("utf-8")).hexdigest()
        docs = self._documents_by_id()
        self.assertEqual(set(docs), {"PMID:35000001", "FDA-LABEL-0001"})

        lit = docs["PMID:35000001"]
        self.assertEqual(lit["title"], "GalNAc-siRNA conjugates for hepatic delivery")
        self.assertEqual(lit["source_type"], "literature")
        self.assertEqual(lit["year"], 2022)
        self.assertEqual(lit["pmid"], "35000001")
        self.assertEqual(lit["doi"], "10.1000/example.2022.001")
        self.assertEqual(lit["url"], "https://europepmc.org/article/MED/35000001")
        self.assertEqual(lit["license"], "CC BY 4.0")
        self.assertRegex(lit["content_hash"], r"^[0-9a-f]{64}$")
        self.assertEqual(lit["content_hash"], expected_lit_hash)
        self.assertTrue(lit["ingested_at"])
        self.assertEqual(len(lit["ingested_at"]), 25)  # 形如 2026-12-15T13:45:00+00:00

        reg = docs["FDA-LABEL-0001"]
        self.assertEqual(reg["title"], "Example siRNA Injection Prescribing Information")
        self.assertEqual(reg["source_type"], "regulatory")
        self.assertEqual(reg["year"], 2023)
        self.assertEqual(reg["pmid"], "")
        self.assertEqual(reg["doi"], "")
        self.assertEqual(reg["url"], "https://www.accessdata.fda.gov/example")
        self.assertEqual(reg["license"], "Public Domain")
        self.assertRegex(reg["content_hash"], r"^[0-9a-f]{64}$")
        self.assertEqual(reg["content_hash"], expected_reg_hash)

        # --- 重复装载：幂等，行数与哈希不变 ---
        with contextlib.redirect_stdout(io.StringIO()):
            summary2 = load_data.load_all(self.data_dir, self.db_path)
        self.assertEqual(summary2["trials_loaded"], 1)
        self.assertEqual(summary2["literature_loaded"], 1)
        self.assertEqual(summary2["regulatory_loaded"], 1)
        self.assertEqual(summary2["trials_total"], 1)
        self.assertEqual(summary2["documents_total"], 2)
        self.assertEqual(summary2["missing_fields"], summary["missing_fields"])

        trial_count = self.query_readonly("SELECT COUNT(*) FROM trials")[0][0]
        doc_count = self.query_readonly("SELECT COUNT(*) FROM documents")[0][0]
        self.assertEqual((trial_count, doc_count), (1, 2))
        docs2 = self._documents_by_id()
        self.assertEqual(set(docs2), set(docs))
        self.assertEqual(docs2["PMID:35000001"]["content_hash"], expected_lit_hash)
        self.assertEqual(docs2["FDA-LABEL-0001"]["content_hash"], expected_reg_hash)

    def test_load_documents_missing_fields_fallback(self):
        self.init_db_quiet()
        doc1 = self.lit_dir / "missing_fields.md"
        doc1.write_text(
            "---\ntitle: A Document Without Most Keys\n---\n\nBody text only.\n",
            encoding="utf-8",
        )
        doc2 = self.lit_dir / "fallback_doc_id.md"
        doc2.write_text(
            "---\n"
            "title: No doc id\n"
            "source_type: ''\n"
            "year: ''\n"
            "pmid: ''\n"
            "doi: ''\n"
            "url: ''\n"
            "license: ''\n"
            "---\n"
            "\n"
            "  body with spaces  \n",
            encoding="utf-8",
        )
        conn = database.connect(self.db_path)
        try:
            result = load_data.load_documents(conn, [doc1, doc2])
        finally:
            conn.close()

        self.assertEqual(result.loaded, 2)
        self.assertEqual(result.skipped, 0)
        # 两篇都缺 doc_id（用文件名主干兜底）、source_type、year、pmid、doi、url、license
        self.assertEqual(
            dict(result.missing_fields),
            {
                "doc_id": 2,
                "source_type": 2,
                "year": 2,
                "pmid": 2,
                "doi": 2,
                "url": 2,
                "license": 2,
            },
        )
        rows = self._documents_by_id()
        self.assertEqual(set(rows), {"missing_fields", "fallback_doc_id"})

        row1 = rows["missing_fields"]
        self.assertEqual(row1["title"], "A Document Without Most Keys")
        self.assertEqual(row1["source_type"], "")
        self.assertIsNone(row1["year"])
        self.assertEqual(row1["pmid"], "")
        self.assertEqual(row1["doi"], "")
        self.assertEqual(row1["url"], "")
        self.assertEqual(row1["license"], "")
        self.assertEqual(row1["content_hash"], hashlib.sha256(b"Body text only.").hexdigest())

        row2 = rows["fallback_doc_id"]
        self.assertEqual(row2["title"], "No doc id")
        self.assertIsNone(row2["year"])
        self.assertEqual(row2["content_hash"], hashlib.sha256(b"body with spaces").hexdigest())
        self.assertRegex(row2["content_hash"], r"^[0-9a-f]{64}$")

    def test_load_documents_skips_invalid_yaml(self):
        self.init_db_quiet()
        bad = self.lit_dir / "broken_yaml.md"
        bad.write_text("---\ntitle: [unclosed\n---\n\nBody text.\n", encoding="utf-8")
        conn = database.connect(self.db_path)
        try:
            with contextlib.redirect_stderr(io.StringIO()) as err:
                result = load_data.load_documents(conn, [bad])
        finally:
            conn.close()
        self.assertEqual(result.loaded, 0)
        self.assertEqual(result.skipped, 1)
        self.assertIn("broken_yaml.md", err.getvalue())
        self.assertEqual(self._documents_by_id(), {})

    def test_missing_data_dir_reports_zero(self):
        missing_data = self.tmp_root / "还没有数据"
        missing_db = self.tmp_root / "空装载.db"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            summary = load_data.load_all(missing_data, missing_db)
        self.assertEqual(summary["trials_loaded"], 0)
        self.assertEqual(summary["literature_loaded"], 0)
        self.assertEqual(summary["regulatory_loaded"], 0)
        self.assertEqual(summary["trials_total"], 0)
        self.assertEqual(summary["documents_total"], 0)
        self.assertEqual(summary["pipeline_loaded"], 0)
        self.assertEqual(summary["pipeline_total"], 0)
        self.assertEqual(summary["missing_fields"], {})
        self.assertTrue(missing_db.exists())
        self.assertEqual(set(database.list_tables(missing_db)), EXPECTED_TABLES)
        text = out.getvalue()
        self.assertIn("未找到", text)
        self.assertIn("trials 按 0 条处理", text)
        self.assertIn("pipeline 按 0 条处理", text)

    def test_load_pipeline_csv_idempotent_and_types(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            summary = load_data.load_all(self.data_dir, self.db_path)
        self.assertEqual(summary["pipeline_loaded"], 2)
        self.assertEqual(summary["pipeline_skipped"], 1)
        self.assertEqual(summary["pipeline_total"], 2)

        rows = {row["drug_name"]: row for row in self.query_readonly("SELECT * FROM pipeline")}
        self.assertEqual(set(rows), {"Patisiran", "Zerlasiran (SLN360)"})
        pat = rows["Patisiran"]
        self.assertEqual(pat["target_gene"], "TTR")
        self.assertEqual(pat["delivery_system"], "Lipid nanoparticle (LNP)")
        self.assertEqual(pat["highest_phase"], "Approved")
        self.assertEqual(pat["status"], "Approved")
        self.assertEqual(pat["approved_year"], 2018)
        self.assertEqual(pat["nct_ids"], "NCT01960348 | NCT03997383")
        self.assertEqual(pat["source_url"], "https://example.org/label/patisiran")

        zer = rows["Zerlasiran (SLN360)"]
        self.assertEqual(zer["target_gene"], "LPA")
        self.assertIsNone(zer["approved_year"])
        self.assertEqual(zer["highest_phase"], "Phase 2")
        self.assertEqual(zer["status"], "Completed")

        # 重复装载幂等，行数不变
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            summary2 = load_data.load_all(self.data_dir, self.db_path)
        self.assertEqual(summary2["pipeline_loaded"], 2)
        self.assertEqual(summary2["pipeline_total"], 2)
        self.assertEqual(self.query_readonly("SELECT COUNT(*) FROM pipeline")[0][0], 2)

    def test_main_cli_prints_counts(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = load_data.main(["--db", str(self.db_path), "--data-dir", str(self.data_dir)])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("trials 装载条数：1", text)
        self.assertIn("文献 documents 条数：1", text)
        self.assertIn("监管 documents 条数：1", text)
        self.assertIn("documents 总行数：2", text)
        self.assertIn("trials 总行数：1", text)
        self.assertIn("pipeline 装载条数：2（跳过 1 条）", text)
        self.assertIn("pipeline 总行数：2", text)


if __name__ == "__main__":
    unittest.main()
