#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对照实验：分块大小、中文术语查询扩展，以及（额度可用时）混合 RRF 检索。

用法（仓库根目录）：
    python evaluation/ablation.py
    python evaluation/ablation.py --out evaluation/ablation_results.csv
    python evaluation/ablation.py --with-vectors   # 需 DashScope 可用，403 时自动跳过该组

考核对象：题库里带预期文献的 35 道题（20 道文献题 + 15 道混合题），只考文献检索，
不查 SQL、不调大模型，所以离线可复现。指标与 evaluation/eval.py 一致：Hit@5
（前 5 个片段包含任一预期文献的比例），另附 Hit@10 与 MRR@10 便于区分差异。

每组实验都在临时目录新建数据库并装载同一份仓库数据，不读写本地 system_logs.db。
分块对照统一把重叠设为块上限的约 14%（与默认 500/70 的比例一致），避免重叠比例
随块大小漂移；查询扩展对照使用默认的 500/70 分块；混合检索对照使用默认分块与
仓库里已建好的 chroma_db 向量库，只在该组实际跑通时写入结果。
"""

from __future__ import annotations

import argparse
import csv
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.eval import questions  # noqa: E402
from ingest import ingest_documents  # noqa: E402
from rag.chunking import DEFAULT_MAX_TOKENS, DEFAULT_OVERLAP_TOKENS  # noqa: E402
from rag.embed import create_embedder  # noqa: E402
from rag.retrieve import hybrid_search, search_fts  # noqa: E402
from rag.vector_store import collection_count, default_chroma_dir, open_collection, vector_search  # noqa: E402
from scripts.load_data import load_all  # noqa: E402

# (max_tokens, overlap_tokens)：重叠取块上限的约 14%，与默认 500/70 同比例
CHUNK_CONFIGS: tuple[tuple[int, int], ...] = (
    (256, 36),
    (384, 54),
    (500, 70),
    (768, 108),
    (1024, 143),
)
EVAL_TOP_K = 10
HYBRID_POOL = 30
FIELDS = (
    "arm",
    "setting",
    "questions",
    "chunks",
    "chunk_tokens_median",
    "chunk_tokens_max",
    "hit5",
    "hit10",
    "mrr10",
    "note",
)


def literature_questions() -> list[dict]:
    """题库中带预期文献的题目（文献题 + 混合题），保持原顺序。"""
    return [item for item in questions() if item.get("expected_doc_ids")]


def build_temp_db(temp: str, data_dir: Path, max_tokens: int, overlap_tokens: int) -> tuple[str, dict]:
    """在临时目录建库、装载仓库数据并按指定块大小重建全文索引。"""
    path = str(Path(temp) / f"ablation_{max_tokens}_{overlap_tokens}.db")
    loaded = load_all(data_dir, path)
    if any(loaded[key] for key in ("trials_skipped", "pipeline_skipped", "documents_skipped")):
        raise ValueError("数据装载不完整，已停止对照实验。")
    summary = ingest_documents(
        db_path=path,
        data_dir=str(data_dir),
        max_tokens=max_tokens,
        overlap_tokens=overlap_tokens,
        rebuild=True,
    )
    return path, summary


def summarize(items: list[dict], ranked_doc_ids: list[list[str]]) -> dict:
    """按排名列表计算 Hit@5、Hit@10 与 MRR@10。"""
    if len(items) != len(ranked_doc_ids) or not items:
        raise ValueError("题目与检索结果数量不一致或题目为空")
    hit5 = hit10 = 0
    reciprocal = 0.0
    for item, doc_ids in zip(items, ranked_doc_ids):
        expected = set(item["expected_doc_ids"])
        if any(doc in expected for doc in doc_ids[:5]):
            hit5 += 1
        if any(doc in expected for doc in doc_ids[:10]):
            hit10 += 1
        rank = next((i for i, doc in enumerate(doc_ids[:10], start=1) if doc in expected), None)
        if rank is not None:
            reciprocal += 1.0 / rank
    n = len(items)
    return {
        "questions": n,
        "hit5": hit5,
        "hit10": hit10,
        "mrr10": round(reciprocal / n, 3),
    }


def evaluate_bm25(db_path: str, items: list[dict], use_glossary: bool) -> dict:
    ranked = [
        [
            hit["doc_id"]
            for hit in search_fts(db_path, item["query"], top_k=EVAL_TOP_K, use_glossary=use_glossary)
        ]
        for item in items
    ]
    return summarize(items, ranked)


def evaluate_vectors(db_path: str, items: list[dict], embedder) -> tuple[dict, dict]:
    """纯向量和混合 RRF 两组；向量候选池为 HYBRID_POOL，结果截到前 10 计分。"""
    vector_ranked: list[list[str]] = []
    hybrid_ranked: list[list[str]] = []
    for item in items:
        query = item["query"]
        vector_hits = vector_search(query, top_k=HYBRID_POOL, embedder=embedder)
        vector_ranked.append([hit["doc_id"] for hit in vector_hits])
        merged = hybrid_search(db_path, query, top_k=EVAL_TOP_K, vector_hits=vector_hits, candidate_k=HYBRID_POOL)
        hybrid_ranked.append([hit["doc_id"] for hit in merged])
    return summarize(items, vector_ranked), summarize(items, hybrid_ranked)


def run(with_vectors: bool = False) -> list[dict]:
    items = literature_questions()
    data_dir = ROOT / "data"
    rows: list[dict] = []

    with tempfile.TemporaryDirectory() as temp:
        default_db = ""
        default_summary: dict = {}
        for max_tokens, overlap_tokens in CHUNK_CONFIGS:
            db_path, summary = build_temp_db(temp, data_dir, max_tokens, overlap_tokens)
            stats = evaluate_bm25(db_path, items, use_glossary=True)
            token_stats = summary.get("token_stats") or {}
            rows.append(
                {
                    "arm": "分块大小",
                    "setting": f"max_tokens={max_tokens}, overlap={overlap_tokens}",
                    "questions": stats["questions"],
                    "chunks": summary.get("chunks_total"),
                    "chunk_tokens_median": token_stats.get("median"),
                    "chunk_tokens_max": token_stats.get("max"),
                    "hit5": stats["hit5"],
                    "hit10": stats["hit10"],
                    "mrr10": stats["mrr10"],
                    "note": "默认配置" if (max_tokens, overlap_tokens) == (DEFAULT_MAX_TOKENS, DEFAULT_OVERLAP_TOKENS) else "",
                }
            )
            if (max_tokens, overlap_tokens) == (DEFAULT_MAX_TOKENS, DEFAULT_OVERLAP_TOKENS):
                default_db, default_summary = db_path, summary

        if not default_db:
            default_db, default_summary = build_temp_db(temp, data_dir, DEFAULT_MAX_TOKENS, DEFAULT_OVERLAP_TOKENS)

        for use_glossary, setting in (
            (True, "启用领域词表（线上默认）"),
            (False, "关闭领域词表（仅问句里的英文词）"),
        ):
            stats = evaluate_bm25(default_db, items, use_glossary=use_glossary)
            rows.append(
                {
                    "arm": "查询扩展",
                    "setting": setting,
                    "questions": stats["questions"],
                    "chunks": default_summary.get("chunks_total"),
                    "chunk_tokens_median": (default_summary.get("token_stats") or {}).get("median"),
                    "chunk_tokens_max": (default_summary.get("token_stats") or {}).get("max"),
                    "hit5": stats["hit5"],
                    "hit10": stats["hit10"],
                    "mrr10": stats["mrr10"],
                    "note": "",
                }
            )

        if with_vectors:
            skip_note = ""
            try:
                embedder = create_embedder()
                chroma_dir = default_chroma_dir()
                if not Path(chroma_dir).exists():
                    raise FileNotFoundError(f"向量库目录不存在：{chroma_dir}")
                count = collection_count(open_collection(path=str(chroma_dir), create=False))
                if count == 0:
                    raise ValueError("向量集合为空，请先运行 ingest.py --vectors")
                embedder.embed_query("测试")
                vector_stats, hybrid_stats = evaluate_vectors(default_db, items, embedder)
            except Exception as exc:  # 额度用尽、缺密钥、无向量库等：如实记录未运行原因
                skip_note = f"未运行：{type(exc).__name__}: {exc}"[:300]
            if skip_note:
                print(f"[跳过] 混合检索对照组（{skip_note}）")
                rows.append(
                    {
                        "arm": "混合检索",
                        "setting": "纯向量 / BM25+向量 RRF",
                        "questions": len(items),
                        "chunks": default_summary.get("chunks_total"),
                        "chunk_tokens_median": None,
                        "chunk_tokens_max": None,
                        "hit5": None,
                        "hit10": None,
                        "mrr10": None,
                        "note": skip_note,
                    }
                )
            else:
                for setting, stats in (
                    ("仅向量（text-embedding-v3）", vector_stats),
                    ("BM25 + 向量 RRF 混合", hybrid_stats),
                ):
                    rows.append(
                        {
                            "arm": "混合检索",
                            "setting": setting,
                            "questions": stats["questions"],
                            "chunks": default_summary.get("chunks_total"),
                            "chunk_tokens_median": (default_summary.get("token_stats") or {}).get("median"),
                            "chunk_tokens_max": (default_summary.get("token_stats") or {}).get("max"),
                            "hit5": stats["hit5"],
                            "hit10": stats["hit10"],
                            "mrr10": stats["mrr10"],
                            "note": "仓库 chroma_db（553 条向量）",
                        }
                    )
    return rows


def format_table(rows: list[dict]) -> str:
    headers = ("组别", "设置", "片段数", "Hit@5", "Hit@10", "MRR@10", "说明")
    table = [headers]
    for row in rows:
        table.append(
            (
                str(row["arm"]),
                str(row["setting"]),
                "" if row["chunks"] is None else str(row["chunks"]),
                "—" if row["hit5"] is None else f"{row['hit5']}/{row['questions']}",
                "—" if row["hit10"] is None else f"{row['hit10']}/{row['questions']}",
                "—" if row["mrr10"] is None else f"{row['mrr10']:.3f}",
                str(row["note"]),
            )
        )
    widths = [max(len(line[i]) for line in table) for i in range(len(headers))]
    lines = ["  ".join(cell.ljust(widths[i]) for i, cell in enumerate(line)) for line in table]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--with-vectors", action="store_true", help="同时运行纯向量与混合 RRF 对照组（需要 DashScope 可用）")
    parser.add_argument("--out", type=Path, help="汇总 CSV 输出位置（不填只打印）")
    args = parser.parse_args(argv)
    rows = run(with_vectors=args.with_vectors)
    print(format_table(rows))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(FIELDS), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        print(f"\n已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
