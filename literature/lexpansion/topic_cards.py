"""Traceable topic cards derived from verified L-Expansion full-text releases.

Every card is backed by a real artifact in the active release; nothing here is
curated by hand or inferred. Manually curated L0 cards live in ``cards.json``.
"""
from __future__ import annotations

import html
import json
import re

from .taxonomy import DIRECTIONS

BASE_MODEL_RE = re.compile(r"language model|foundation model|RNA-FM|RiNALMo|Nucleotide Transformer", re.I)


def category_for(directions, title):
    """Map verified research directions onto the four public topic categories.

    A 小核酸应用 / B 基础模型 / C 跨领域方法 / D 数据与可靠性
    """
    tags = set(directions or [])
    if "D6" in tags:
        return "D"
    if "D7" in tags:
        return "B" if BASE_MODEL_RE.search(title or "") else "C"
    return "A"


def _link(row):
    if row["doi"]:
        return "https://doi.org/" + row["doi"]
    if row["pmcid"]:
        return "https://europepmc.org/article/PMC/" + row["pmcid"]
    if row["pmid"]:
        return "https://pubmed.ncbi.nlm.nih.gov/" + row["pmid"] + "/"
    return ""


def load_fulltext_cards(store):
    """Build one card per published full-text artifact from the active release."""
    active = store.active()
    if not active:
        return []
    gen = active["gen"]
    members = active["members"]
    if not members:
        return []

    by_id = {}
    for row in store.db.execute(
            "SELECT doi, pmid, pmcid, title, authors, year, journal, abstract, direction_tags, "
            "query_theme, relevance_score FROM candidates"):
        row = dict(row)
        for key in ("doi", "pmid", "pmcid"):
            if row[key]:
                by_id[f"{key}:{row[key].strip().lower()}"] = row
        by_id[f"title:{row['title'].strip().lower()}"] = row

    work_ids = {m["work_id"] for m in members}
    work_ident = {}
    marks = ",".join("?" for _ in work_ids)
    for row in store.db.execute(
            f"SELECT v.work_id, i.namespace, i.identifier FROM identifiers i "
            f"JOIN versions v ON v.version_id=i.version_id WHERE v.work_id IN ({marks})",
            list(work_ids)):
        work_ident.setdefault(row["work_id"], []).append((row["namespace"], row["identifier"]))

    chunk_stats = {}
    for row in store.db.execute(
            "SELECT artifact_id, COUNT(*) AS n, MIN(cid) AS first_cid "
            "FROM chunks WHERE gen=? GROUP BY artifact_id", (gen,)):
        chunk_stats[row["artifact_id"]] = (row["n"], row["first_cid"])

    excerpts = {}
    cids = [v[1] for v in chunk_stats.values() if v[1]]
    for start in range(0, len(cids), 400):
        part = cids[start:start + 400]
        marks = ",".join("?" for _ in part)
        for row in store.db.execute(
                f"SELECT cid, payload FROM chunks WHERE gen=? AND cid IN ({marks})", [gen, *part]):
            item = json.loads(row["payload"])
            excerpts[row["cid"]] = {
                "text": (item.get("text") or "").strip()[:420],
                "section": " › ".join(item.get("section") or []),
                "layer": item.get("layer") or "",
            }

    cards = []
    for m in members:
        aid = m["artifact_id"]
        directions = m.get("directions") or []
        title = re.sub(r"<[^>]+>", "", html.unescape(m.get("title") or ""))
        src = {}
        identity_ids = {}
        for ns, ident in work_ident.get(m["work_id"], []):
            identity_ids.setdefault(ns, ident)
            src = by_id.get(f"{ns}:{ident.strip().lower()}")
            if src:
                break
        if not src and title:
            src = by_id.get(f"title:{title.strip().lower()}", {})
        tags = directions or json.loads(src.get("direction_tags") or "[]")
        count, first_cid = chunk_stats.get(aid, (0, None))
        ex = excerpts.get(first_cid, {})
        doi = src.get("doi") or identity_ids.get("doi", "")
        pmid = src.get("pmid") or identity_ids.get("pmid", "")
        pmcid = src.get("pmcid") or identity_ids.get("pmcid", "")
        card = {
            "card_id": aid,
            "source": "L-Expansion 真实全文",
            "category": category_for(tags, title),
            "title": title,
            "authors": src.get("authors") or "",
            "year": m.get("year") or src.get("year") or "",
            "journal": src.get("journal") or "",
            "doi": doi,
            "pmid": pmid,
            "pmcid": pmcid,
            "link": _link({"doi": doi, "pmid": pmid, "pmcid": pmcid}),
            "license_type": m.get("license_type") or "",
            "sha256": m.get("sha") or "",
            "directions": tags,
            "direction_labels": [f"{d} {DIRECTIONS.get(d, '')}" for d in tags],
            "chunks": count,
            "excerpt": ex.get("text") or "",
            "section": ex.get("section") or "",
            "layer": ex.get("layer") or "",
            "evidence": f"L2 全文 · {count} 个已核验切片 · SHA-256 {m.get('sha', '')[:12]}",
            "release": gen,
        }
        card["search_text"] = " ".join(
            str(card[k]) for k in ("title", "authors", "journal", "doi", "pmid", "pmcid",
                                   "direction_labels", "excerpt") if card[k])
        cards.append(card)
    cards.sort(key=lambda c: (c["category"], -(int(c["year"]) if str(c["year"]).isdigit() else 0),
                              c["title"].lower()))
    return cards


def filter_fulltext_cards(cards, query="", category=None):
    words = [w.lower() for w in re.split(r"\s+", (query or "").strip()) if w]
    out = []
    for c in cards:
        if category and category != "全部" and c["category"] != category:
            continue
        hay = c["search_text"].lower()
        if words and not all(w in hay for w in words):
            continue
        out.append(c)
    return out
