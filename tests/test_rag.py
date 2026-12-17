#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rag.chunking、ingest.py 与 rag.retrieve 的单元测试（标准库 unittest）。

运行方式（仓库根目录）：
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 测试隔离：即使本机 .env 里配置了真实密钥，单元测试也不得调用外部接口或写入真实向量库
os.environ["DASHSCOPE_API_KEY"] = ""
os.environ["DEEPSEEK_API_KEY"] = ""

import database  # noqa: E402
import ingest  # noqa: E402
from rag.chunking import (  # noqa: E402
    Chunk,
    build_index_text,
    chunk_document,
    estimate_tokens,
    parse_index_text,
    split_sections,
)
from rag.retrieve import (  # noqa: E402
    build_fts_query,
    expand_query,
    hydrate_chunks,
    hybrid_search,
    rrf_fuse,
    search_fts,
)
from scripts.load_data import load_all  # noqa: E402


def _write_md(path: Path, meta: dict, body: str) -> None:
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, default_flow_style=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{front}---\n\n{body.strip()}\n", encoding="utf-8")


class ChunkingTests(unittest.TestCase):
    def test_estimate_tokens_basic(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("   \n\t "), 0)
        self.assertGreater(estimate_tokens("siRNA delivery to hepatocytes"), 3)
        self.assertGreater(estimate_tokens("siRNA 递送 肝细胞"), estimate_tokens("siRNA"))
        # 单调性：多加一句，估算值不减
        base = "GalNAc siRNA conjugates bind the asialoglycoprotein receptor."
        self.assertGreaterEqual(estimate_tokens(base + " They are taken up by hepatocytes."), estimate_tokens(base))

    def test_split_sections_extracts_headings_and_ignores_preamble(self):
        body = (
            "# Doc Title\n\n**Journal:** Test (2024)\n"
            "**Authors:** A, B\n\n"
            "## Abstract\n\nAbstract text here.\n\n"
            "## Warnings and cautions\n\nWarning text one.\n\n"
            "### 2.1 Hepatic injury\n\nSub section text.\n"
        )
        sections = split_sections(body)
        self.assertEqual(
            sections,
            [
                ("Abstract", "Abstract text here."),
                ("Warnings and cautions", "Warning text one."),
                ("Warnings and cautions > 2.1 Hepatic injury", "Sub section text."),
            ],
        )
        joined = " ".join(text for _, text in sections)
        self.assertNotIn("Journal", joined)
        self.assertNotIn("Doc Title", joined)

    def test_split_sections_plain_body_without_subheadings(self):
        self.assertEqual(split_sections("# Only Title\n\nPlain body text."), [("", "Plain body text.")])
        self.assertEqual(split_sections("Plain body without title."), [("", "Plain body without title.")])
        self.assertEqual(split_sections(""), [])
        self.assertEqual(split_sections("# Only Title"), [])

    def test_chunk_document_overlap_and_size_limit(self):
        body = (
            "# Overlap Fixture\n\n## Abstract\n\n"
            + " ".join(f"Sentence number {i} is here." for i in range(1, 13))
        )
        chunks = chunk_document("DOC:1", body, max_tokens=14, overlap_tokens=7)
        self.assertGreaterEqual(len(chunks), 3)
        self.assertTrue(all(isinstance(c, Chunk) for c in chunks))
        for i, chunk in enumerate(chunks):
            self.assertEqual(chunk.doc_id, "DOC:1")
            self.assertEqual(chunk.chunk_id, f"DOC:1:{i:03d}")
            self.assertEqual(chunk.index, i)
            self.assertEqual(chunk.section, "Abstract")
            self.assertLessEqual(chunk.tokens, 14, msg=f"片段超过上限：{chunk.text!r} -> {chunk.tokens}")
            self.assertEqual(chunk.tokens, estimate_tokens(chunk.text))
        # 相邻片段有重叠：后一片段以片段前最后一句开头
        for previous, current in zip(chunks, chunks[1:]):
            last_unit = previous.text.split("\n\n")[-1]
            self.assertTrue(current.text.startswith(last_unit), msg=(previous.text, current.text))

    def test_chunk_document_empty_and_invalid_params(self):
        self.assertEqual(chunk_document("X", "   \n"), [])
        with self.assertRaises(ValueError):
            chunk_document("X", "## A\n\ntext", max_tokens=0)
        with self.assertRaises(ValueError):
            chunk_document("X", "## A\n\ntext", max_tokens=100, overlap_tokens=100)
        with self.assertRaises(ValueError):
            chunk_document("X", "## A\n\ntext", max_tokens=100, overlap_tokens=-1)

    def test_chunk_document_multiple_sections(self):
        body = "## One\n\n" + " ".join(f"Alpha sentence {i} here." for i in range(1, 8)) + \
               "\n\n## Two\n\n" + " ".join(f"Beta sentence {i} here." for i in range(1, 8))
        chunks = chunk_document("D", body, max_tokens=14, overlap_tokens=0)
        self.assertEqual({c.section for c in chunks}, {"One", "Two"})
        self.assertTrue(all("Alpha" in c.text for c in chunks if c.section == "One"))
        self.assertTrue(all("Beta" in c.text for c in chunks if c.section == "Two"))
        # index / chunk_id 在全篇内连续
        self.assertEqual([c.index for c in chunks], list(range(len(chunks))))

    def test_index_text_round_trip(self):
        index_text = build_index_text("Onpattro (patisiran): FDA label", "Indications and usage", "Body text.")
        self.assertEqual(index_text, "Onpattro (patisiran): FDA label\nSection: Indications and usage\n\nBody text.")
        self.assertEqual(
            parse_index_text(index_text),
            ("Onpattro (patisiran): FDA label", "Indications and usage", "Body text."),
        )
        self.assertEqual(parse_index_text("Just body"), ("", "", "Just body"))
        self.assertEqual(parse_index_text(build_index_text("", "", "Only body")), ("", "", "Only body"))


class QueryExpansionTests(unittest.TestCase):
    def test_expand_query_keeps_english_and_adds_glossary_terms(self):
        terms = expand_query("GalNAc 递送 肝靶向 机制")
        self.assertIn("GalNAc", terms)
        for expected in ("delivery", "liver", "hepatocyte", "mechanism"):
            self.assertIn(expected, terms)
        # 最长匹配优先：肝靶向不应再触发“靶向”的 target/targeting
        self.assertNotIn("targeting", terms)

    def test_expand_query_glossary_not_matching_half_words(self):
        terms = expand_query("siRNA 2'-O-methyl 修饰")
        self.assertIn("2'-O-methyl", terms)
        self.assertNotIn("thyl", [t.lower() for t in terms])
        self.assertIn("chemical modification", terms)

        terms2 = expand_query("GalNAc递送系统")
        self.assertIn("GalNAc", terms2)
        self.assertIn("delivery", terms2)

    def test_expand_query_handles_curly_quotes_and_empty(self):
        self.assertEqual(expand_query(""), [])
        self.assertEqual(expand_query("   \n "), [])
        self.assertEqual(expand_query("量子计算机超导量子比特"), [])
        terms = expand_query("siRNA 2\u2032-O-甲基 脱靶")
        self.assertIn("2'-O-methyl", terms)
        self.assertIn("off-target", terms)

    def test_generic_mechanism_is_not_a_domain_signal(self):
        self.assertEqual(build_fts_query("量子计算机超导量子比特的工作原理是什么？"), "")
        self.assertEqual(build_fts_query("它的作用机制"), "")
        self.assertIn("mechanism", expand_query("siRNA 的工作原理"))
        self.assertNotIn("RNAi", expand_query("光合作用原理"))

    def test_build_fts_query_quotes_terms(self):
        expr = build_fts_query("GalNAc 递送")
        self.assertEqual(expr, '"GalNAc" OR "N-acetylgalactosamine" OR "delivery" OR "deliver"')
        self.assertEqual(build_fts_query("量子计算机"), "")
        # 双引号被转义，不产生非法 FTS 语法
        expr2 = build_fts_query('say "hello" siRNA')
        self.assertIn('"hello"', expr2)
        self.assertIn('siRNA', expr2)

    def test_expand_query_can_disable_glossary_for_ablation(self):
        # 关闭词表扩展后只保留问句里直接出现的英文/数字词
        self.assertEqual(expand_query("GalNAc-siRNA 的肝毒性机制", use_glossary=False), ["GalNAc-siRNA"])
        self.assertEqual(expand_query("siRNA 2'-O-methyl 修饰", use_glossary=False), ["siRNA", "2'-O-methyl"])
        self.assertEqual(expand_query("如何降低肝毒性？", use_glossary=False), [])
        self.assertEqual(build_fts_query("GalNAc 递送", use_glossary=False), '"GalNAc"')
        # 默认仍启用词表扩展
        self.assertIn("delivery", expand_query("GalNAc 递送"))


class RagFixtureTestCase(unittest.TestCase):
    """带三篇夹具文档（2 文献 + 1 说明书）的临时库，目录名含中文。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="sirna_rag_test_")
        self.addCleanup(self._tmp.cleanup)
        self.tmp_root = Path(self._tmp.name)
        self.db_path = self.tmp_root / "云端RAG索引库" / "rag_test.db"
        self.data_dir = self.tmp_root / "测试数据"
        self.lit_dir = self.data_dir / "literature"
        self.reg_dir = self.data_dir / "regulatory"
        self.lit_dir.mkdir(parents=True)
        self.reg_dir.mkdir(parents=True)

        self.doc111_text = (
            "GalNAc conjugation enables receptor-mediated uptake of siRNA in hepatocytes. "
            "The ligand binds the asialoglycoprotein receptor on liver cells and improves delivery efficiency."
        )
        self.doc111_path = self.lit_dir / "111.md"
        _write_md(
            self.doc111_path,
            {
                "doc_id": "PMID:111",
                "pmid": "111",
                "doi": "10.1/111",
                "title": "GalNAc siRNA delivery to hepatocytes",
                "journal": "Test Journal",
                "year": 2024,
                "authors": "A, B",
                "source_type": "literature",
                "topic": "delivery",
                "url": "https://pubmed.ncbi.nlm.nih.gov/111/",
                "license": "PubMed abstract via NCBI E-utilities",
            },
            "# GalNAc siRNA delivery to hepatocytes\n\n**Journal:** Test Journal (2024)\n\n## Abstract\n\n"
            + self.doc111_text,
        )
        self.doc222_path = self.lit_dir / "222.md"
        _write_md(
            self.doc222_path,
            {
                "doc_id": "PMID:222",
                "pmid": "222",
                "doi": "10.1/222",
                "title": "Off-target effects of siRNA seed region",
                "journal": "Test Journal",
                "year": 2023,
                "authors": "C, D",
                "source_type": "literature",
                "topic": "offtarget",
                "url": "https://pubmed.ncbi.nlm.nih.gov/222/",
                "license": "PubMed abstract via NCBI E-utilities",
            },
            "# Off-target effects of siRNA seed region\n\n## Abstract\n\n"
            "Off-target silencing is driven by seed region pairing between the siRNA guide strand and "
            "partially complementary transcripts. Chemical modification of the seed region can reduce "
            "microRNA-like off-target activity without losing potency.",
        )
        self.label_path = self.reg_dir / "drugx.md"
        _write_md(
            self.label_path,
            {
                "doc_id": "label:drugx",
                "title": "DrugX (drugx): FDA label",
                "source_type": "label",
                "year": 2025,
                "generic_name": "drugx",
                "brand_name": "DrugX",
                "manufacturer": "Example Pharma",
                "pmid": "",
                "doi": "",
                "url": "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=test",
                "license": "openFDA drug label (public)",
                "effective_time": "20250101",
            },
            "# DrugX (drugx): FDA label\n\n**Source:** openFDA drug label API (effective 2025-01-01)\n\n"
            "## Indications and usage\n\n"
            "DrugX is indicated for the treatment of adults with a rare liver disease. "
            "It contains a small interfering RNA directed against a liver target.\n\n"
            "## Warnings and cautions\n\n"
            "Monitor liver function tests during treatment. Advise patients to report signs of hepatic injury.",
        )

    def build_indexed_db(self):
        with contextlib.redirect_stdout(io.StringIO()):
            load_all(self.data_dir, str(self.db_path))
            summary = ingest.ingest_documents(
                db_path=str(self.db_path),
                data_dir=str(self.data_dir),
                max_tokens=60,
                overlap_tokens=10,
                batch_id="batch-setup",
            )
        return summary

    def query(self, sql, params=()):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


class IngestTests(RagFixtureTestCase):
    def test_first_ingest_and_idempotent_rerun(self):
        first = self.build_indexed_db()
        self.assertEqual(first["docs_found"], 3)
        self.assertEqual(first["skipped_files"], 0)
        self.assertEqual(first["inserted_docs"], 3)
        self.assertEqual(first["updated_docs"], 0)
        self.assertEqual(first["unchanged_docs"], 0)
        self.assertEqual(first["deleted_docs"], 0)
        self.assertGreater(first["chunks_added"], 0)
        self.assertEqual(first["chunks_total"], first["chunks_added"])
        self.assertEqual(first["docs_indexed"], 3)
        self.assertFalse(first["vector_enabled"])
        self.assertEqual(
            self.query("SELECT COUNT(*) FROM chunks_fts")[0][0], first["chunks_total"]
        )
        log_rows = self.query("SELECT doc_id, action, chunks FROM ingest_log ORDER BY doc_id")
        self.assertEqual([row["action"] for row in log_rows], ["insert", "insert", "insert"])

        # 每个片段都带文档标题行，且都能取到 documents 元数据
        for row in self.query("SELECT doc_id, chunk_id, text FROM chunks_fts"):
            self.assertTrue(row["text"].startswith(("GalNAc siRNA delivery", "Off-target effects", "DrugX")))
            self.assertIn(":", row["chunk_id"])

        second = ingest.ingest_documents(
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            max_tokens=60,
            overlap_tokens=10,
            batch_id="batch-rerun",
        )
        self.assertEqual(second["unchanged_docs"], 3)
        self.assertEqual(second["inserted_docs"], 0)
        self.assertEqual(second["chunks_added"], 0)
        self.assertEqual(second["chunks_removed"], 0)
        self.assertEqual(second["chunks_total"], first["chunks_total"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM ingest_log")[0][0], 3)

    def test_update_delete_and_rebuild(self):
        self.build_indexed_db()
        old_chunk_ids = {
            row["chunk_id"] for row in self.query("SELECT chunk_id FROM chunks_fts WHERE doc_id = 'PMID:111'")
        }
        self.assertTrue(old_chunk_ids)

        # 修改一篇文档内容 → 只重写这一篇
        self.doc111_path.write_text(
            self.doc111_path.read_text(encoding="utf-8")
            + "\n\nNEW_MARKER follow-up experiments confirmed durable silencing in hepatocytes.\n",
            encoding="utf-8",
        )
        updated = ingest.ingest_documents(
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            max_tokens=60,
            overlap_tokens=10,
            batch_id="batch-update",
        )
        self.assertEqual(updated["updated_docs"], 1)
        self.assertEqual(updated["unchanged_docs"], 2)
        self.assertEqual(updated["inserted_docs"], 0)
        self.assertGreater(updated["chunks_added"], 0)
        self.assertEqual(updated["chunks_removed"], len(old_chunk_ids))
        texts = [row["text"] for row in self.query("SELECT text FROM chunks_fts WHERE doc_id = 'PMID:111'")]
        self.assertTrue(any("NEW_MARKER" in t for t in texts))
        actions = {
            row["doc_id"]: row["action"]
            for row in self.query(
                "SELECT doc_id, action FROM ingest_log WHERE id IN (SELECT MAX(id) FROM ingest_log GROUP BY doc_id)"
            )
        }
        self.assertEqual(actions, {"PMID:111": "update", "PMID:222": "insert", "label:drugx": "insert"})

        # 删除说明书 → 片段清掉并记 delete
        self.label_path.unlink()
        deleted = ingest.ingest_documents(
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            max_tokens=60,
            overlap_tokens=10,
            batch_id="batch-delete",
        )
        self.assertEqual(deleted["deleted_docs"], 1)
        self.assertEqual(deleted["unchanged_docs"], 2)
        self.assertEqual(
            self.query("SELECT COUNT(*) FROM chunks_fts WHERE doc_id = 'label:drugx'")[0][0], 0
        )
        last_log = self.query(
            "SELECT action, chunks FROM ingest_log WHERE doc_id = 'label:drugx' ORDER BY id DESC LIMIT 1"
        )[0]
        self.assertEqual((last_log["action"], last_log["chunks"]), ("delete", 0))

        # rebuild → 全部重写，最终块数与重建前一致
        before_total = deleted["chunks_total"]
        rebuilt = ingest.ingest_documents(
            db_path=str(self.db_path),
            data_dir=str(self.data_dir),
            max_tokens=60,
            overlap_tokens=10,
            rebuild=True,
            batch_id="batch-rebuild",
        )
        self.assertEqual(rebuilt["rebuilt_docs"], 2)
        self.assertEqual(rebuilt["chunks_added"], before_total)
        self.assertEqual(rebuilt["chunks_total"], before_total)
        self.assertEqual(
            self.query("SELECT COUNT(*) FROM ingest_log WHERE action = 'rebuild'")[0][0], 2
        )

    def test_broken_file_is_skipped_without_crashing(self):
        self.build_indexed_db()
        broken = self.lit_dir / "broken.md"
        broken.write_text("---\ntitle: [unclosed\n---\n\nBroken body.\n", encoding="utf-8")
        empty = self.lit_dir / "empty.md"
        empty.write_text("---\ndoc_id: empty\ntitle: Empty\n---\n\n   \n", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            summary = ingest.ingest_documents(
                db_path=str(self.db_path), data_dir=str(self.data_dir), batch_id="batch-broken"
            )
        self.assertEqual(summary["skipped_files"], 2)
        self.assertEqual(summary["unchanged_docs"], 3)
        self.assertIn("broken.md", err.getvalue())
        self.assertIn("empty.md", err.getvalue())

    def test_cli_main_prints_summary(self):
        with contextlib.redirect_stdout(io.StringIO()):
            load_all(self.data_dir, str(self.db_path))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ingest.main(
                ["--db", str(self.db_path), "--data-dir", str(self.data_dir), "--max-tokens", "60", "--overlap-tokens", "10"]
            )
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("扫描文档 3 篇", text)
        self.assertIn("新增 3", text)
        self.assertIn("向量索引：未启用", text)


class RetrievalTests(RagFixtureTestCase):
    def setUp(self):
        super().setUp()
        self.summary = self.build_indexed_db()

    def test_search_fts_chinese_query_hits_expected_doc(self):
        hits = search_fts(str(self.db_path), "GalNAc 递送 肝细胞", top_k=3)
        self.assertTrue(hits)
        top = hits[0]
        self.assertEqual(top["doc_id"], "PMID:111")
        self.assertEqual(top["title"], "GalNAc siRNA delivery to hepatocytes")
        self.assertEqual(top["year"], 2024)
        self.assertEqual(top["source_type"], "literature")
        self.assertEqual(top["section"], "Abstract")
        self.assertEqual(top["retriever"], "bm25")
        self.assertEqual(top["rank"], 1)
        self.assertLess(top["bm25"], 0)
        self.assertIn("GalNAc", top["text"])
        ranks = [h["rank"] for h in hits]
        self.assertEqual(ranks, list(range(1, len(hits) + 1)))
        bm25_scores = [h["bm25"] for h in hits]
        self.assertEqual(bm25_scores, sorted(bm25_scores))  # 越小越相关，升序

        off_target = search_fts(str(self.db_path), "脱靶效应 种子区", top_k=3)
        self.assertTrue(off_target)
        self.assertEqual(off_target[0]["doc_id"], "PMID:222")

        label_hits = search_fts(str(self.db_path), "DrugX 适应症", top_k=3)
        self.assertTrue(label_hits)
        self.assertEqual(label_hits[0]["doc_id"], "label:drugx")
        self.assertEqual(label_hits[0]["source_type"], "label")
        self.assertIn("Indications and usage", label_hits[0]["section"])

    def test_search_fts_no_terms_or_no_match(self):
        self.assertEqual(search_fts(str(self.db_path), "量子计算机超导量子比特"), [])
        self.assertEqual(search_fts(str(self.db_path), ""), [])
        self.assertEqual(search_fts(str(self.db_path), "GalNAc", top_k=0), [])

    def test_hydrate_chunks_and_rrf(self):
        all_chunks = self.query("SELECT chunk_id, doc_id FROM chunks_fts ORDER BY chunk_id")
        ids = [row["chunk_id"] for row in all_chunks]
        hydrated = hydrate_chunks(str(self.db_path), [ids[0], "不存在:000", ids[0]])
        self.assertEqual(len(hydrated), 1)
        self.assertEqual(hydrated[0]["chunk_id"], ids[0])
        self.assertEqual(hydrated[0]["retriever"], "vector")
        self.assertIsNone(hydrated[0]["bm25"])
        self.assertTrue(hydrated[0]["text"])
        self.assertEqual(hydrate_chunks(str(self.db_path), []), [])

        list1 = [
            {"chunk_id": "a", "retriever": "bm25", "title": "A"},
            {"chunk_id": "b", "retriever": "bm25", "title": "B"},
        ]
        list2 = [
            {"chunk_id": "b", "retriever": "vector", "score": 0.9},
            {"chunk_id": "c", "retriever": "vector", "score": 0.8},
        ]
        fused = rrf_fuse([list1, list2], k=60)
        self.assertEqual([item["chunk_id"] for item in fused], ["b", "a", "c"])
        scores = {item["chunk_id"]: item["rrf_score"] for item in fused}
        self.assertAlmostEqual(scores["a"], 1 / 61)
        self.assertAlmostEqual(scores["b"], 1 / 62 + 1 / 61)
        self.assertAlmostEqual(scores["c"], 1 / 62)
        self.assertEqual(fused[0]["retrievers"], ["bm25", "vector"])
        self.assertEqual(fused[0]["title"], "B")
        self.assertEqual([item["rank"] for item in fused], [1, 2, 3])
        self.assertEqual([item["chunk_id"] for item in rrf_fuse([list1, list2], top_k=2)], ["b", "a"])
        with self.assertRaises(ValueError):
            rrf_fuse([list1], k=0)

    def test_hybrid_search_without_and_with_vector_hits(self):
        only_bm25 = hybrid_search(str(self.db_path), "GalNAc 递送 肝细胞", top_k=2)
        direct = search_fts(str(self.db_path), "GalNAc 递送 肝细胞", top_k=2)
        self.assertEqual([h["chunk_id"] for h in only_bm25], [h["chunk_id"] for h in direct])
        self.assertEqual(only_bm25[0]["doc_id"], "PMID:111")

        # 模拟向量召回命中另一篇文档的片段（该片段不含 GalNAc 等 BM25 词）
        vector_chunk = self.query(
            "SELECT chunk_id FROM chunks_fts WHERE doc_id = 'PMID:222' ORDER BY chunk_id LIMIT 1"
        )[0]["chunk_id"]
        fused = hybrid_search(
            str(self.db_path),
            "GalNAc 递送 肝细胞",
            top_k=5,
            vector_hits=[{"chunk_id": vector_chunk, "similarity": 0.82}],
        )
        by_id = {item["chunk_id"]: item for item in fused}
        self.assertIn(vector_chunk, by_id)
        self.assertIn("vector", by_id[vector_chunk]["retrievers"])
        self.assertEqual(by_id[vector_chunk]["doc_id"], "PMID:222")
        self.assertTrue(by_id[vector_chunk]["text"].startswith("Off-target effects of siRNA seed region"))
        self.assertGreater(by_id[vector_chunk]["rrf_score"], 0)
        # BM25 命中项仍保留在融合结果中
        self.assertTrue(any("bm25" in item["retrievers"] for item in fused))


if __name__ == "__main__":
    unittest.main()
