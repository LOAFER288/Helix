#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""带引用的 RAG 问答链路：混合检索 → 拼接参考资料 → 调用 DeepSeek → 标注出处 → 写日志。

流程：
1. `retrieve()`：Chroma 向量召回（若已建向量且配置了密钥）与 SQLite FTS5 关键词
   召回分别取候选，用 RRF 融合（`rag.retrieve.hybrid_search`）；向量一路失败
   （未配置密钥、未建索引、向量库异常）时降级为纯关键词检索，并把原因写进
   `retrieval["vector_error"]`，不假装混合检索成功。
2. 没有命中：直接回答“知识库中没有检索到相关资料”，不调用大模型，避免无依据生成。
3. 有命中：按 [S1]…[Sn] 拼出参考资料，要求模型只依据资料回答并逐句标注编号。
4. 解析回答里的 [Sn] 标注，标记每条来源是否被引用；模型引用了不存在的编号时
   单独记录，不悄悄删掉。
5. 把问题、路由、检索上下文、来源、回答、耗时写入 SQLite `chat_logs`，返回
   `log_id` 供页面做点赞/点踩反馈。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import database  # noqa: E402
from rag.prompts import NO_ANSWER_TEXT, build_qa_messages  # noqa: E402
from rag.retrieve import hybrid_search  # noqa: E402
from rag.vector_store import vector_search  # noqa: E402

NO_HIT_ANSWER = (
    "知识库中没有检索到与这个问题相关的资料，无法回答。"
    "可以换一种问法，或确认问题是否属于小核酸药物（siRNA）研发相关范围。"
)

_CITATION_RE = re.compile(r"\[S(\d+)\]")


def parse_citations(text: str, n_sources: int) -> tuple[list[int], list[int]]:
    """解析回答中的 [Sn] 标注。

    返回 (valid_refs, invalid_refs)：
    - valid_refs：出现过的合法编号（1..n_sources），升序去重；
    - invalid_refs：超出范围的编号（如只有 3 条资料却写了 [S5]），升序去重。
    """
    valid: set[int] = set()
    invalid: set[int] = set()
    for match in _CITATION_RE.finditer(text or ""):
        number = int(match.group(1))
        if 1 <= number <= n_sources:
            valid.add(number)
        else:
            invalid.add(number)
    return sorted(valid), sorted(invalid)


def _source_entry(index: int, hit: dict) -> dict:
    return {
        "ref": f"S{index}",
        "chunk_id": hit.get("chunk_id") or "",
        "doc_id": hit.get("doc_id") or "",
        "title": hit.get("title") or "",
        "year": hit.get("year"),
        "source_type": hit.get("source_type") or "",
        "section": hit.get("section") or "",
        "url": hit.get("url") or "",
        "pmid": hit.get("pmid") or "",
        "doi": hit.get("doi") or "",
        "excerpt": (hit.get("text") or "")[:1200],
        "sha256": hit.get("sha256") or "",
        "cited": False,
    }


def retrieve(
    db_path: Optional[str],
    query: str,
    top_k: int = 5,
    use_vector: bool = True,
    embedder: Any = None,
    chroma_dir: Optional[str] = None,
    collection_name: Optional[str] = None,
    min_similarity: Optional[float] = None,
) -> tuple[list[dict], dict]:
    """混合检索入口，返回 (命中列表, 检索信息)。

    检索信息键：mode（"hybrid" / "bm25" / "none"）、bm25_hits、vector_hits、
    vector_error（向量一路不可用时的原因，成功为空串）。
    """
    if top_k <= 0:
        return [], {"mode": "none", "bm25_hits": 0, "vector_hits": 0, "vector_error": ""}
    pool = max(top_k * 3, 15)
    vector_hits: list[dict] = []
    vector_error = ""
    if use_vector:
        try:
            vector_hits = vector_search(
                query,
                top_k=pool,
                embedder=embedder,
                chroma_dir=chroma_dir,
                collection_name=collection_name,
                min_similarity=min_similarity,
            )
        except Exception as exc:  # 缺密钥、无索引、向量库异常：降级并如实记录
            vector_hits = []
            vector_error = f"{type(exc).__name__}: {exc}"

    hits = hybrid_search(
        db_path,
        query,
        top_k=top_k,
        vector_hits=vector_hits or None,
        candidate_k=pool,
    )
    bm25_count = sum(
        1
        for hit in hits
        if "bm25" in (hit.get("retrievers") or [hit.get("retriever") or ""])
    )
    if vector_hits and any("vector" in (hit.get("retrievers") or []) for hit in hits):
        mode = "hybrid"
    elif hits:
        mode = "bm25"
    else:
        mode = "none"
    info = {
        "mode": mode,
        "bm25_hits": bm25_count,
        "vector_hits": len(vector_hits),
        "vector_error": vector_error,
    }
    return hits, info


def answer_question(
    query: str,
    db_path: Optional[str] = None,
    session_id: str = "",
    top_k: int = 5,
    use_vector: bool = True,
    embedder: Any = None,
    chroma_dir: Optional[str] = None,
    collection_name: Optional[str] = None,
    llm: Any = None,
    temperature: float = 0.2,
    log: bool = True,
    min_similarity: Optional[float] = None,
    extra_context: str = "",
    route: str = "rag",
    original_query: str | None = None,
    on_delta: Callable[[str], None] | None = None,
) -> dict:
    """回答一个问题的完整链路，返回结构化结果（不直接打印）。

    返回键：query、answer、route（默认 "rag"，混合查询场景可传 "hybrid"）、sources
    （每条含 ref、标题、年份、来源类型、链接、cited 是否被引用）、hits（原始命中）、
    retrieval（检索信息）、used_llm、model、prompt_tokens、completion_tokens、
    citations、invalid_citations、uncited_refs、latency_ms、log_id、log_error。
    extra_context 为额外附带的【数据库查询结果】文本（混合查询时由上层传入）。
    llm 为空时按 `.env` 创建 DeepSeekClient（缺密钥会抛 rag.llm.LLMError）。
    """
    started = time.time()
    clean_query = (query or "").strip()
    if not clean_query:
        raise ValueError("问题不能为空")

    hits, retrieval = retrieve(
        db_path,
        clean_query,
        top_k=top_k,
        use_vector=use_vector,
        embedder=embedder,
        chroma_dir=chroma_dir,
        collection_name=collection_name,
        min_similarity=min_similarity,
    )

    if os.environ.get("HELIX_QA_FULLTEXT") != "0":
        from rag.expansion_qa import augment_hits, fulltext_limit_for_context

        limit, core_first = fulltext_limit_for_context(extra_context)
        hits, extra = augment_hits(hits, clean_query, limit=limit, core_first=core_first)
        retrieval["fulltext"] = extra

    sources: list[dict] = []
    citations: list[int] = []
    invalid_citations: list[int] = []
    uncited_refs: list[str] = []
    used_llm = False
    stream_error = ""
    model = ""
    prompt_tokens = completion_tokens = 0

    if not hits:
        answer = NO_HIT_ANSWER
    else:
        if llm is None:
            from rag.llm import DeepSeekClient

            llm = DeepSeekClient()
        messages = build_qa_messages(clean_query, hits, extra_context=extra_context)
        stream_options = {"on_delta": on_delta} if on_delta is not None else {}
        result = llm.chat(messages, temperature=temperature, **stream_options)
        stream_error = result.get("stream_error", "")
        answer = (result.get("content") or "").strip() or NO_ANSWER_TEXT
        used_llm = True
        model = str(result.get("model") or "")
        prompt_tokens = int(result.get("prompt_tokens") or 0)
        completion_tokens = int(result.get("completion_tokens") or 0)

        sources = [_source_entry(index, hit) for index, hit in enumerate(hits, start=1)]
        citations, invalid_citations = parse_citations(answer, len(sources))
        cited_set = set(citations)
        for entry in sources:
            number = int(entry["ref"][1:])
            entry["cited"] = number in cited_set
        uncited_refs = [entry["ref"] for entry in sources if not entry["cited"]]

    latency_ms = int((time.time() - started) * 1000)

    log_id: Optional[int] = None
    log_error = ""
    if log:
        try:
            context_payload = [
                {
                    "chunk_id": hit.get("chunk_id"),
                    "doc_id": hit.get("doc_id"),
                    "title": hit.get("title"),
                    "year": hit.get("year"),
                    "section": hit.get("section"),
                    "retrievers": hit.get("retrievers") or [hit.get("retriever") or ""],
                    "rrf_score": hit.get("rrf_score"),
                    "snippet": (hit.get("text") or "")[:200],
                }
                for hit in hits
            ]
            log_id = database.save_log(
                original_query or clean_query,
                retrieved_context=json.dumps(context_payload, ensure_ascii=False),
                bot_response=answer,
                session_id=session_id,
                route=route,
                sources=json.dumps(sources, ensure_ascii=False),
                latency_ms=latency_ms,
                path=db_path,
            )
        except Exception as exc:  # 日志失败不影响回答，但要如实报告
            log_error = f"{type(exc).__name__}: {exc}"

    return {
        "query": original_query or clean_query,
        "stream_error": stream_error,
        "answer": answer,
        "route": route,
        "sources": sources,
        "hits": hits,
        "retrieval": retrieval,
        "used_llm": used_llm,
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "citations": citations,
        "invalid_citations": invalid_citations,
        "uncited_refs": uncited_refs,
        "latency_ms": latency_ms,
        "log_id": log_id,
        "log_error": log_error,
    }


def _main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="带引用的文献问答（混合检索 + DeepSeek）")
    parser.add_argument("query", help="要提问的问题")
    parser.add_argument("--db", default=None, help="SQLite 路径；默认 SIRNA_DB_PATH 或 system_logs.db")
    parser.add_argument("--top-k", type=int, default=5, help="送给模型的参考资料条数（默认 5）")
    parser.add_argument("--no-vector", action="store_true", help="只用 FTS5 关键词检索，不查向量库")
    parser.add_argument("--no-log", action="store_true", help="不写入 chat_logs（调试用）")
    args = parser.parse_args(argv)

    try:
        result = answer_question(
            args.query,
            db_path=args.db,
            top_k=args.top_k,
            use_vector=not args.no_vector,
            log=not args.no_log,
        )
    except Exception as exc:
        print(f"问答失败（{type(exc).__name__}: {exc}）", file=sys.stderr)
        return 1

    print(f"检索方式：{result['retrieval']['mode']}（BM25 {result['retrieval']['bm25_hits']} 条，"
          f"向量 {result['retrieval']['vector_hits']} 条）")
    if result["retrieval"]["vector_error"]:
        print(f"向量检索降级原因：{result['retrieval']['vector_error']}")
    print(f"回答（模型：{result['model'] or '未调用'}，耗时 {result['latency_ms']} ms）：")
    print(result["answer"])
    if result["sources"]:
        print("\n参考来源：")
        for entry in result["sources"]:
            mark = "已引用" if entry["cited"] else "未被引用"
            year = entry["year"] if entry["year"] not in (None, "") else "年份不详"
            print(f"  [{entry['ref']}] {entry['title']} ({year}, {entry['source_type']}) {mark} {entry['url']}")
    if result["invalid_citations"]:
        print(f"注意：模型引用了不存在的编号 {result['invalid_citations']}")
    if result["log_id"] is not None:
        print(f"已写入 chat_logs，log_id={result['log_id']}")
    if result["log_error"]:
        print(f"日志写入失败：{result['log_error']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
