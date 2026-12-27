"""Optional augmentation of main QA retrieval with verified L-Expansion full text.

Activated only when ``HELIX_LITERATURE_HUB=1`` and ``HELIX_LITERATURE_ROOT``
points to a verified private store. Original SQL/FTS/vector routes and their
citation rules remain unchanged; this module only adds traceable full-text
passages as extra numbered references.
"""
from __future__ import annotations

import os
import re
import threading

_CLIENT_CACHE: dict[str, tuple] = {}
_LOCK = threading.Lock()

# Transparent Chinese-to-English query terms for the English-language PMC corpus.
# This is query translation only: no literature, abstract or claim is generated.
GLOSSARY = (
    ("小核酸", "siRNA"), ("小干扰", "siRNA"), ("核酸药物", "oligonucleotide therapeutic"),
    ("作用机制", "mechanism"), ("机理", "mechanism"), ("机制", "mechanism"),
    ("递送", "delivery"), ("载体", "carrier"), ("脂质纳米颗粒", "lipid nanoparticle"),
    ("脱靶", "off-target"), ("安全性", "safety"), ("毒性", "toxicity"),
    ("化学修饰", "chemical modification"), ("修饰", "modification"),
    ("序列设计", "sequence design"), ("设计", "design"), ("预测", "prediction"),
    ("效率", "efficacy"), ("活性", "activity"), ("稳定性", "stability"),
    ("获批", "approved"), ("临床", "clinical"), ("适应症", "indication"),
    ("靶点", "target"), ("靶基因", "target gene"), ("临床试验", "clinical trial"),
    ("人工智能", "deep learning"), ("机器学习", "machine learning"),
    ("深度学习", "deep learning"), ("语言模型", "language model"),
    ("基础模型", "foundation model"), ("神经网络", "neural network"),
    ("数据集", "dataset"), ("基准", "benchmark"), ("综述", "review"),
    ("进展", "advances"), ("应用", "application"), ("研究", "research"),
    ("筛选", "screening"), ("比较", "comparison"), (" GalNAc ", "GalNAc"),
    ("AI", "artificial intelligence deep learning"),
    ("什么是", "definition"), ("定义", "definition"), ("概述", "overview"),
)


def translate_query(query: str) -> str:
    """Return the original query plus explicit English terms for PMC retrieval."""
    text = (query or "").strip()
    extra = [en for zh, en in GLOSSARY if zh.strip() in text]
    return " ".join(dict.fromkeys([text, *extra]))


def _client():
    root = os.environ.get("HELIX_LITERATURE_ROOT", "")
    if os.environ.get("HELIX_LITERATURE_HUB") != "1" or not root:
        return None
    if os.environ.get("HELIX_QA_FULLTEXT") == "0":
        return None
    key = os.path.abspath(root)
    with _LOCK:
        entry = _CLIENT_CACHE.get(key)
        if entry is None:
            from literature.lexpansion.retrieval import Retriever
            from literature.lexpansion.store import LStore

            store = LStore(key)
            entry = (store, Retriever(store))
            _CLIENT_CACHE[key] = entry
        return entry


def _identifiers(store, work_ids):
    if not work_ids:
        return {}
    marks = ",".join("?" for _ in work_ids)
    out = {wid: {} for wid in work_ids}
    for row in store.db.execute(
            f"SELECT v.work_id, i.namespace, i.identifier FROM identifiers i "
            f"JOIN versions v ON v.version_id=i.version_id WHERE v.work_id IN ({marks})",
            list(work_ids)):
        out.setdefault(row["work_id"], {})[row["namespace"]] = row["identifier"]
    for wid, ident in out.items():
        for key in ("doi", "pmid", "pmcid"):
            if ident.get(key):
                row = store.db.execute(
                    f"SELECT year FROM candidates WHERE {key}=? AND year IS NOT NULL AND year!='' LIMIT 1",
                    (ident[key],)).fetchone()
                if row:
                    ident["year"] = row["year"]
                    break
    return out


def _positive_int_env(name: str, default: int, ceiling: int = 24) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(1, min(value, ceiling))


def fulltext_limit_for_context(extra_context: str) -> tuple[int, bool]:
    """Decide how much verified full text to inject for the main QA route.

    Pure literature/mechanism questions are answered primarily from the 548
    verified full-text papers; structured SQL answers keep the original core
    evidence first and add a smaller full-text supplement.
    """
    sql_ok = bool(extra_context and extra_context.strip()
                  and not extra_context.strip().startswith("（结构化查询未成功"))
    if sql_ok:
        return _positive_int_env("HELIX_QA_FULLTEXT_SQL_LIMIT", 4), True
    return _positive_int_env("HELIX_QA_FULLTEXT_LIMIT", 8), False


def augment_hits(
    hits: list[dict],
    query: str,
    *,
    limit: int | None = None,
    core_first: bool = False,
    core_keep: int | None = None,
) -> tuple[list[dict], dict]:
    """Merge verified full-text hits from the L-Expansion corpus with core results.

    By default the 548 verified OA papers are the primary source: up to
    ``HELIX_QA_FULLTEXT_LIMIT`` (default 8) traceable passages lead the reference
    list, followed by ``HELIX_QA_CORE_KEEP`` (default 4) hits from the original
    abstract/label store. Structured SQL routes can set ``core_first=True``.
    """
    max_fulltext = limit if limit is not None else _positive_int_env("HELIX_QA_FULLTEXT_LIMIT", 8)
    keep_core = core_keep if core_keep is not None else _positive_int_env("HELIX_QA_CORE_KEEP", 4)
    info = {"enabled": False, "added": 0, "reason": "not_configured"}
    try:
        client = _client()
    except Exception as exc:  # noqa: BLE001 - optional augmentation must not break QA
        return hits, {"enabled": False, "added": 0, "reason": f"{type(exc).__name__}: {exc}"}
    if client is None:
        return hits, info
    store, retriever = client
    q = translate_query(query)
    try:
        from literature.lexpansion.retrieval import rerank

        out = retriever.run(q, k=max(max_fulltext * 4, 24), expand=True)
        weights = retriever.weights()
        ranked = rerank(q, out["hits"], weights=weights)
        # Definition questions are best answered from article abstracts; otherwise
        # prefer prose paragraphs over table cells. Stable sort keeps relevance order.
        if "definition" in q.lower():
            ranked = sorted(ranked, key=lambda h: 0 if h.get("layer") == "L1" else 1)
        ranked = sorted(ranked, key=lambda h: 1 if h.get("grid") else 0)
        words = {w.lower() for w in re.findall(r"[a-zA-Z0-9α-ωΑ-Ω]+", q.lower()) if len(w) > 2}
        per_work_cap = max(2, (max_fulltext + 1) // 2)
        chosen = []
        per_work: dict[str, int] = {}
        for h in ranked:
            text_l = (h.get("text") or "").lower()
            if words and not any(re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text_l)
                                 for w in words):
                continue
            wid = h.get("work_id") or ""
            if per_work.get(wid, 0) >= per_work_cap:
                continue
            chosen.append(h)
            per_work[wid] = per_work.get(wid, 0) + 1
            if len(chosen) >= max_fulltext:
                break
    except Exception as exc:  # noqa: BLE001
        return hits, {"enabled": True, "added": 0, "reason": f"{type(exc).__name__}: {exc}"}

    ids = _identifiers(store, {h["work_id"] for h in chosen})
    shas: dict[str, str] = {}
    aids = {h["artifact_id"] for h in chosen if h.get("artifact_id")}
    if aids:
        marks = ",".join("?" for _ in aids)
        for aid, sha in store.db.execute(
                f"SELECT artifact_id, sha256 FROM artifacts WHERE artifact_id IN ({marks})",
                list(aids)):
            shas[aid] = sha
    new_hits = []
    for h in chosen:
        ident = ids.get(h["work_id"], {})
        doi, pmid, pmcid = ident.get("doi", ""), ident.get("pmid", ""), ident.get("pmcid", "")
        link = (f"https://doi.org/{doi}" if doi else
                f"https://europepmc.org/article/PMC/{pmcid}" if pmcid else
                f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "")
        new_hits.append({
            "chunk_id": h["chunk_id"],
            "doc_id": h["artifact_id"],
            "title": h.get("title") or "",
            "year": h.get("year") or ident.get("year"),
            "section": " › ".join(h.get("section") or []),
            "text": h.get("text") or "",
            "source_type": "开放获取全文",
            "url": link,
            "pmid": pmid,
            "doi": doi,
            "pmcid": pmcid,
            "sha256": h.get("sha") or h.get("sha256") or shas.get(h.get("artifact_id"), ""),
            "layer": h.get("layer") or "",
            "retrievers": ["lexpansion_hybrid"],
        })
    seen = {x.get("chunk_id") for x in hits}
    core = list(hits[:keep_core])
    added = [h for h in new_hits if h["chunk_id"] not in seen]
    merged = (core + added) if core_first else (added + core)
    return merged, {
        "enabled": True, "added": len(added), "reason": "",
        "limit": max_fulltext, "core_kept": len(core),
        "mode": "core_primary" if core_first else "fulltext_primary",
        "query": q, "release": (store.active() or {}).get("gen", ""),
    }
