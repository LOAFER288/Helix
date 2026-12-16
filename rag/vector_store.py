#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ChromaDB 向量库封装：持久化目录、集合、写入、删除、相似检索。

约定：
- 向量库默认放在仓库根目录 `chroma_db/`（可用环境变量 `SIRNA_CHROMA_DIR` 覆盖，
  已被 `.gitignore` 忽略，不提交到 Git）；
- 集合名默认 `sirna_chunks`，距离度量为余弦（`hnsw:space = cosine`），
  因此 `similarity = 1 - distance`；
- 每条向量记录的 id 就是 SQLite 里的 `chunk_id`（如 `pmid:35997897:000`），
  元数据带 `doc_id`、`content_hash` 等，便于与 FTS5 对齐、按文档增量更新；
- 所有向量都由调用方算好后传入（`embeddings=...`），不使用 Chroma 自带的
  默认 EmbeddingFunction，避免首次运行去联网下载模型。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from rag.env import get_env

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_COLLECTION_NAME = "sirna_chunks"
UPSERT_BATCH_SIZE = 100
# 向量召回的最低余弦相似度阈值：低于它的命中视为不相关丢弃。
# 向量库对任何问句都会返回“最近”的若干条，没有阈值的话知识库外问题也会带出
# 一批弱相关资料，进而被当成依据。0.25 是保守的经验值，接入真实 Embedding 后
# 应结合测试集调整（可通过 vector_search 的 min_similarity 参数覆盖）。
DEFAULT_MIN_SIMILARITY = 0.25


class VectorStoreError(RuntimeError):
    """向量库操作失败（缺少依赖、集合不存在等）。"""


def default_chroma_dir() -> Path:
    """向量库目录：环境变量 SIRNA_CHROMA_DIR 优先，否则仓库根目录 chroma_db。"""
    custom = get_env("SIRNA_CHROMA_DIR")
    if custom:
        return Path(custom).expanduser().resolve()
    return (REPO_ROOT / "chroma_db").resolve()


def _import_chromadb():
    try:
        import chromadb  # type: ignore
    except Exception as exc:  # pragma: no cover - 依赖缺失时给出可读提示
        raise VectorStoreError(
            "未安装 chromadb，无法使用向量检索。请先执行：python -m pip install -r requirements.txt"
        ) from exc
    return chromadb


def open_collection(
    path: Optional[str] = None,
    name: Optional[str] = None,
    create: bool = True,
):
    """打开（必要时创建）向量集合。

    create=False 时集合不存在会抛 VectorStoreError；create=True 时目录不存在
    会自动创建。
    """
    chromadb = _import_chromadb()
    directory = Path(path).expanduser().resolve() if path else default_chroma_dir()
    collection_name = name or get_env("SIRNA_CHROMA_COLLECTION", DEFAULT_COLLECTION_NAME)
    try:
        if create:
            directory.mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(path=str(directory))
            return client.get_or_create_collection(
                name=collection_name,
                metadata={"hnsw:space": "cosine"},
            )
        if not directory.exists():
            raise VectorStoreError(f"向量库目录不存在：{directory}")
        client = chromadb.PersistentClient(path=str(directory))
        return client.get_collection(name=collection_name)
    except VectorStoreError:
        raise
    except Exception as exc:
        raise VectorStoreError(f"打开向量集合失败（{directory} / {collection_name}）：{exc}") from exc


def collection_doc_hashes(collection) -> dict[str, str]:
    """返回集合中每个文档已入库的 content_hash：doc_id -> content_hash。

    同一文档多个片段的 content_hash 相同；元数据缺失时记空串。
    """
    data = collection.get(include=["metadatas"])
    metadatas = data.get("metadatas") or []
    hashes: dict[str, str] = {}
    for meta in metadatas:
        if not isinstance(meta, dict):
            continue
        doc_id = str(meta.get("doc_id") or "")
        if doc_id and doc_id not in hashes:
            hashes[doc_id] = str(meta.get("content_hash") or "")
    return hashes


def collection_count(collection) -> int:
    try:
        return int(collection.count())
    except Exception:
        return 0


def delete_document(collection, doc_id: str) -> int:
    """删除某文档的全部向量，返回删除前该文档的片段数。"""
    existing = collection.get(where={"doc_id": doc_id}, include=["metadatas"])
    ids = existing.get("ids") or []
    if ids:
        collection.delete(ids=ids)
    return len(ids)


def upsert_chunks(
    collection,
    records: Sequence[dict],
    batch_size: int = UPSERT_BATCH_SIZE,
) -> int:
    """批量写入片段向量（同 chunk_id 覆盖），返回写入条数。

    每条记录键：chunk_id、doc_id、text、embedding（list[float]）、metadata（dict）。
    """
    if batch_size <= 0:
        raise ValueError("batch_size 必须为正整数")
    written = 0
    for start in range(0, len(records), batch_size):
        batch = records[start : start + batch_size]
        collection.upsert(
            ids=[str(item["chunk_id"]) for item in batch],
            documents=[str(item["text"]) for item in batch],
            embeddings=[[float(v) for v in item["embedding"]] for item in batch],
            metadatas=[dict(item["metadata"]) for item in batch],
        )
        written += len(batch)
    return written


def query_similar(
    collection,
    query_embedding: Sequence[float],
    top_k: int = 10,
) -> list[dict]:
    """向量相似检索，返回按相似度降序的命中列表（含 chunk_id、doc_id、similarity）。"""
    if top_k <= 0:
        return []
    total = collection_count(collection)
    if total == 0:
        return []
    result = collection.query(
        query_embeddings=[[float(v) for v in query_embedding]],
        n_results=min(int(top_k), total),
        include=["metadatas", "distances"],
    )
    ids = (result.get("ids") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    hits: list[dict] = []
    for position, chunk_id in enumerate(ids):
        distance = float(distances[position]) if position < len(distances) else 1.0
        meta = metadatas[position] if position < len(metadatas) and isinstance(metadatas[position], dict) else {}
        hits.append(
            {
                "chunk_id": str(chunk_id),
                "doc_id": str(meta.get("doc_id") or ""),
                "distance": distance,
                "similarity": 1.0 - distance,
                "retriever": "vector",
            }
        )
    return hits


def vector_search(
    query: str,
    top_k: int = 10,
    embedder: Any = None,
    chroma_dir: Optional[str] = None,
    collection_name: Optional[str] = None,
    min_similarity: Optional[float] = None,
) -> list[dict]:
    """把问句向量化后在 Chroma 中检索，返回命中列表（chunk_id、doc_id、similarity）。

    集合为空或不存在时返回空列表；embedder 为空时按 `.env` 创建 DashScope 客户端，
    缺密钥会抛 `rag.embed.EmbeddingError`，由调用方决定是否降级为纯关键词检索。
    min_similarity 为最低余弦相似度（默认 DEFAULT_MIN_SIMILARITY），低于阈值的
    命中被丢弃；为过滤留出余量，会先按 2 倍 top_k 取候选再过滤截断。
    """
    if top_k <= 0:
        return []
    if embedder is None:
        from rag.embed import create_embedder

        embedder = create_embedder()
    collection = open_collection(path=chroma_dir, name=collection_name, create=False)
    total = collection_count(collection)
    if total == 0:
        return []
    threshold = DEFAULT_MIN_SIMILARITY if min_similarity is None else float(min_similarity)
    query_embedding = embedder.embed_query(query)
    raw = query_similar(collection, query_embedding, top_k=min(max(top_k * 2, top_k), total))
    return [hit for hit in raw if hit["similarity"] >= threshold][:top_k]
