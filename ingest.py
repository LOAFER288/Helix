#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 `data/` 下的 Markdown 文档切块并写入 SQLite FTS5 全文索引（增量、幂等）。

用法（仓库根目录）：
    python ingest.py [--db PATH] [--data-dir PATH] [--max-tokens 500]
                     [--overlap-tokens 70] [--rebuild] [--batch-id ID]
                     [--vectors | --no-vectors] [--chroma-dir PATH]

流程：
1. 调用 `database.init_database()` 确保 8 张表（含 `chunks_fts`）存在；
2. 扫描 `data/literature/*.md` 与 `data/regulatory/*.md`，解析 YAML front matter
   取 doc_id、title、source_type，正文计算 SHA-256 作为 content_hash；
3. 与 `ingest_log` 中每篇文档最近一次的入库记录比对：
   - 首次出现（或上次被删除）→ 写入片段，动作记为 `insert`；
   - 内容哈希变化或索引里查不到该文档的片段 → 先删旧片段再写新片段，记为 `update`；
   - 内容哈希不变且索引里有片段 → 跳过，不产生新日志；
   - 仅在所有来源均扫描成功时，清理确实不存在的文档；扫描有误时暂停删除并拒绝重建；
   - 加 `--rebuild` → 清空 chunks_fts 后全部重写，动作记为 `rebuild`。
4. 每个片段的索引文本格式为“标题 + Section 行 + 正文”（见 rag/chunking.py），
   写入 `chunks_fts(doc_id, chunk_id, text)`；每个发生变化的文档在 `ingest_log`
   里记一行（batch_id、doc_id、content_hash、action、chunks）。

向量索引（ChromaDB + DashScope Embedding）：
- 命令行默认“自动”：配置了 `DASHSCOPE_API_KEY` 就在写完 FTS5 后调用
  `rag.vector_sync.sync_vector_index()` 增量同步向量；没配密钥则跳过并打印
  “向量索引：未启用”，不影响 FTS5 入库；
- `--vectors` 强制同步（缺密钥或接口失败时退出码 1），`--no-vectors` 强制跳过；
- `ingest_documents()` 函数本身只负责 FTS5，向量同步在 `main()` 里单独调用，
  便于测试时把两件事分开验证。
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import database  # noqa: E402
from rag.chunking import (  # noqa: E402
    DEFAULT_MAX_TOKENS,
    DEFAULT_OVERLAP_TOKENS,
    build_index_text,
    chunk_document,
    split_sections,
)
from scripts.load_data import parse_front_matter  # noqa: E402

SOURCE_DIRS = ("literature", "regulatory")


@dataclass
class SourceDoc:
    """一篇待索引的文档。"""

    path: Path
    doc_id: str
    title: str
    source_type: str
    body: str
    content_hash: str


def _to_text(value: Any) -> str:
    if value is None:
        return ""
    return value.strip() if isinstance(value, str) else str(value).strip()


class IncompleteScanError(RuntimeError):
    """数据不完整时阻止破坏性重建。"""


def collect_documents(data_dir: Path, *, rebuild: bool = False) -> tuple[list[SourceDoc], list[str]]:
    """扫描 data_dir 下的 literature/ 与 regulatory/，返回 (文档列表, 跳过原因列表)。

    - 读取失败、YAML 非法的文件会被跳过并记录原因（打印在 stderr），不阻断其他文件；
    - doc_id 缺失时退回文件名主干（与 scripts/load_data.py 的兜底一致）；
    - 缺目录、文件无法读取、无有效正文时，调用方须暂停清理；重建直接报错；
    - 结果按 doc_id 排序，保证每次运行顺序稳定。
    """
    docs: list[SourceDoc] = []
    skipped: list[str] = []
    for subdir in SOURCE_DIRS:
        directory = data_dir / subdir
        try:
            # glob 可能隐藏目录读取错误，不能据此认定原文件全被删除。
            paths = sorted(p for p in directory.iterdir() if p.suffix.lower() == ".md")
        except OSError as exc:
            message = f"无法扫描目录：{directory}（{exc}）"
            skipped.append(message)
            print(f"警告：{message}", file=sys.stderr)
            continue
        for path in paths:
            try:
                raw_text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                message = f"读取失败：{path}（{exc}）"
                skipped.append(message)
                print(f"警告：{message}", file=sys.stderr)
                continue
            try:
                lines = raw_text.splitlines()
                if lines and lines[0].strip() == "---" and not any(line.strip() == "---" for line in lines[1:]):
                    raise ValueError("文件头缺少结束标记 ---")
                meta, body = parse_front_matter(raw_text)
            except Exception as exc:  # yaml.YAMLError 等
                message = f"front matter 解析失败：{path}（{exc}）"
                skipped.append(message)
                print(f"警告：{message}", file=sys.stderr)
                continue
            body = body.strip()
            if not split_sections(body):
                message = f"正文为空：{path}"
                skipped.append(message)
                print(f"警告：{message}", file=sys.stderr)
                continue
            doc_id = _to_text(meta.get("doc_id")) or path.stem
            title = _to_text(meta.get("title")) or doc_id
            source_type = _to_text(meta.get("source_type")) or (
                "literature" if subdir == "literature" else "label"
            )
            content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
            docs.append(
                SourceDoc(
                    path=path,
                    doc_id=doc_id,
                    title=title,
                    source_type=source_type,
                    body=body,
                    content_hash=content_hash,
                )
            )
    if skipped:
        if rebuild:
            raise IncompleteScanError("来源扫描不完整，已取消重建，请修复上述问题后重试。")
        print("警告：来源扫描不完整，本次仅处理有效文档，暂停清理已消失的文档。", file=sys.stderr)
    docs.sort(key=lambda d: (d.doc_id, str(d.path)))
    return docs, skipped


def _latest_indexed_state(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """返回每篇文档最近一次入库记录：doc_id -> (content_hash, action)。"""
    rows = conn.execute(
        """
        SELECT i.doc_id AS doc_id, i.content_hash AS content_hash, i.action AS action
        FROM ingest_log i
        JOIN (SELECT doc_id, MAX(id) AS max_id FROM ingest_log GROUP BY doc_id) m
          ON i.id = m.max_id
        """
    ).fetchall()
    return {row["doc_id"]: (row["content_hash"] or "", row["action"] or "") for row in rows}


def _chunk_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """返回当前 chunks_fts 中每篇文档的片段数。"""
    rows = conn.execute("SELECT doc_id, COUNT(*) AS n FROM chunks_fts GROUP BY doc_id").fetchall()
    return {row["doc_id"]: int(row["n"]) for row in rows}


def ingest_documents(
    db_path: Optional[str] = None,
    data_dir: Optional[str] = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
    rebuild: bool = False,
    batch_id: Optional[str] = None,
) -> dict:
    """增量切块并写入 FTS5 索引，返回统计字典（所有计数来自本次实际执行）。

    参数：
        db_path: SQLite 路径；None 时遵循 database.py 默认规则。
        data_dir: 数据目录；None 时用仓库根目录下 data。
        max_tokens / overlap_tokens: 透传给 rag.chunking.chunk_document。
        rebuild: True 时清空 chunks_fts 全部重写。
        batch_id: 本次入库批次号；None 时按 UTC 时间生成 `batch-YYYYMMDD-HHMMSS`。
    返回统计键：db_path、data_dir、batch_id、docs_found、skipped_files、
        inserted_docs、updated_docs、rebuilt_docs、unchanged_docs、deleted_docs、
        chunks_added、chunks_removed、chunks_total、docs_indexed、
        token_stats（本次新写片段的估算 token 的 min/median/p90/max）、
        elapsed_seconds、vector_enabled（当前恒为 False）。
    """
    started = time.time()
    data_root = (
        Path(data_dir) if data_dir is not None and str(data_dir) != "" else REPO_ROOT / "data"
    )
    db_file = database.resolve_db_path(db_path)
    if batch_id is None or not str(batch_id).strip():
        batch_id = "batch-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")

    database.init_database(db_path)
    docs, skipped = collect_documents(data_root, rebuild=rebuild)

    conn = database.connect(db_path)
    try:
        indexed = _latest_indexed_state(conn)
        counts = _chunk_counts(conn)

        inserted = updated = rebuilt = unchanged = deleted = 0
        chunks_added = chunks_removed = 0
        new_chunk_tokens: list[int] = []

        if rebuild:
            before = sum(counts.values())
            conn.execute("DELETE FROM chunks_fts")
            chunks_removed += before
            counts = {}

        current_ids = {doc.doc_id for doc in docs}
        for doc in docs:
            previous_hash, previous_action = indexed.get(doc.doc_id, ("", ""))
            existing_chunks = counts.get(doc.doc_id, 0)

            if (
                not rebuild
                and previous_action
                and previous_action != "delete"
                and previous_hash == doc.content_hash
                and existing_chunks > 0
            ):
                unchanged += 1
                continue

            if rebuild:
                action = "rebuild"
                rebuilt += 1
            elif not previous_action or previous_action == "delete":
                action = "insert"
                inserted += 1
            else:
                action = "update"
                updated += 1

            if existing_chunks:
                conn.execute("DELETE FROM chunks_fts WHERE doc_id = ?", (doc.doc_id,))
                chunks_removed += existing_chunks

            chunks = chunk_document(
                doc.doc_id,
                doc.body,
                max_tokens=max_tokens,
                overlap_tokens=overlap_tokens,
            )
            for chunk in chunks:
                conn.execute(
                    "INSERT INTO chunks_fts(doc_id, chunk_id, text) VALUES (?, ?, ?)",
                    (
                        doc.doc_id,
                        chunk.chunk_id,
                        build_index_text(doc.title, chunk.section, chunk.text),
                    ),
                )
                new_chunk_tokens.append(chunk.tokens)
            chunks_added += len(chunks)
            conn.execute(
                """
                INSERT INTO ingest_log(batch_id, doc_id, content_hash, action, chunks)
                VALUES (?, ?, ?, ?, ?)
                """,
                (batch_id, doc.doc_id, doc.content_hash, action, len(chunks)),
            )

        # 文件读坏时可能连 doc_id 也拿不到，等完整扫描后再清理。
        for doc_id, (old_hash, old_action) in sorted(indexed.items()):
            if skipped or doc_id in current_ids or old_action == "delete":
                continue
            removed_here = counts.get(doc_id, 0)
            if removed_here:
                conn.execute("DELETE FROM chunks_fts WHERE doc_id = ?", (doc_id,))
                chunks_removed += removed_here
            conn.execute(
                """
                INSERT INTO ingest_log(batch_id, doc_id, content_hash, action, chunks)
                VALUES (?, ?, ?, ?, ?)
                """,
                (batch_id, doc_id, old_hash, "delete", 0),
            )
            deleted += 1

        conn.commit()
        chunks_total = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        docs_indexed = conn.execute(
            "SELECT COUNT(DISTINCT doc_id) FROM chunks_fts"
        ).fetchone()[0]
    finally:
        conn.close()

    token_stats: dict[str, Optional[float]] = {
        "count": len(new_chunk_tokens),
        "min": None,
        "median": None,
        "p90": None,
        "max": None,
    }
    if new_chunk_tokens:
        ordered = sorted(new_chunk_tokens)
        n = len(ordered)
        token_stats.update(
            {
                "min": ordered[0],
                "median": ordered[n // 2],
                "p90": ordered[min(n - 1, int(n * 0.9))],
                "max": ordered[-1],
            }
        )

    return {
        "db_path": db_file,
        "data_dir": str(data_root.resolve()),
        "batch_id": batch_id,
        "max_tokens": max_tokens,
        "overlap_tokens": overlap_tokens,
        "docs_found": len(docs),
        "skipped_files": len(skipped),
        "inserted_docs": inserted,
        "updated_docs": updated,
        "rebuilt_docs": rebuilt,
        "unchanged_docs": unchanged,
        "deleted_docs": deleted,
        "chunks_added": chunks_added,
        "chunks_removed": chunks_removed,
        "chunks_total": int(chunks_total),
        "docs_indexed": int(docs_indexed),
        "token_stats": token_stats,
        "elapsed_seconds": round(time.time() - started, 2),
        "vector_enabled": False,
    }


def _format_summary(summary: dict) -> list[str]:
    tokens = summary["token_stats"]
    lines = [
        f"数据库：{summary['db_path']}",
        f"数据目录：{summary['data_dir']}",
        f"批次号：{summary['batch_id']}",
        (
            f"扫描文档 {summary['docs_found']} 篇（扫描异常 {summary['skipped_files']} 项）："
            f"新增 {summary['inserted_docs']}、更新 {summary['updated_docs']}、"
            f"重写 {summary['rebuilt_docs']}、未变 {summary['unchanged_docs']}、"
            f"删除 {summary['deleted_docs']}"
        ),
        (
            f"片段变化：新增 {summary['chunks_added']} 块、删除 {summary['chunks_removed']} 块；"
            f"索引现有 {summary['chunks_total']} 块，覆盖 {summary['docs_indexed']} 篇文档"
        ),
    ]
    if tokens["count"]:
        lines.append(
            f"本次新片段估算 token 数：最少 {tokens['min']}、中位 {tokens['median']}、"
            f"90 分位 {tokens['p90']}、最多 {tokens['max']}（共 {tokens['count']} 块）"
        )
    lines.append(f"耗时：{summary['elapsed_seconds']} 秒")
    return lines


def _format_vector_summary(summary: dict) -> list[str]:
    return [
        (
            f"向量索引：已同步（模型 {summary['embed_model']}，集合 {summary['collection']}）；"
            f"文档 {summary['docs_found']} 篇中写入 {summary['docs_embedded']}、未变 {summary['docs_unchanged']}、"
            f"删除 {summary['docs_removed']}；本次写入 {summary['chunks_embedded']} 块、"
            f"替换或删除 {summary['chunks_removed']} 块；集合现有 {summary['vectors_total']} 条向量"
        ),
        f"向量同步耗时：{summary['elapsed_seconds']} 秒",
    ]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="把 data/ 下的 Markdown 文档切块并写入 SQLite FTS5 全文索引（支持增量更新）。"
    )
    parser.add_argument("--db", default=None, help="数据库路径；默认 SIRNA_DB_PATH 或 system_logs.db")
    parser.add_argument("--data-dir", default=None, help="数据目录；默认仓库根目录下 data")
    parser.add_argument(
        "--max-tokens", type=int, default=DEFAULT_MAX_TOKENS, help="片段估算 token 上限（默认 500）"
    )
    parser.add_argument(
        "--overlap-tokens", type=int, default=DEFAULT_OVERLAP_TOKENS, help="相邻片段重叠 token 数（默认 70）"
    )
    parser.add_argument("--rebuild", action="store_true", help="全部重建索引，来源扫描不完整时取消")
    parser.add_argument("--batch-id", default=None, help="本次入库批次号；默认按当前 UTC 时间生成")
    parser.add_argument(
        "--vectors",
        dest="vectors",
        action="store_true",
        default=None,
        help="强制同步向量索引（缺 DASHSCOPE_API_KEY 或接口失败时退出码 1）",
    )
    parser.add_argument(
        "--no-vectors",
        dest="vectors",
        action="store_false",
        help="跳过向量索引，只更新 SQLite FTS5",
    )
    parser.add_argument("--chroma-dir", default=None, help="向量库目录；默认 SIRNA_CHROMA_DIR 或 chroma_db/")
    parser.set_defaults(vectors=None)
    args = parser.parse_args(argv)

    try:
        summary = ingest_documents(
            db_path=args.db,
            data_dir=args.data_dir,
            max_tokens=args.max_tokens,
            overlap_tokens=args.overlap_tokens,
            rebuild=args.rebuild,
            batch_id=args.batch_id,
        )
    except IncompleteScanError as exc:
        print(exc, file=sys.stderr)
        return 1
    status = 1 if summary["skipped_files"] else 0
    for line in _format_summary(summary):
        print(line)

    # 向量同步：显式 --no-vectors 跳过；显式 --vectors 必须成功；默认有密钥才做
    if args.vectors is False:
        print("向量索引：未启用（按 --no-vectors 跳过，仅写入 SQLite FTS5 关键词索引）")
        return status
    from rag.env import get_env  # 局部导入，未安装 python-dotenv 时也能走退化解析

    if args.vectors is None and not get_env("DASHSCOPE_API_KEY"):
        print("向量索引：未启用（未配置 DASHSCOPE_API_KEY，仅写入 SQLite FTS5 关键词索引）")
        return status

    try:
        from rag.vector_sync import sync_vector_index

        vector_summary = sync_vector_index(
            db_path=args.db,
            data_dir=args.data_dir,
            chroma_dir=args.chroma_dir,
            rebuild=args.rebuild,
            max_tokens=args.max_tokens,
            overlap_tokens=args.overlap_tokens,
        )
    except Exception as exc:  # 密钥缺失、接口失败、向量库异常：如实报错并返回非零
        print(f"向量索引：同步失败（{type(exc).__name__}: {exc}）", file=sys.stderr)
        return 1
    for line in _format_vector_summary(vector_summary):
        print(line)
    return 1 if vector_summary["skipped_files"] else status


if __name__ == "__main__":
    raise SystemExit(main())
