#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""向量化、Chroma 向量库、向量同步、DeepSeek 客户端与带引用问答的单元测试。

不联网：向量化用 HashingEmbedder（离线哈希向量）或注入的假 transport；
大模型用假客户端对象；Chroma 写入临时目录（系统临时目录下的随机文件夹）。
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
from types import SimpleNamespace
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 测试隔离：即使本机 .env 里配置了真实密钥，单元测试也不得调用外部接口或写入真实向量库
os.environ["DASHSCOPE_API_KEY"] = ""
os.environ["DEEPSEEK_API_KEY"] = ""

import database  # noqa: E402
import ingest  # noqa: E402
from rag import env as env_module  # noqa: E402
from rag import qa  # noqa: E402
from rag.embed import DashScopeEmbedder, EmbeddingError, HashingEmbedder  # noqa: E402
from rag.llm import DeepSeekClient, LLMError  # noqa: E402
from rag.prompts import NO_ANSWER_TEXT, build_qa_messages  # noqa: E402
from rag.vector_store import (  # noqa: E402
    VectorStoreError,
    collection_doc_hashes,
    delete_document,
    open_collection,
    query_similar,
    upsert_chunks,
    vector_search,
)
from rag.vector_sync import sync_vector_index  # noqa: E402
from scripts.load_data import load_all  # noqa: E402

try:
    import chromadb  # noqa: F401

    HAS_CHROMA = True
except Exception:  # pragma: no cover - 依赖未装时跳过向量库相关测试
    HAS_CHROMA = False


def _write_md(path: Path, meta: dict, body: str) -> None:
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, default_flow_style=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{front}---\n\n{body.strip()}\n", encoding="utf-8")


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class EnvTests(unittest.TestCase):
    def test_parse_env_file_ignores_comments_and_strips_quotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "# 注释\nDEEPSEEK_API_KEY=sk-abc\nDASHSCOPE_API_KEY = \"sk-def\"\nEMPTY=\nNOT_A_PAIR\n",
                encoding="utf-8",
            )
            values = env_module._parse_env_file(path)
        self.assertEqual(values["DEEPSEEK_API_KEY"], "sk-abc")
        self.assertEqual(values["DASHSCOPE_API_KEY"], "sk-def")
        self.assertEqual(values["EMPTY"], "")
        self.assertNotIn("NOT_A_PAIR", values)

    def test_load_env_does_not_override_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("SIRNA_TEST_FLAG=from-file\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"SIRNA_TEST_FLAG": "from-env"}, clear=False):
                env_module.load_env(path, override=False)
                self.assertEqual(os.environ["SIRNA_TEST_FLAG"], "from-env")
                env_module.load_env(path, override=True)
                self.assertEqual(os.environ["SIRNA_TEST_FLAG"], "from-file")
        os.environ.pop("SIRNA_TEST_FLAG", None)

    def test_missing_env_file_is_harmless(self):
        values = env_module._parse_env_file(Path(tempfile.gettempdir()) / "不存在的目录" / ".env")
        self.assertEqual(values, {})


class HashingEmbedderTests(unittest.TestCase):
    def test_deterministic_and_normalized(self):
        embedder = HashingEmbedder(dimension=64)
        first = embedder.embed_texts(["GalNAc siRNA delivery", "GalNAc siRNA delivery"])
        self.assertEqual(len(first), 2)
        self.assertEqual(first[0], first[1])
        self.assertEqual(len(first[0]), 64)
        norm = sum(v * v for v in first[0]) ** 0.5
        self.assertAlmostEqual(norm, 1.0, places=6)
        self.assertEqual(embedder.embed_query("GalNAc siRNA delivery"), first[0])

    def test_similar_texts_closer_than_unrelated(self):
        embedder = HashingEmbedder(dimension=256)
        query = embedder.embed_query("GalNAc siRNA delivery to hepatocytes")
        similar = embedder.embed_query("hepatocyte delivery of GalNAc siRNA conjugate")
        unrelated = embedder.embed_query("quantum computing superconducting qubit")
        self.assertGreater(_cosine(query, similar), _cosine(query, unrelated))

    def test_empty_text_gives_zero_vector(self):
        embedder = HashingEmbedder(dimension=16)
        self.assertEqual(embedder.embed_texts([]), [])
        self.assertEqual(embedder.embed_texts([""])[0], [0.0] * 16)

    def test_invalid_dimension(self):
        with self.assertRaises(ValueError):
            HashingEmbedder(dimension=0)


class DashScopeEmbedderTests(unittest.TestCase):
    def test_missing_key_raises_readable_error(self):
        with mock.patch("rag.embed.get_env", side_effect=lambda name, default="": default):
            with self.assertRaises(EmbeddingError) as ctx:
                DashScopeEmbedder()
        self.assertIn("DASHSCOPE_API_KEY", str(ctx.exception))

    def test_batches_requests_and_reorders_by_text_index(self):
        calls: list[dict] = []

        def fake_transport(url, headers, payload, timeout):
            calls.append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
            texts = payload["input"]["texts"]
            # 故意倒序返回，验证按 text_index 还原顺序
            embeddings = [
                {"text_index": i, "embedding": [float(i + 1), 0.5, 0.25]}
                for i in reversed(range(len(texts)))
            ]
            return 200, {"output": {"embeddings": embeddings}, "usage": {"total_tokens": 3}}

        embedder = DashScopeEmbedder(
            api_key="sk-test",
            dimension=3,
            batch_size=10,
            transport=fake_transport,
        )
        texts = [f"text-{i}" for i in range(12)]
        vectors = embedder.embed_texts(texts)
        self.assertEqual(len(vectors), 12)
        self.assertEqual([call["payload"]["input"]["texts"][0] for call in calls], ["text-0", "text-10"])
        self.assertEqual([len(call["payload"]["input"]["texts"]) for call in calls], [10, 2])
        self.assertEqual(calls[0]["payload"]["model"], "text-embedding-v3")
        self.assertEqual(calls[0]["payload"]["parameters"], {"dimension": 3})
        self.assertEqual(calls[0]["headers"]["Authorization"], "Bearer sk-test")
        self.assertIn("dashscope", calls[0]["url"])
        # 第一批按 text_index 排回：0..9 -> 向量第一个分量 1..10
        self.assertEqual(vectors[0][0], 1.0)
        self.assertEqual(vectors[9][0], 10.0)
        self.assertEqual(vectors[10][0], 1.0)
        self.assertEqual(embedder.embed_query("x"), [1.0, 0.5, 0.25])
        self.assertEqual(embedder.identity, "text-embedding-v3:3")

    def test_retries_on_server_error_then_succeeds(self):
        attempts = {"n": 0}

        def flaky_transport(url, headers, payload, timeout):
            attempts["n"] += 1
            if attempts["n"] == 1:
                return 503, {"message": "busy"}
            return 200, {"output": {"embeddings": [{"text_index": 0, "embedding": [0.1, 0.2]}]}}

        embedder = DashScopeEmbedder(api_key="sk-test", dimension=2, max_retries=2, transport=flaky_transport)
        with mock.patch("rag.embed.time.sleep") as sleeper:
            vectors = embedder.embed_texts(["a"])
        self.assertEqual(vectors, [[0.1, 0.2]])
        self.assertEqual(attempts["n"], 2)
        sleeper.assert_called_once_with(2)

    def test_client_error_is_not_retried(self):
        attempts = {"n": 0}

        def bad_transport(url, headers, payload, timeout):
            attempts["n"] += 1
            return 400, {"code": "InvalidParameter", "message": "bad dimension"}

        embedder = DashScopeEmbedder(api_key="sk-test", dimension=2, max_retries=2, transport=bad_transport)
        with self.assertRaises(EmbeddingError) as ctx:
            embedder.embed_texts(["a"])
        self.assertEqual(attempts["n"], 1)
        self.assertIn("HTTP 400", str(ctx.exception))

    def test_dimension_or_count_mismatch_raises(self):
        def wrong_dim(url, headers, payload, timeout):
            return 200, {"output": {"embeddings": [{"text_index": 0, "embedding": [0.1]}]}}

        embedder = DashScopeEmbedder(api_key="sk-test", dimension=4, transport=wrong_dim)
        with self.assertRaises(EmbeddingError):
            embedder.embed_texts(["a"])

        def wrong_count(url, headers, payload, timeout):
            return 200, {"output": {"embeddings": []}}

        embedder2 = DashScopeEmbedder(api_key="sk-test", dimension=4, transport=wrong_count)
        with self.assertRaises(EmbeddingError):
            embedder2.embed_texts(["a"])

    def test_empty_input_makes_no_request(self):
        def should_not_be_called(*args, **kwargs):
            raise AssertionError("空输入不应发请求")

        embedder = DashScopeEmbedder(api_key="sk-test", dimension=2, transport=should_not_be_called)
        self.assertEqual(embedder.embed_texts([]), [])


class RagFixture(unittest.TestCase):
    """构造临时数据目录 + SQLite + FTS5 + 向量索引的小型夹具。"""

    def setUp(self):
        # Windows 上 Chroma 的 sqlite 文件句柄在测试结束前可能未释放，忽略清理失败
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_root = Path(self._tmp.name) / "测试项目"
        self.data_dir = self.tmp_root / "data"
        self.lit_dir = self.data_dir / "literature"
        self.reg_dir = self.data_dir / "regulatory"
        self.db_path = self.tmp_root / "测试.db"
        self.chroma_dir = self.tmp_root / "chroma_test"
        self.embedder = HashingEmbedder(dimension=256)

        _write_md(
            self.lit_dir / "111.md",
            {
                "doc_id": "PMID:111",
                "pmid": "111",
                "doi": "10.1000/a",
                "title": "GalNAc siRNA delivery to hepatocytes",
                "journal": "Test Journal",
                "year": 2024,
                "authors": "A B",
                "source_type": "literature",
                "topic": "delivery",
                "url": "https://pubmed.ncbi.nlm.nih.gov/111/",
                "license": "PubMed abstract via NCBI E-utilities",
            },
            "# GalNAc siRNA delivery to hepatocytes\n\n## Abstract\n\n"
            "GalNAc-conjugated siRNA binds the asialoglycoprotein receptor and is taken up by hepatocytes. "
            "Delivery to the liver is efficient.",
        )
        _write_md(
            self.lit_dir / "222.md",
            {
                "doc_id": "PMID:222",
                "pmid": "222",
                "doi": "10.1000/b",
                "title": "Off-target effects and the siRNA seed region",
                "journal": "Test Journal",
                "year": 2023,
                "authors": "C D",
                "source_type": "literature",
                "topic": "offtarget_immuno",
                "url": "https://pubmed.ncbi.nlm.nih.gov/222/",
                "license": "PubMed abstract via NCBI E-utilities",
            },
            "# Off-target effects and the siRNA seed region\n\n## Abstract\n\n"
            "The seed region (nucleotides 2-8) drives microRNA-like off-target silencing. "
            "Chemical modifications can reduce seed-mediated off-target effects.",
        )
        _write_md(
            self.reg_dir / "drugx.md",
            {
                "doc_id": "label:drugx",
                "title": "DrugX (drugx): FDA label",
                "source_type": "label",
                "year": 2022,
                "generic_name": "drugx",
                "brand_name": "DrugX",
                "manufacturer": "Test Pharma",
                "pmid": "",
                "doi": "",
                "url": "https://example.test/label/drugx",
                "license": "openFDA drug label (public)",
                "effective_time": "20220101",
            },
            "# DrugX (drugx): FDA label\n\n## Indications and usage\n\n"
            "DrugX is indicated for the treatment of hereditary amyloidosis with polyneuropathy.\n\n"
            "## Warnings and cautions\n\nMonitor liver function tests during treatment.",
        )
        with contextlib.redirect_stdout(io.StringIO()):
            self.summary = load_all(self.data_dir, str(self.db_path))

    def tearDown(self):
        self._tmp.cleanup()

    def build_indexed_db(self) -> dict:
        with contextlib.redirect_stdout(io.StringIO()):
            return ingest.ingest_documents(db_path=str(self.db_path), data_dir=str(self.data_dir), batch_id="batch-test")

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


@unittest.skipUnless(HAS_CHROMA, "需要安装 chromadb")
class VectorStoreTests(RagFixture):
    def test_upsert_query_delete_and_hashes(self):
        collection = open_collection(path=str(self.chroma_dir))
        texts = ["GalNAc siRNA delivery to hepatocytes", "off-target seed region", "quantum computing qubit"]
        vectors = self.embedder.embed_texts(texts)
        records = [
            {
                "chunk_id": f"doc{i}:000",
                "doc_id": f"doc{i}",
                "text": text,
                "embedding": vector,
                "metadata": {"doc_id": f"doc{i}", "content_hash": "a" * 64, "embed_model": "hashing-test:256", "year": 2024},
            }
            for i, (text, vector) in enumerate(zip(texts, vectors))
        ]
        self.assertEqual(upsert_chunks(collection, records, batch_size=2), 3)
        self.assertEqual(collection.count(), 3)
        hashes = collection_doc_hashes(collection)
        self.assertEqual(set(hashes), {"doc0", "doc1", "doc2"})
        self.assertEqual(hashes["doc1"], "a" * 64)

        hits = query_similar(collection, self.embedder.embed_query("GalNAc delivery hepatocytes"), top_k=3)
        self.assertEqual(hits[0]["chunk_id"], "doc0:000")
        self.assertEqual(hits[0]["doc_id"], "doc0")
        self.assertEqual(hits[0]["retriever"], "vector")
        self.assertGreater(hits[0]["similarity"], hits[-1]["similarity"])
        self.assertEqual([hit["similarity"] for hit in hits], sorted((h["similarity"] for h in hits), reverse=True))

        self.assertEqual(delete_document(collection, "doc1"), 1)
        self.assertEqual(collection.count(), 2)
        self.assertNotIn("doc1", collection_doc_hashes(collection))
        self.assertEqual(delete_document(collection, "no-such-doc"), 0)

    def test_vector_search_on_missing_collection_raises(self):
        with self.assertRaises(VectorStoreError):
            vector_search("任何问题", top_k=3, embedder=self.embedder, chroma_dir=str(self.tmp_root / "不存在"))
        with self.assertRaises(VectorStoreError):
            open_collection(path=str(self.tmp_root / "不存在"), create=False)


@unittest.skipUnless(HAS_CHROMA, "需要安装 chromadb")
class VectorSyncTests(RagFixture):
    def test_incremental_sync_insert_unchanged_update_delete_rebuild(self):
        first = sync_vector_index(
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            chroma_dir=str(self.chroma_dir),
            embedder=self.embedder,
        )
        self.assertTrue(first["enabled"])
        self.assertEqual(first["embed_model"], "hashing-test:256")
        self.assertEqual(first["docs_found"], 3)
        self.assertEqual(first["docs_embedded"], 3)
        self.assertEqual(first["docs_unchanged"], 0)
        self.assertGreaterEqual(first["chunks_embedded"], 3)
        self.assertEqual(first["vectors_total"], first["chunks_embedded"])

        collection = open_collection(path=str(self.chroma_dir), create=False)
        sample = collection.get(ids=["PMID:111:000"], include=["metadatas", "documents"])
        meta = sample["metadatas"][0]
        self.assertEqual(meta["doc_id"], "PMID:111")
        self.assertEqual(meta["embed_model"], "hashing-test:256")
        self.assertEqual(meta["year"], 2024)
        self.assertEqual(len(meta["content_hash"]), 64)
        self.assertEqual(meta["source_type"], "literature")
        self.assertIn("GalNAc", sample["documents"][0])

        second = sync_vector_index(
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            chroma_dir=str(self.chroma_dir),
            embedder=self.embedder,
        )
        self.assertEqual(second["docs_embedded"], 0)
        self.assertEqual(second["docs_unchanged"], 3)
        self.assertEqual(second["chunks_embedded"], 0)
        self.assertEqual(second["vectors_total"], first["vectors_total"])

        # 修改一篇文档：只重算这一篇
        body = (self.lit_dir / "222.md").read_text(encoding="utf-8")
        (self.lit_dir / "222.md").write_text(body + "\n新增一句：seed pairing destabilization reduces hepatotoxicity.\n", encoding="utf-8")
        updated = sync_vector_index(
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            chroma_dir=str(self.chroma_dir),
            embedder=self.embedder,
        )
        self.assertEqual(updated["docs_embedded"], 1)
        self.assertEqual(updated["docs_unchanged"], 2)
        self.assertGreaterEqual(updated["chunks_removed"], 1)
        self.assertEqual(updated["vectors_total"], collection.count())

        # 删除一篇文档：向量同步删除其全部片段
        (self.reg_dir / "drugx.md").unlink()
        removed = sync_vector_index(
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            chroma_dir=str(self.chroma_dir),
            embedder=self.embedder,
        )
        self.assertEqual(removed["docs_removed"], 1)
        self.assertEqual(removed["docs_unchanged"], 2)
        self.assertNotIn("label:drugx", collection_doc_hashes(collection))

        # 全量重建
        rebuilt = sync_vector_index(
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            chroma_dir=str(self.chroma_dir),
            embedder=self.embedder,
            rebuild=True,
        )
        self.assertEqual(rebuilt["docs_embedded"], 2)
        self.assertEqual(rebuilt["docs_unchanged"], 0)
        self.assertEqual(rebuilt["vectors_total"], rebuilt["chunks_embedded"])


@unittest.skipUnless(HAS_CHROMA, "需要安装 chromadb")
class QaTests(RagFixture):
    def setUp(self):
        super().setUp()
        self.build_indexed_db()
        self.sync = sync_vector_index(
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            chroma_dir=str(self.chroma_dir),
            embedder=self.embedder,
        )
        self.assertTrue(self.sync["enabled"])

    def test_parse_citations(self):
        self.assertEqual(qa.parse_citations("结论 [S1][S3] 另有 [S1] 与 [S9]", 3), ([1, 3], [9]))
        self.assertEqual(qa.parse_citations("没有标注", 3), ([], []))
        self.assertEqual(qa.parse_citations("", 0), ([], []))

    def test_build_qa_messages_contains_sources_and_query(self):
        hits, _ = qa.retrieve(str(self.db_path), "GalNAc 递送 肝细胞", top_k=3, embedder=self.embedder, chroma_dir=str(self.chroma_dir))
        messages = build_qa_messages("GalNAc 递送 肝细胞", hits)
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("只能依据", messages[0]["content"])
        self.assertIn(NO_ANSWER_TEXT, messages[0]["content"])
        user = messages[1]["content"]
        self.assertIn("【参考资料】", user)
        self.assertIn("[S1]", user)
        self.assertIn("GalNAc 递送 肝细胞", user)

    def test_retrieve_modes_and_fallback(self):
        hits, info = qa.retrieve(
            str(self.db_path),
            "GalNAc 递送 肝细胞",
            top_k=3,
            embedder=self.embedder,
            chroma_dir=str(self.chroma_dir),
            min_similarity=0.08,
        )
        self.assertEqual(info["mode"], "hybrid")
        self.assertEqual(info["vector_error"], "")
        self.assertGreater(info["vector_hits"], 0)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["doc_id"], "PMID:111")
        self.assertIn("bm25", hits[0]["retrievers"])
        self.assertIn("vector", hits[0]["retrievers"])
        self.assertEqual([hit["rank"] for hit in hits], list(range(1, len(hits) + 1)))

        _, bm25_only = qa.retrieve(str(self.db_path), "GalNAc 递送 肝细胞", top_k=3, use_vector=False)
        self.assertEqual(bm25_only["mode"], "bm25")
        self.assertEqual(bm25_only["vector_hits"], 0)

        # 向量库目录不存在：降级为 BM25，并如实记录原因
        hits2, degraded = qa.retrieve(
            str(self.db_path),
            "GalNAc 递送 肝细胞",
            top_k=3,
            embedder=self.embedder,
            chroma_dir=str(self.tmp_root / "没有这个向量库"),
        )
        self.assertEqual(degraded["mode"], "bm25")
        self.assertIn("VectorStoreError", degraded["vector_error"])
        self.assertTrue(hits2)

        # 知识库外问题
        empty_hits, empty_info = qa.retrieve(
            str(self.db_path), "量子计算机超导量子比特", top_k=3, embedder=self.embedder, chroma_dir=str(self.chroma_dir)
        )
        self.assertEqual(empty_hits, [])
        self.assertEqual(empty_info["mode"], "none")

    def test_answer_question_with_fake_llm_logs_and_marks_citations(self):
        class FakeLLM:
            def __init__(self, content: str):
                self.content = content
                self.calls: list[dict] = []

            def chat(self, messages, temperature=0.2, **kwargs):
                self.calls.append({"messages": messages, "temperature": temperature})
                return {
                    "content": self.content,
                    "model": "deepseek-chat",
                    "prompt_tokens": 120,
                    "completion_tokens": 30,
                    "latency_ms": 10,
                }

        fake = FakeLLM("GalNAc 偶联 siRNA 通过去唾液酸糖蛋白受体进入肝细胞 [S1]，脱靶与种子区有关 [S2]。")
        result = qa.answer_question(
            "GalNAc 递送 肝细胞 脱靶 种子区",
            db_path=str(self.db_path),
            top_k=2,
            embedder=self.embedder,
            chroma_dir=str(self.chroma_dir),
            llm=fake,
            session_id="sess-1",
        )
        self.assertTrue(result["used_llm"])
        self.assertEqual(result["model"], "deepseek-chat")
        self.assertEqual(result["citations"], [1, 2])
        self.assertEqual(result["invalid_citations"], [])
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(len(result["sources"]), 2)
        self.assertTrue(all(entry["cited"] for entry in result["sources"]))
        self.assertEqual(result["uncited_refs"], [])
        self.assertEqual(result["prompt_tokens"], 120)
        self.assertEqual(result["completion_tokens"], 30)
        self.assertIsNotNone(result["log_id"])

        rows = self.query("SELECT session_id, user_query, route, sources, bot_response, latency_ms FROM chat_logs WHERE id = ?", (result["log_id"],))
        self.assertEqual(len(rows), 1)
        session_id, user_query, route, sources_json, bot_response, latency_ms = rows[0]
        self.assertEqual(session_id, "sess-1")
        self.assertEqual(user_query, "GalNAc 递送 肝细胞 脱靶 种子区")
        self.assertEqual(route, "rag")
        self.assertEqual(bot_response, fake.content)
        self.assertIsInstance(latency_ms, int)
        sources = json.loads(sources_json)
        self.assertEqual([s["ref"] for s in sources], ["S1", "S2"])
        self.assertTrue(all("doc_id" in s and "cited" in s for s in sources))

    def test_answer_question_flags_invalid_and_uncited_refs(self):
        class FakeLLM:
            def chat(self, messages, temperature=0.2, **kwargs):
                return {"content": "只有第一条资料支撑这个结论 [S1]，另外引用了不存在的 [S7]。", "model": "deepseek-chat"}

        result = qa.answer_question(
            "GalNAc 递送 肝细胞",
            db_path=str(self.db_path),
            top_k=2,
            embedder=self.embedder,
            chroma_dir=str(self.chroma_dir),
            llm=FakeLLM(),
        )
        self.assertEqual(result["citations"], [1])
        self.assertEqual(result["invalid_citations"], [7])
        self.assertEqual(result["uncited_refs"], ["S2"])
        self.assertFalse(result["sources"][0]["cited"] is False)
        self.assertFalse(result["sources"][1]["cited"])

    def test_no_hit_answers_without_calling_llm(self):
        class ExplodingLLM:
            def chat(self, *args, **kwargs):
                raise AssertionError("没有命中时不应调用大模型")

        result = qa.answer_question(
            "量子计算机超导量子比特",
            db_path=str(self.db_path),
            top_k=3,
            embedder=self.embedder,
            chroma_dir=str(self.chroma_dir),
            llm=ExplodingLLM(),
        )
        self.assertFalse(result["used_llm"])
        self.assertEqual(result["answer"], qa.NO_HIT_ANSWER)
        self.assertEqual(result["sources"], [])
        self.assertIsNotNone(result["log_id"])
        rows = self.query("SELECT route, bot_response FROM chat_logs WHERE id = ?", (result["log_id"],))
        self.assertEqual(rows[0][0], "rag")
        self.assertEqual(rows[0][1], qa.NO_HIT_ANSWER)

    def test_log_failure_does_not_break_answer(self):
        class FakeLLM:
            def chat(self, messages, temperature=0.2, **kwargs):
                return {"content": "结论 [S1]", "model": "deepseek-chat"}

        with mock.patch("rag.qa.database.save_log", side_effect=RuntimeError("database is locked")):
            result = qa.answer_question(
                "GalNAc 递送 肝细胞",
                db_path=str(self.db_path),
                top_k=1,
                embedder=self.embedder,
                chroma_dir=str(self.chroma_dir),
                llm=FakeLLM(),
            )
        self.assertIsNone(result["log_id"])
        self.assertIn("database is locked", result["log_error"])
        self.assertEqual(result["answer"], "结论 [S1]")

    def test_empty_query_raises(self):
        with self.assertRaises(ValueError):
            qa.answer_question("   ", db_path=str(self.db_path), llm=None)


class LLMClientTests(unittest.TestCase):
    def test_missing_key_raises(self):
        with mock.patch("rag.llm.get_env", side_effect=lambda name, default="": default):
            with self.assertRaises(LLMError) as ctx:
                DeepSeekClient()
        self.assertIn("DEEPSEEK_API_KEY", str(ctx.exception))

    def test_chat_returns_content_and_usage(self):
        captured: dict = {}

        class FakeCompletions:
            def create(self, **kwargs):
                captured.update(kwargs)
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="回答 [S1]"))],
                    usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7),
                    model="deepseek-chat",
                )

        fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
        client = DeepSeekClient(api_key="sk-test", client=fake_client)
        result = client.chat(
            [{"role": "user", "content": "你好"}],
            temperature=0.1,
            max_tokens=64,
            response_format={"type": "json_object"},
        )
        self.assertEqual(result["content"], "回答 [S1]")
        self.assertEqual(result["prompt_tokens"], 11)
        self.assertEqual(result["completion_tokens"], 7)
        self.assertEqual(result["model"], "deepseek-chat")
        self.assertIsInstance(result["latency_ms"], int)
        self.assertEqual(captured["model"], "deepseek-chat")
        self.assertEqual(captured["temperature"], 0.1)
        self.assertEqual(captured["max_tokens"], 64)
        self.assertEqual(captured["response_format"], {"type": "json_object"})

    def test_retry_then_failure(self):
        attempts = {"n": 0}

        class FlakyCompletions:
            def create(self, **kwargs):
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise TimeoutError("timed out")
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
                    usage=None,
                    model="deepseek-chat",
                )

        client = DeepSeekClient(api_key="sk-test", max_retries=1, client=SimpleNamespace(chat=SimpleNamespace(completions=FlakyCompletions())))
        with mock.patch("rag.llm.time.sleep"):
            result = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result["content"], "ok")
        self.assertEqual(result["prompt_tokens"], 0)
        self.assertEqual(attempts["n"], 2)

        class AlwaysFails:
            def create(self, **kwargs):
                raise ConnectionError("network down")

        client2 = DeepSeekClient(api_key="sk-test", max_retries=1, client=SimpleNamespace(chat=SimpleNamespace(completions=AlwaysFails())))
        with mock.patch("rag.llm.time.sleep"):
            with self.assertRaises(LLMError) as ctx:
                client2.chat([{"role": "user", "content": "hi"}])
        self.assertIn("network down", str(ctx.exception))

    def test_empty_messages_raises(self):
        client = DeepSeekClient(api_key="sk-test", client=SimpleNamespace())
        with self.assertRaises(ValueError):
            client.chat([])


@unittest.skipUnless(HAS_CHROMA, "需要安装 chromadb")
class IngestCliVectorTests(RagFixture):
    def test_cli_skips_vectors_without_key(self):
        with contextlib.redirect_stdout(io.StringIO()):
            load_all(self.data_dir, str(self.db_path))
        out = io.StringIO()
        with mock.patch("rag.env.get_env", side_effect=lambda name, default="": default):
            with contextlib.redirect_stdout(out):
                rc = ingest.main(["--db", str(self.db_path), "--data-dir", str(self.data_dir)])
        self.assertEqual(rc, 0)
        self.assertIn("向量索引：未启用（未配置 DASHSCOPE_API_KEY", out.getvalue())

    def test_cli_no_vectors_flag(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ingest.main(["--db", str(self.db_path), "--data-dir", str(self.data_dir), "--no-vectors"])
        self.assertEqual(rc, 0)
        self.assertIn("按 --no-vectors 跳过", out.getvalue())

    def test_cli_explicit_vectors_without_key_fails(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("rag.env.get_env", side_effect=lambda name, default="": default):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = ingest.main(["--db", str(self.db_path), "--data-dir", str(self.data_dir), "--vectors"])
        self.assertEqual(rc, 1)
        self.assertIn("向量索引：同步失败", err.getvalue())
        self.assertIn("DASHSCOPE_API_KEY", err.getvalue())


@unittest.skipUnless(HAS_CHROMA, "需要安装 chromadb")
class SmokeTests(RagFixture):
    def test_retrieval_only_smoke(self):
        import evaluation.smoke as smoke

        self.build_indexed_db()
        sync_vector_index(
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            chroma_dir=str(self.chroma_dir),
            embedder=self.embedder,
        )
        questions = self.tmp_root / "smoke.json"
        questions.write_text(
            json.dumps(
                [
                    {
                        "id": "T1",
                        "query": "GalNAc 递送 肝细胞",
                        "expected_doc_ids": ["PMID:111"],
                        "expected_keywords": ["GalNAc"],
                    },
                    {
                        "id": "T2",
                        "query": "量子计算机超导量子比特",
                        "expected_doc_ids": [],
                        "expected_keywords": [],
                        "expected_behavior": "no_answer",
                    },
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        summary = smoke.run_smoke(
            questions_path=questions,
            db_path=str(self.db_path),
            top_k=3,
            chroma_dir=str(self.chroma_dir),
            embedder=self.embedder,
            min_similarity=0.08,
        )
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["answerable_hit_at_k"], 1)
        self.assertEqual(summary["out_of_domain_correct"], 1)
        self.assertEqual(summary["rows"][0]["rank"], 1)
        self.assertEqual(summary["rows"][0]["mode"], "hybrid")
        self.assertTrue(summary["rows"][0]["passed"])
        self.assertTrue(summary["rows"][1]["passed"])


if __name__ == "__main__":
    unittest.main()
