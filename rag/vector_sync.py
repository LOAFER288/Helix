#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把切好的片段向量化并增量同步到 ChromaDB。

与 `ingest.py` 的 FTS5 索引并行维护，但互不依赖：
- 是否重算某篇文档，看 Chroma 里该文档片段的 `content_hash` 是否与当前文件一致，
  以及片段数是否一致；
- 新文档 → 向量化写入；内容变化 → 先删旧向量再写新向量；文件被删除 → 删除其向量；
- 每篇文档的所有片段拼成一批（按 `batch_size` 分次请求）调用 Embedding 接口，
  减少请求次数；
- 向量元数据包含 `embed_model`（模型名:维度）。换模型或换维度后，旧向量与新向量
  不在同一空间，需带 `rebuild=True` 重建，不能混用。

本模块不写 `ingest_log`（那是 FTS5 入库的日志），向量同步结果通过返回值统计与
命令行输出如实报告。
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

import database
from rag.chunking import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_OVERLAP_TOKENS,
    build_index_text,
    chunk_document,
)
from rag.vector_store import (
    collection_count,
    collection_doc_hashes,
    delete_document,
    open_collection,
    upsert_chunks,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_document_meta(db_path: Optional[str]) -> dict[str, dict]:
    """从 SQLite 的 documents 表读取元数据（title、year、url、pmid、doi 等）。"""
    try:
        conn = database.connect(db_path, readonly=True)
    except Exception:
        return {}
    try:
        rows = conn.execute(
            "SELECT doc_id, title, source_type, year, pmid, doi, url FROM documents"
        ).fetchall()
        return {row["doc_id"]: dict(row) for row in rows}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _collection_state(collection) -> tuple[dict[str, str], dict[str, int]]:
    """一次扫描取回：doc_id -> content_hash，以及 doc_id -> 已有片段数。"""
    data = collection.get(include=["metadatas"])
    metadatas = data.get("metadatas") or []
    hashes: dict[str, str] = {}
    counts: dict[str, int] = {}
    for meta in metadatas:
        if not isinstance(meta, dict):
            continue
        doc_id = str(meta.get("doc_id") or "")
        if not doc_id:
            continue
        counts[doc_id] = counts.get(doc_id, 0) + 1
        if doc_id not in hashes:
            hashes[doc_id] = str(meta.get("content_hash") or "")
    return hashes, counts


def _clean_meta(value: Any) -> Any:
    """Chroma 元数据只接受 str/int/float/bool，None 统一转空串或 0。"""
    if value is None:
        return ""
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def sync_vector_index(
    db_path: Optional[str] = None,
    data_dir: Optional[str] = None,
    chroma_dir: Optional[str] = None,
    collection_name: Optional[str] = None,
    embedder: Any = None,
    rebuild: bool = False,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
    batch_size: int = 10,
) -> dict:
    """增量同步向量索引，返回统计字典（计数均来自本次实际执行）。

    参数：
        db_path / data_dir / chroma_dir / collection_name：路径与集合名，默认按配置。
        embedder：提供 `embed_texts` 与 `identity` 的对象；None 时按 `.env` 创建
            DashScope 客户端，缺密钥会抛 `rag.embed.EmbeddingError`。
        rebuild：True 时清空集合后全部重写。
        max_tokens / overlap_tokens：与 FTS5 入库一致的分块参数。
        batch_size：单次向量化请求的文本条数上限（DashScope v3 为 10）。
    返回键：enabled、embed_model、collection、docs_found、docs_embedded、
        docs_unchanged、docs_removed、chunks_embedded、chunks_removed、
        vectors_total、elapsed_seconds。
    """
    started = time.time()
    from ingest import collect_documents  # 延迟导入，避免模块循环依赖

    if embedder is None:
        from rag.embed import create_embedder

        embedder = create_embedder()

    data_root = Path(data_dir) if data_dir is not None and str(data_dir) != "" else REPO_ROOT / "data"
    docs, _skipped = collect_documents(data_root)
    doc_meta = _load_document_meta(db_path)
    collection = open_collection(path=chroma_dir, name=collection_name, create=True)

    existing_hashes, existing_counts = _collection_state(collection)
    if rebuild and existing_hashes:
        all_ids = collection.get(include=["metadatas"]).get("ids") or []
        if all_ids:
            collection.delete(ids=all_ids)
        existing_hashes, existing_counts = {}, {}

    embedded = unchanged = removed = 0
    chunks_embedded = chunks_removed = 0
    current_ids = {doc.doc_id for doc in docs}

    for doc in docs:
        previous_hash = existing_hashes.get(doc.doc_id, "")
        previous_count = existing_counts.get(doc.doc_id, 0)
        if not rebuild and previous_hash == doc.content_hash and previous_count > 0:
            # 再核对一次片段数：分块参数改变时也要重写
            expected_chunks = len(
                chunk_document(doc.doc_id, doc.body, max_tokens=max_tokens, overlap_tokens=overlap_tokens)
            )
            if expected_chunks == previous_count:
                unchanged += 1
                continue

        if previous_count:
            chunks_removed += delete_document(collection, doc.doc_id)

        chunks = chunk_document(
            doc.doc_id, doc.body, max_tokens=max_tokens, overlap_tokens=overlap_tokens
        )
        if not chunks:
            continue
        texts = [build_index_text(doc.title, chunk.section, chunk.text) for chunk in chunks]
        vectors = embedder.embed_texts(texts)
        if len(vectors) != len(chunks):
            raise RuntimeError(
                f"向量化返回条数与片段数不一致（{doc.doc_id}）：期望 {len(chunks)}，实际 {len(vectors)}"
            )
        meta = doc_meta.get(doc.doc_id, {})
        title = str(meta.get("title") or doc.title)
        source_type = str(meta.get("source_type") or doc.source_type)
        year = meta.get("year")
        records = []
        for chunk, text, vector in zip(chunks, texts, vectors):
            records.append(
                {
                    "chunk_id": chunk.chunk_id,
                    "doc_id": doc.doc_id,
                    "text": text,
                    "embedding": vector,
                    "metadata": {
                        "doc_id": doc.doc_id,
                        "chunk_id": chunk.chunk_id,
                        "title": title,
                        "section": _clean_meta(chunk.section),
                        "source_type": source_type,
                        "year": _clean_meta(year if year is not None else 0),
                        "url": _clean_meta(meta.get("url")),
                        "pmid": _clean_meta(meta.get("pmid")),
                        "doi": _clean_meta(meta.get("doi")),
                        "content_hash": doc.content_hash,
                        "embed_model": str(getattr(embedder, "identity", "")),
                        "chunk_index": chunk.index,
                    },
                }
            )
        chunks_embedded += upsert_chunks(collection, records, batch_size=batch_size)
        embedded += 1

    for doc_id in sorted(set(existing_hashes) - current_ids):
        removed_count = delete_document(collection, doc_id)
        chunks_removed += removed_count
        removed += 1

    return {
        "enabled": True,
        "embed_model": str(getattr(embedder, "identity", "")),
        "collection": getattr(collection, "name", collection_name or ""),
        "docs_found": len(docs),
        "docs_embedded": embedded,
        "docs_unchanged": unchanged,
        "docs_removed": removed,
        "chunks_embedded": chunks_embedded,
        "chunks_removed": chunks_removed,
        "vectors_total": collection_count(collection),
        "elapsed_seconds": round(time.time() - started, 2),
    }
