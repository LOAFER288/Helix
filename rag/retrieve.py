#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""混合检索：SQLite FTS5 关键词召回（BM25）+ 中文查询词扩展 + RRF 融合。

为什么需要中文查询改写：
- 目前知识库语料主要是英文（PubMed 摘要、FDA 说明书），而提问大概率是中文；
- SQLite FTS5 的 `porter unicode61` 分词器不会把“脱靶”“递送”对应到
  `off-target` / `delivery`，直接用中文查几乎必然 0 命中；
- 当前阶段还没有接入 LLM 改写（需要 DEEPSEEK_API_KEY），先用一份人工整理的
  领域词表 `DOMAIN_GLOSSARY` 做确定性扩展：识别问句中的中文术语，加上对应
  英文词，同时保留问句里已有的英文词（如 GalNAc、PCSK9、siRNA）。
  接入 LLM 后可在其前面增加“LLM 生成英文检索式”一层，本函数仍可作为兜底。

向量召回接口：
- `hybrid_search(..., vector_hits=...)` 接受外部传入的向量命中列表（每项至少含
  `chunk_id`），与 BM25 结果用倒数排名融合（RRF，`1/(k+rank)`）合并；
- ChromaDB 向量检索在接入 DashScope Embedding 后作为 `vector_hits` 传入；
  不传时退化为纯 BM25 检索。
"""

from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path
from typing import Iterable, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import database  # noqa: E402
from rag.chunking import parse_index_text  # noqa: E402

DEFAULT_RRF_K = 60
MAX_QUERY_TERMS = 32

# ---------------------------------------------------------------------------
# 中文术语 → 英文检索词（人工整理的领域词表）
# 键为小写中文（或中英混写）子串，命中问句即加入对应英文词。
# ---------------------------------------------------------------------------

DOMAIN_GLOSSARY: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("小干扰rna", "小核酸", "小干扰"), ("siRNA", "small interfering RNA")),
    (("化学修饰", "化学改性", "修饰"), ("chemical modification", "chemically modified", "modification")),
    (("2'-o-甲基", "2'-ome", "2'-o-me", "2'-甲基"), ("2'-O-methyl", "O-methyl")),
    (("2'-氟", "2'-f"), ("2'-fluoro", "fluoro")),
    (("硫代磷酸酯", "硫代磷酸", "硫代骨架", "ps骨架"), ("phosphorothioate", "phosphorothioate backbone")),
    (("递送效率", "递送系统", "递送", "输送"), ("delivery", "deliver")),
    (("脂质纳米颗粒", "脂质纳米粒", "lnp"), ("lipid nanoparticle", "LNP")),
    (("乙酰半乳糖胺", "galnac"), ("GalNAc", "N-acetylgalactosamine")),
    (("肝靶向", "肝脏", "肝细胞"), ("liver", "hepatic", "hepatocyte")),
    (("免疫原性", "免疫反应", "先天免疫", "免疫刺激"), ("immunogenicity", "immune response", "innate immune")),
    (("肝毒性", "毒性", "毒副作用"), ("toxicity", "hepatotoxicity")),
    (("药代动力学", "pk"), ("pharmacokinetics", "pharmacokinetic")),
    (("药效学", "pd"), ("pharmacodynamics",)),
    (("血浆稳定性", "稳定性"), ("stability", "plasma")),
    (("抑制率", "敲低效率", "沉默效率", "敲降效率"), ("inhibition", "knockdown", "silencing")),
    (("基因沉默", "沉默", "敲低", "敲降"), ("silencing", "knockdown")),
    (("序列设计", "序列"), ("sequence", "design")),
    (("反义链", "正义链"), ("antisense", "sense")),
    (("临床试验", "临床研究", "临床进展"), ("clinical trial", "clinical", "phase")),
    (("适应症", "适应证"), ("indication", "indications")),
    (("用法用量", "剂量", "给药"), ("dose", "dosage", "administration")),
    (("获批", "批准", "上市"), ("approved", "approval", "FDA")),
    (("终止", "停止", "撤回"), ("terminated", "withdrawn", "stopped")),
    (("不良反应", "副作用"), ("adverse", "reaction")),
    (("疗效", "有效性", "功效"), ("efficacy", "therapeutic")),
    (("专利",), ("patent",)),
    (("靶基因", "靶点", "靶标", "靶向"), ("target", "targeting")),
    (("细胞系",), ("cell line",)),
    (("体外",), ("in vitro",)),
    (("体内",), ("in vivo",)),
    (("综述",), ("review",)),
    (("作用机制", "机制", "原理"), ("mechanism",)),
    (("内体逃逸",), ("endosomal escape",)),
    (("半衰期",), ("half-life",)),
    (("rna干扰", "rnai"), ("RNAi", "RNA interference")),
    (("信使rna", "mrna"), ("mRNA",)),
    (("高胆固醇", "高脂血症", "低密度脂蛋白", "ldl"), ("hypercholesterolemia", "LDL", "cholesterol")),
    (("转甲状腺素蛋白", "attr", "淀粉样变"), ("transthyretin", "amyloidosis", "ATTR")),
    (("卟啉病",), ("porphyria",)),
    (("高草酸尿症",), ("hyperoxaluria",)),
    (("高血压",), ("hypertension",)),
    (("脱靶效应", "脱靶"), ("off-target", "off target")),
    (("脱靶预测", "预测"), ("prediction", "predict")),
    (("种子区", "种子序列", "seed区"), ("seed region", "seed sequence")),
    (("固相合成", "化学合成", "合成"), ("synthesis", "synthesized")),
    (("免疫",), ("immune",)),
    (("心血管",), ("cardiovascular",)),
    (("中枢神经系统", "cns"), ("central nervous system", "CNS")),
    (("眼科",), ("ocular",)),
    (("肺部", "肺"), ("lung", "pulmonary")),
    (("肿瘤", "癌症"), ("cancer", "tumor", "oncology")),
    (("说明书",), ("label", "prescribing information")),
    (("禁忌",), ("contraindication",)),
    (("警告", "警示"), ("warning",)),
    (("儿童", "儿科"), ("pediatric",)),
    (("老年",), ("geriatric",)),
    (("肝功能",), ("hepatic impairment",)),
    (("肾功能",), ("renal impairment",)),
    (("妊娠",), ("pregnancy",)),
    (("药物",), ("drug",)),
    (("治疗",), ("treatment", "therapy")),
    (("基因",), ("gene",)),
)

# 展平后按词条长度降序排列，供“最长匹配优先”使用
_GLOSSARY_FLAT: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    sorted(
        ((key, expansions) for keys, expansions in DOMAIN_GLOSSARY for key in keys),
        key=lambda item: (-len(item[0]), item[0]),
    )
)

_EN_STOPWORDS = frozenset(
    """
    a an the of in on at to for from by with and or not is are was were be been being
    do does did done have has had can could should would will shall may might must
    what which who whom whose when where why how that this these those it its their
    there here than then so such as if else about into over under between among
    vs versus via per also more most less least very much many any all each both
    please tell show give list explain describe compare difference between
    """.split()
)

_ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\-]*")
_QUOTES_RE = re.compile(r"[\u2018\u2019\u02bc\u2032]")  # 弯引号/撇号统一成 '


def _is_ascii_alnum(char: str) -> bool:
    return char.isascii() and char.isalnum()


def _has_boundary(text: str, start: int, end: int, key: str) -> bool:
    """词条边缘是英文/数字时，要求相邻字符不是字母数字，避免 "2'-o-me" 匹配进
    "2'-o-methyl"、"pd" 匹配进普通英文单词这类半截匹配；词条边缘是中文时不限制
    （例如不要求 "GalNAc递送" 之间必须有空格）。"""
    if _is_ascii_alnum(key[0]) and start > 0 and _is_ascii_alnum(text[start - 1]):
        return False
    if _is_ascii_alnum(key[-1]) and end < len(text) and _is_ascii_alnum(text[end]):
        return False
    return True


def _normalize_query(query: str) -> str:
    return _QUOTES_RE.sub("'", query or "").strip()


def expand_query(query: str, use_glossary: bool = True) -> list[str]:
    """把中文/英文混合问句扩展成英文检索词列表（去重、保留首次出现顺序）。

    规则：
    1. 问句中直接出现的 ASCII 词（如 GalNAc、PCSK9、siRNA、2'-O-methyl）保留，
       去掉纯停用词与单字符；
    2. 问句包含词表里的中文术语时，追加对应英文词（多词短语如 GalNAc 等原样保留
       为短语）；
    3. 若问句本身是纯英文，仅做第 1 步；若没有任何可用词返回空列表。

    use_glossary=False 时跳过第 2 步，只保留问句里直接写出的英文/数字词，供
    对照实验比较“有无领域词表扩展”的检索效果；默认 True 为线上行为。
    """
    normalized = _normalize_query(query)
    if not normalized:
        return []

    terms: list[str] = []
    seen: set[str] = set()

    def _add(term: str) -> None:
        clean = term.strip()
        if not clean:
            return
        key = clean.lower()
        if key in seen:
            return
        seen.add(key)
        terms.append(clean)

    # 1) 先按“最长匹配优先”找出命中的中文词条，已命中的字符区间不再被更短的词
    #    重复触发（例如“肝靶向”已命中时，不会再被“靶向”追加 target/targeting）。
    matched_spans: list[tuple[int, int, tuple[str, ...]]] = []
    if use_glossary:
        lowered = normalized.lower()
        for key, expansions in _GLOSSARY_FLAT:
            start = lowered.find(key)
            while start != -1:
                end = start + len(key)
                overlaps = any(start < used_end and used_start < end for used_start, used_end, _ in matched_spans)
                if not overlaps and _has_boundary(lowered, start, end, key):
                    matched_spans.append((start, end, expansions))
                    break
                start = lowered.find(key, start + 1)
        matched_spans.sort(key=lambda item: item[0])

    # 2) 问句里直接出现的 ASCII 词（GalNAc、PCSK9、siRNA 等）原样保留；
    #    已被中文词条覆盖的区间先遮掉，避免把 "2'-O-甲基" 拆出半个 "2'-O"。
    masked_chars = list(normalized)
    for start, end, _ in matched_spans:
        for position in range(start, end):
            masked_chars[position] = " "
    for match in _ASCII_TOKEN_RE.finditer("".join(masked_chars)):
        token = match.group(0).strip("'-")
        if len(token) < 2:
            continue
        if token.lower() in _EN_STOPWORDS:
            continue
        _add(token)

    # 3) 追加中文词条对应的英文检索词
    for _, _, expansions in matched_spans:
        for expansion in expansions:
            _add(expansion)

    # 通用问法本身不能表明研究对象，更不能凭“原理”猜出 RNAi 等领域专有名词。
    if terms == ["mechanism"]:
        return []
    return terms[:MAX_QUERY_TERMS]


def build_fts_query(
    query: str,
    max_terms: int = MAX_QUERY_TERMS,
    use_glossary: bool = True,
) -> str:
    """构造 FTS5 MATCH 表达式：各检索词加双引号后以 OR 连接；无可用词返回空串。

    所有词都当短语处理（引号转义为两个双引号），避免 `-`、`'` 或括号被 FTS5
    当成语法符号导致报错。use_glossary 透传给 `expand_query`。
    """
    terms = expand_query(query, use_glossary=use_glossary)[:max_terms]
    if not terms:
        return ""
    quoted = ['"' + term.replace('"', '""') + '"' for term in terms]
    return " OR ".join(quoted)


def _load_doc_metadata(conn: sqlite3.Connection, doc_ids: Iterable[str]) -> dict[str, dict]:
    unique_ids = list(dict.fromkeys(doc_ids))
    if not unique_ids:
        return {}
    placeholders = ",".join(["?"] * len(unique_ids))
    rows = conn.execute(
        f"""
        SELECT doc_id, title, year, source_type, url, pmid, doi
        FROM documents WHERE doc_id IN ({placeholders})
        """,
        unique_ids,
    ).fetchall()
    return {row["doc_id"]: dict(row) for row in rows}


def _build_hit(
    *,
    rank: int,
    chunk_id: str,
    doc_id: str,
    index_text: str,
    bm25_score: Optional[float],
    metadata: dict[str, dict],
) -> dict:
    parsed_title, parsed_section, _ = parse_index_text(index_text)
    meta = metadata.get(doc_id, {})
    return {
        "rank": rank,
        "chunk_id": chunk_id,
        "doc_id": doc_id,
        "title": (meta.get("title") or parsed_title or doc_id),
        "year": meta.get("year"),
        "source_type": meta.get("source_type") or "",
        "url": meta.get("url") or "",
        "pmid": meta.get("pmid") or "",
        "doi": meta.get("doi") or "",
        "section": parsed_section,
        "text": index_text,
        "bm25": bm25_score,
        "retriever": "bm25",
    }


def search_fts(
    db_path: Optional[str],
    query: str,
    top_k: int = 5,
    max_terms: int = MAX_QUERY_TERMS,
    use_glossary: bool = True,
) -> list[dict]:
    """FTS5 BM25 检索。

    返回列表按相关度排序（bm25() 在 SQLite 中越小越相关），每项为字典：
    rank（1 起）、chunk_id、doc_id、title、year、source_type、url、pmid、doi、
    section、text（写入索引的完整片段文本）、bm25（原始分数，越小越好）、
    retriever="bm25"。问句无法构造检索词或 top_k <= 0 时返回空列表。
    文档元数据优先取 `documents` 表，缺失时从片段文本头部还原。
    use_glossary=False 时不做领域词表扩展（供对照实验使用）。
    """
    if top_k <= 0:
        return []
    match_expr = build_fts_query(query, max_terms=max_terms, use_glossary=use_glossary)
    if not match_expr:
        return []

    conn = database.connect(db_path, readonly=True)
    try:
        rows = conn.execute(
            """
            SELECT chunk_id, doc_id, text, bm25(chunks_fts) AS bm25_score
            FROM chunks_fts
            WHERE chunks_fts MATCH ?
            ORDER BY bm25_score
            LIMIT ?
            """,
            (match_expr, top_k),
        ).fetchall()
        metadata = _load_doc_metadata(conn, (row["doc_id"] for row in rows))
    finally:
        conn.close()

    hits: list[dict] = []
    for position, row in enumerate(rows, start=1):
        hits.append(
            _build_hit(
                rank=position,
                chunk_id=row["chunk_id"],
                doc_id=row["doc_id"],
                index_text=row["text"],
                bm25_score=row["bm25_score"],
                metadata=metadata,
            )
        )
    return hits


def hydrate_chunks(db_path: Optional[str], chunk_ids: Sequence[str]) -> list[dict]:
    """按 chunk_id 列表从库里取回片段文本与文档元数据（保持输入顺序，缺失的跳过）。

    主要供向量检索命中后补齐片段正文与来源字段使用；结果项 retriever 标记为
    "vector"，bm25 为 None。
    """
    ordered_ids = list(dict.fromkeys(chunk_ids))
    if not ordered_ids:
        return []
    placeholders = ",".join(["?"] * len(ordered_ids))
    conn = database.connect(db_path, readonly=True)
    try:
        rows = conn.execute(
            f"SELECT chunk_id, doc_id, text FROM chunks_fts WHERE chunk_id IN ({placeholders})",
            ordered_ids,
        ).fetchall()
        by_chunk = {row["chunk_id"]: row for row in rows}
        metadata = _load_doc_metadata(conn, (row["doc_id"] for row in rows))
    finally:
        conn.close()

    hits: list[dict] = []
    for chunk_id in ordered_ids:
        row = by_chunk.get(chunk_id)
        if row is None:
            continue
        hit = _build_hit(
            rank=len(hits) + 1,
            chunk_id=row["chunk_id"],
            doc_id=row["doc_id"],
            index_text=row["text"],
            bm25_score=None,
            metadata=metadata,
        )
        hit["retriever"] = "vector"
        hits.append(hit)
    return hits


def rrf_fuse(
    ranked_lists: Sequence[Sequence[dict]],
    k: int = DEFAULT_RRF_K,
    top_k: Optional[int] = None,
) -> list[dict]:
    """倒数排名融合（Reciprocal Rank Fusion）。

    对每个列表中的第 r 名（从 1 起）命中贡献 1/(k+r)；同一 chunk_id 在多路出现
    则分数相加。返回按 rrf_score 降序排列的新列表（分数相同按 chunk_id 排序），
    每项保留首次出现时的字段，并更新 rank（最终名次，从 1 起）、rrf_score 与
    retrievers（命中该片段的所有检索器名）。k 必须大于 0。
    """
    if k <= 0:
        raise ValueError("RRF 的 k 必须大于 0")
    merged: dict[str, dict] = {}
    for hits in ranked_lists:
        for position, hit in enumerate(hits, start=1):
            chunk_id = hit.get("chunk_id")
            if not chunk_id:
                continue
            if chunk_id not in merged:
                item = {key: value for key, value in hit.items() if key not in ("rrf_score", "retrievers", "rank")}
                item["rrf_score"] = 0.0
                item["retrievers"] = []
                merged[chunk_id] = item
            target = merged[chunk_id]
            target["rrf_score"] += 1.0 / (k + position)
            retriever = hit.get("retriever")
            if retriever and retriever not in target["retrievers"]:
                target["retrievers"].append(retriever)

    ordered = sorted(merged.values(), key=lambda item: (-item["rrf_score"], item["chunk_id"]))
    for position, item in enumerate(ordered, start=1):
        item["rank"] = position
    if top_k is not None:
        ordered = ordered[: max(0, top_k)]
    return ordered


def hybrid_search(
    db_path: Optional[str],
    query: str,
    top_k: int = 5,
    vector_hits: Optional[Sequence[dict]] = None,
    rrf_k: int = DEFAULT_RRF_K,
    candidate_k: Optional[int] = None,
) -> list[dict]:
    """BM25 与向量召回做 RRF 融合的混合检索。

    参数：
        db_path / query / top_k: 数据库路径、问句、返回条数。
        vector_hits: 向量检索命中（每项至少含 chunk_id，可含 similarity 等字段）；
            为 None 或空列表时退化为纯 BM25 检索。传入时只取其中的 chunk_id 去重，
            从库里补齐片段文本与元数据，避免依赖调用方传全字段。
        rrf_k: RRF 常数，默认 60。
        candidate_k: 每路先取多少候选参与融合，默认 max(3*top_k, 15)。
    返回融合后的前 top_k 条；每项带 rrf_score 与 retrievers。
    没有任何命中时返回空列表。
    """
    if top_k <= 0:
        return []
    pool = candidate_k if candidate_k is not None and candidate_k > 0 else max(top_k * 3, 15)

    bm25_hits = search_fts(db_path, query, top_k=pool)

    vector_items: list[dict] = []
    if vector_hits:
        chunk_ids: list[str] = []
        for hit in vector_hits:
            if isinstance(hit, dict) and hit.get("chunk_id"):
                chunk_ids.append(str(hit["chunk_id"]))
        vector_items = hydrate_chunks(db_path, chunk_ids)

    if not vector_items:
        return bm25_hits[:top_k]
    if not bm25_hits:
        return rrf_fuse([vector_items], k=rrf_k, top_k=top_k)
    return rrf_fuse([bm25_hits, vector_items], k=rrf_k, top_k=top_k)
