"""L5 Literature Hub backend: all figures derived from the real L-Expansion store."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

from .store import LStore


def overview(store: LStore):
    c = store.db
    states = store.candidate_counts()
    active = store.active()
    works = c.execute("SELECT count(*) FROM works").fetchone()[0]
    artifacts = c.execute("SELECT count(*) FROM artifacts").fetchone()[0]
    parsed = c.execute("SELECT count(*) FROM parse_products WHERE status='parsed'").fetchone()[0]
    all_rows = c.execute("SELECT direction_tags, year, state, relevance_score, year FROM candidates "
                         "WHERE relevance_score>=0.35").fetchall()
    directions = Counter()
    years = Counter()
    for r in all_rows:
        for d in json.loads(r["direction_tags"] or "[]"):
            directions[d] += 1
        if r["year"]:
            years[str(r["year"])[:4]] += 1
    replay = store.latest_replay(active["gen"]) if active else None
    if active and replay is None:
        replay = store.replay_all(active["gen"])
    if replay is not None:
        replay = dict(replay, checked=replay["total"])
    else:
        replay = {"gen": None, "checked": 0, "total": 0, "ok": 0, "failed": 0,
                  "checked_at": None, "errors": []}
    release_events = [dict(r) for r in c.execute(
        "SELECT ts, state, reason FROM events ORDER BY ts DESC LIMIT 10")]
    return {
        "unique_works": works,
        "unique_candidates": c.execute("SELECT count(DISTINCT COALESCE(doi, pmid, pmcid, title)) "
                                       "FROM candidates WHERE relevance_score>=0.35").fetchone()[0],
        "needs_review": c.execute("SELECT count(*) FROM candidates WHERE needs_human_review=1").fetchone()[0],
        "candidate_states": states,
        "fulltext_artifacts": artifacts,
        "parsed_products": parsed,
        "active_release": {"gen": active["gen"], "members": len(active["members"]),
                           "chunks": len(active["ids"]), "mode": active["mode"],
                           "created": active["created"]} if active else None,
        "evidence_replay": replay,
        "directions": dict(sorted(directions.items())),
        "years": dict(sorted(years.items())),
        "tasks": store.tasks(),
        "events": release_events,
        "storage_bytes": store.used_bytes(),
    }


def list_literature(store: LStore, *, q="", direction="", year_from=None, year_to=None,
                    pub_type="", fulltext_status="", review_status="", sort="relevance",
                    page=1, page_size=20):
    clauses, args = ["relevance_score >= 0.30"], []
    if q:
        like = f"%{q}%"
        clauses.append("(title LIKE ? OR authors LIKE ? OR doi LIKE ? OR pmid LIKE ? OR pmcid LIKE ?)")
        args.extend([like] * 5)
    if direction:
        clauses.append("direction_tags LIKE ?")
        args.append(f'%"{direction}"%')
    if year_from:
        clauses.append("CAST(year AS INTEGER)>=?")
        args.append(int(year_from))
    if year_to:
        clauses.append("CAST(year AS INTEGER)<=?")
        args.append(int(year_to))
    if pub_type:
        clauses.append("pub_types LIKE ?")
        args.append(f'%"{pub_type}"%')
    if fulltext_status:
        clauses.append("state=?")
        args.append(fulltext_status)
    if review_status == "needs_review":
        clauses.append("needs_human_review=1")
    elif review_status == "reviewed":
        clauses.append("needs_human_review=0")
    order = {"relevance": "relevance_score DESC, candidate_id",
             "year": "year DESC, candidate_id",
             "title": "title ASC"}.get(sort, "relevance_score DESC, candidate_id")
    where = " AND ".join(clauses)
    total = store.db.execute(f"SELECT count(*) FROM candidates WHERE {where}", args).fetchone()[0]
    rows = store.db.execute(
        f"SELECT candidate_id, source, source_record, title, authors, year, doi, pmid, pmcid, "
        f"journal, state, relevance_score, direction_tags, pub_types, license_declared, "
        f"needs_human_review, filter_reason FROM candidates WHERE {where} ORDER BY {order} "
        f"LIMIT ? OFFSET ?", [*args, page_size, (page - 1) * page_size]).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["direction_tags"] = json.loads(d["direction_tags"] or "[]")
        d["pub_types"] = json.loads(d["pub_types"] or "[]")
        d["source_url"] = (f"https://europepmc.org/article/MED/{d['pmid']}" if d["pmid"]
                           else f"https://doi.org/{d['doi']}" if d["doi"] else "")
        items.append(d)
    return {"total": total, "page": page, "page_size": page_size, "items": items}


def detail(store: LStore, candidate_id):
    row = store.db.execute("SELECT * FROM candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["direction_tags"] = json.loads(d["direction_tags"] or "[]")
    d["pub_types"] = json.loads(d["pub_types"] or "[]")
    art = store.db.execute("""SELECT a.*, v.work_id, v.version_type, v.academic_status,
                              l.license_type, l.evidence_source FROM artifacts a
                              JOIN versions v USING(version_id) JOIN licenses l USING(license_id)
                              WHERE v.work_id IN (SELECT work_id FROM versions WHERE source_record=?)
                              OR v.source_record=? LIMIT 1""",
                           (d["source_record"], d["source_record"])).fetchone()
    out = {k: d[k] for k in ("candidate_id", "title", "authors", "year", "doi", "pmid", "pmcid",
                             "journal", "abstract", "state", "relevance_score", "direction_tags",
                             "pub_types", "license_declared", "needs_human_review", "filter_reason")}
    out["source_url"] = (f"https://europepmc.org/article/MED/{d['pmid']}" if d["pmid"]
                         else f"https://doi.org/{d['doi']}" if d["doi"] else "")
    out["versions"] = []
    out["sections"] = []
    out["tables"] = []
    out["anchors_count"] = 0
    out["artifact"] = None
    if art:
        a = dict(art)
        out["artifact"] = {"artifact_id": a["artifact_id"], "sha256": a["sha256"],
                           "size_bytes": a["size_bytes"], "license_type": a["license_type"],
                           "evidence_source": a["evidence_source"], "source_url": a["source_url"],
                           "integrity_status": a["integrity_status"], "work_id": a["work_id"]}
        prod = store.db.execute("SELECT payload FROM parse_products WHERE artifact_id=? AND status='parsed' "
                                "ORDER BY created_at DESC LIMIT 1", (a["artifact_id"],)).fetchone()
        if prod:
            p = json.loads(prod["payload"])
            out["sections"] = [{"title": s["title"], "kind": s["kind"], "scope": s["scope"]}
                               for s in p.get("sections", []) if s.get("title")]
            out["tables"] = [{"label": t.get("label"), "cells": len(t.get("cells", [])),
                              "status": t.get("status")} for t in p.get("tables", [])]
            out["anchors_count"] = len(p.get("anchors", {}))
            out["versions"] = [dict(v) for v in store.db.execute(
                "SELECT version_id, version_type, publication_date, academic_status, source_record "
                "FROM versions WHERE work_id=?", (a["work_id"],))]
    return out


def create_collection_task(store: LStore, *, query, max_records=100, pages=2, min_score=0.35):
    """Register a collection task for UI tracking; execution is a separate bounded process."""
    return store.create_task("collection_request", {
        "query": query, "max_records": max_records, "pages": pages, "min_score": min_score},
        total=max_records)


def set_task_state(store: LStore, task_id, state):
    if state not in {"paused", "running", "cancelled", "retry"}:
        raise ValueError("Unsupported task state")
    store.update_task(task_id, state=state)
    return store.task(task_id)
