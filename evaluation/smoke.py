#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""10 题冒烟测试：检查混合检索与带引用问答链路是否跑通。

两种模式：
1. 默认（仅检索）：不调用大模型，只检查每题 Top-K 命中里是否包含期望文档，
   知识库外的问题（out_of_domain）期望返回空命中；不需要任何密钥，可随时运行：
       python evaluation/smoke.py
2. `--with-llm`：额外调用 DeepSeek 生成回答，检查关键词是否出现在回答中、
   是否引用了指定来源、是否出现不存在的引用编号、知识库外问题是否明确拒答（回答包含“没有足够依据”
   或“没有检索到”）。需要 .env 中配置 DEEPSEEK_API_KEY：
       python evaluation/smoke.py --with-llm

说明：
- 10 题金标集是人工挑选的小样本（8 题知识库内 + 2 题知识库外），只用于冒烟与
  回归，不代表严格评测；正式评测集与指标在后续阶段扩充。
- 关键词检查是“任一关键词出现即算命中”，只作粗略校验，不能替代人工判断答案对错。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rag import qa  # noqa: E402

DEFAULT_QUESTIONS = Path(__file__).resolve().parent / "smoke_10.json"
REFUSAL_MARKERS = ("没有足够依据", "没有检索到", "无法回答", "知识库中没有")


def _keyword_hit(answer: str, keywords: list[str]) -> bool:
    lowered = (answer or "").lower()
    return any(str(keyword).lower() in lowered for keyword in keywords)


def run_smoke(
    questions_path: Path = DEFAULT_QUESTIONS,
    db_path: str | None = None,
    top_k: int = 5,
    use_vector: bool = True,
    with_llm: bool = False,
    chroma_dir: str | None = None,
    log: bool = False,
    embedder=None,
    min_similarity: float | None = None,
) -> dict:
    items = json.loads(Path(questions_path).read_text(encoding="utf-8"))
    rows: list[dict] = []
    for item in items:
        query = item["query"]
        expected_docs = item.get("expected_doc_ids") or []
        expected_behavior = item.get("expected_behavior", "answer")
        keywords = item.get("expected_keywords") or []
        row: dict = {"id": item["id"], "query": query, "category": item.get("category", ""), "expected": expected_docs}

        if not with_llm:
            hits, info = qa.retrieve(
                db_path,
                query,
                top_k=top_k,
                use_vector=use_vector,
                embedder=embedder,
                chroma_dir=chroma_dir,
                min_similarity=min_similarity,
            )
            hit_ids = [hit.get("doc_id") for hit in hits]
            if expected_behavior == "no_answer":
                passed = len(hits) == 0
                rank = None
            else:
                rank = next((pos for pos, doc_id in enumerate(hit_ids, start=1) if doc_id in expected_docs), None)
                passed = rank is not None
            row.update(
                {
                    "mode": info["mode"],
                    "top_docs": hit_ids[:top_k],
                    "rank": rank,
                    "passed": passed,
                    "vector_error": info["vector_error"],
                }
            )
        else:
            result = qa.answer_question(
                query,
                db_path=db_path,
                top_k=top_k,
                use_vector=use_vector,
                embedder=embedder,
                chroma_dir=chroma_dir,
                log=log,
                min_similarity=min_similarity,
            )
            answer = result["answer"]
            hit_ids = [hit.get("doc_id") for hit in result["hits"]]
            retrieval_ok = None
            if expected_behavior == "no_answer":
                refused = (not result["used_llm"]) or any(marker in answer for marker in REFUSAL_MARKERS)
                passed = refused
            else:
                rank = next((pos for pos, doc_id in enumerate(hit_ids, start=1) if doc_id in expected_docs), None)
                retrieval_ok = rank is not None
                cited_ids = {hit_ids[n - 1] for n in result["citations"] if 1 <= n <= len(hit_ids)}
                row["expected_source_cited"] = bool(cited_ids.intersection(expected_docs))
                passed = (retrieval_ok and row["expected_source_cited"] and _keyword_hit(answer, keywords)
                          and not result["invalid_citations"])
            row.update(
                {
                    "mode": result["retrieval"]["mode"],
                    "top_docs": hit_ids[:top_k],
                    "answer": answer,
                    "used_llm": result["used_llm"],
                    "keyword_hit": _keyword_hit(answer, keywords) if expected_behavior != "no_answer" else None,
                    "retrieval_ok": retrieval_ok,
                    "invalid_citations": result["invalid_citations"],
                    "uncited_refs": result["uncited_refs"],
                    "latency_ms": result["latency_ms"],
                    "passed": passed,
                }
            )
        rows.append(row)

    answerable = [row for row in rows if row["expected"]]
    out_of_domain = [row for row in rows if not row["expected"] and any(
        item["id"] == row["id"] and item.get("expected_behavior") == "no_answer"
        for item in items
    )]
    summary = {
        "mode": "with_llm" if with_llm else "retrieval_only",
        "total": len(rows),
        "passed": sum(1 for row in rows if row["passed"]),
        "answerable_total": len(answerable),
        "answerable_hit_at_k": sum(1 for row in answerable if row["passed"]),
        "out_of_domain_total": len(out_of_domain),
        "out_of_domain_correct": sum(1 for row in out_of_domain if row["passed"]),
        "top_k": top_k,
        "rows": rows,
    }
    return summary


def _print_report(summary: dict) -> None:
    print(f"模式：{summary['mode']}；Top-K = {summary['top_k']}")
    for row in summary["rows"]:
        mark = "PASS" if row["passed"] else "FAIL"
        top = ", ".join(row.get("top_docs") or []) or "（无命中）"
        extra = ""
        if "rank" in row and row["rank"] is not None:
            extra = f"；期望文档排名 {row['rank']}"
        if row.get("answer") is not None:
            extra += f"；关键词命中={row.get('keyword_hit')}；耗时 {row.get('latency_ms')} ms"
            if row.get("invalid_citations"):
                extra += f"；非法引用 {row['invalid_citations']}"
        print(f"[{mark}] {row['id']} {row['query'][:38]}…")
        print(f"       命中：{top}{extra}")
        if row.get("answer") is not None:
            print(f"       回答：{row['answer'][:160].replace(chr(10), ' ')}")
    print(
        f"汇总：通过 {summary['passed']}/{summary['total']}；"
        f"知识库内题命中 {summary['answerable_hit_at_k']}/{summary['answerable_total']}；"
        f"知识库外题正确拒答/无命中 {summary['out_of_domain_correct']}/{summary['out_of_domain_total']}"
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="10 题冒烟测试（默认仅检索，不调用大模型）")
    parser.add_argument("--questions", default=str(DEFAULT_QUESTIONS), help="题目 JSON 路径")
    parser.add_argument("--db", default=None, help="SQLite 路径；默认 SIRNA_DB_PATH 或 system_logs.db")
    parser.add_argument("--top-k", type=int, default=5, help="Top-K（默认 5）")
    parser.add_argument("--bm25-only", action="store_true", help="只做 FTS5 关键词检索，不查向量库")
    parser.add_argument("--with-llm", action="store_true", help="调用 DeepSeek 生成回答并检查引用")
    parser.add_argument("--chroma-dir", default=None, help="向量库目录")
    parser.add_argument("--log", action="store_true", help="--with-llm 时把问答写入 chat_logs")
    parser.add_argument("--out", default=None, help="把结果 JSON 写入指定文件（可选）")
    args = parser.parse_args(argv)

    summary = run_smoke(
        questions_path=Path(args.questions),
        db_path=args.db,
        top_k=args.top_k,
        use_vector=not args.bm25_only,
        with_llm=args.with_llm,
        chroma_dir=args.chroma_dir,
        log=args.log,
    )
    _print_report(summary)
    if args.out:
        Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"结果已写入：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
