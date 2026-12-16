"""验证来源异常、向量化失败都不会被当作删除通知。只用临时库和离线向量。"""

import contextlib
import importlib.util
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ingest
from rag.embed import HashingEmbedder
from rag.vector_store import open_collection
from rag.vector_sync import sync_vector_index


class IndexSafetyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.data = root / "data"
        self.lit = self.data / "literature"
        self.lit.mkdir(parents=True)
        (self.data / "regulatory").mkdir()
        self.source = self.lit / "sample.md"
        self.source.write_text("---\ndoc_id: A\n---\n## First\nOld text.\n## Second\nMore.", encoding="utf8")
        self.args = dict(db_path=str(root / "test.db"), data_dir=str(self.data))
        self.vectors = dict(chroma_dir=str(root / "chroma"), collection_name="test_safety")
        self.embedder = HashingEmbedder()
        self.out = io.StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stderr(self.out))
        stack.enter_context(contextlib.redirect_stdout(self.out))
        self.assertEqual(ingest.ingest_documents(**self.args)["chunks_total"], 2)

    def rows(self):
        with contextlib.closing(sqlite3.connect(self.args["db_path"])) as conn:
            return conn.execute("SELECT doc_id, chunk_id, text FROM chunks_fts ORDER BY chunk_id").fetchall()

    def sync(self, **kwargs):
        return sync_vector_index(**self.args, **self.vectors, embedder=self.embedder, **kwargs)

    def test_invalid_documents_pause_deletions_but_allow_additions(self):
        before = self.rows()
        (self.lit / "B.md").write_text("New text.", encoding="utf8")
        for content in [b"", b"# Title only", b"\xff", b"---\nkey: [\n---\ntext", b"---\nkey: test"]:
            with self.subTest(content=content):
                self.source.write_bytes(content)
                stats = ingest.ingest_documents(**self.args)
                self.assertEqual(stats["skipped_files"], 1)
                self.assertEqual(stats["deleted_docs"], 0)
                self.assertEqual(stats["docs_indexed"], 2)
                self.assertEqual([row for row in self.rows() if row[0] == "A"], before)
        self.source.unlink()
        self.assertEqual(ingest.ingest_documents(**self.args)["deleted_docs"], 1)

    def test_missing_directory_and_failed_rebuild(self):
        before = self.rows()
        self.lit.rename(self.data / "offline")
        self.assertEqual(ingest.ingest_documents(**self.args)["deleted_docs"], 0)
        cmd = ["--db", self.args["db_path"], "--data-dir", str(self.data), "--no-vectors"]
        self.assertEqual(ingest.main(cmd), 1)
        self.assertEqual(ingest.main(cmd + ["--rebuild"]), 1)
        self.assertIn("已取消重建", self.out.getvalue())
        self.assertEqual(self.rows(), before)

    @unittest.skipUnless(importlib.util.find_spec("chromadb"), "需要安装 chromadb")
    def test_vectors_survive_incomplete_scan_and_embedding_failure(self):
        self.assertEqual(self.sync()["vectors_total"], 2)
        collection = open_collection(self.vectors["chroma_dir"], self.vectors["collection_name"], create=False)
        before = collection.get(include=["documents", "metadatas"])
        self.source.write_text("", encoding="utf8")
        self.assertEqual(self.sync()["docs_removed"], 0)
        with self.assertRaises(ingest.IncompleteScanError):
            self.sync(rebuild=True)
        self.source.write_text("---\ndoc_id: A\n---\nShorter.", encoding="utf8")
        for rebuild in (False, True):
            with mock.patch.object(self.embedder, "embed_texts", side_effect=RuntimeError("offline")):
                with self.assertRaisesRegex(RuntimeError, "offline"):
                    self.sync(rebuild=rebuild)
            self.assertEqual(collection.get(include=["documents", "metadatas"]), before)
        self.assertEqual(self.sync()["vectors_total"], 1)
        self.assertIn("Shorter.", collection.get()["documents"][0])
        self.source.unlink()
        self.assertEqual(self.sync()["vectors_total"], 0)
