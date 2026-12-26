"""L6 configurable incremental update with dry-run, budget, snapshot and rollback."""
from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path

from literature.europe_pmc import ImportProblem

from .pipeline import acquire
from .reliability import Budget, CircuitBreaker, HttpClient, JsonlLogger
from .sources import EuropePMCAdapter
from .store import LStore
from .taxonomy import screen


def incremental_update(store: LStore, *, since=None, max_new=10, dry_run=False,
                       pages=5, min_score=0.35, workers=2, max_minutes=30,
                       http=None, publish=True):
    """Discover new records since a date, screen, dedup, acquire bounded fulltexts, report."""
    since = since or (date.today() - timedelta(days=7)).isoformat()
    today = date.today().isoformat()
    before = store.active()["gen"] if store.active() else None
    before_counts = store.candidate_counts()
    budget = Budget(max_minutes=max_minutes)
    client = http or HttpClient(store.root, budget=budget, circuit=CircuitBreaker(),
                                logger=JsonlLogger(store.root, "incremental.jsonl"))
    adapter = EuropePMCAdapter(client)
    query = (f'(TITLE:siRNA OR TITLE:"small interfering RNA" OR TITLE:"RNA interference" '
             f'OR TITLE:Argonaute) AND OPEN_ACCESS:Y AND (LICENSE:"CC BY" OR LICENSE:"CC0") '
             f'AND FIRST_PDATE:[{since} TO {today}]')
    discovered = new_candidates = high_rel = 0
    cursor = "*"
    failed_pages = []
    for _ in range(pages):
        try:
            page = adapter.search(query, cursor=cursor, page_size=20)
        except ImportProblem as exc:
            failed_pages.append(str(exc))
            break
        for row in page["rows"]:
            discovered += 1
            verdict = screen(row, "D1", min_score=min_score)
            if verdict["score"] < min_score:
                continue
            high_rel += 1
            if dry_run:
                ids = row.get("ids") or {}
                exists = store.db.execute(
                    "SELECT 1 FROM candidates WHERE (doi=? AND doi IS NOT NULL) "
                    "OR (pmid=? AND pmid IS NOT NULL) OR (pmcid=? AND pmcid IS NOT NULL) "
                    "OR title=? LIMIT 1",
                    (ids.get("doi"), ids.get("pmid"), ids.get("pmcid"), row.get("title") or "")).fetchone()
                if not exists:
                    new_candidates += 1
            else:
                _, fresh = store.upsert_candidate(row, score=verdict["score"],
                                                  directions=verdict["directions"],
                                                  reason=verdict["reason"], review=verdict["review"],
                                                  theme="incremental")
                if fresh:
                    new_candidates += 1
                    with store.transaction():
                        store.db.execute("UPDATE candidates SET state=? WHERE source=? AND source_record=? "
                                         "AND state='discovered'",
                                         ("fulltext_candidate" if row.get("pmcid") and row.get("is_open_access")
                                          else "abstract_only", row["source"], row["source_record"]))
        cursor = page["next_cursor"]
        if not cursor:
            break
    after_counts = store.candidate_counts()
    acq = None
    if not dry_run and max_new > 0:
        acq = acquire(store, client, limit=max_new, max_workers=workers, publish=publish)
    report = {
        "since": since, "until": today, "dry_run": dry_run,
        "query": query,
        "snapshot_before": before,
        "snapshot_after": store.active()["gen"] if store.active() else None,
        "discovered_records": discovered,
        "deduplicated_new_candidates": new_candidates,
        "high_relevance_records": high_rel,
        "new_fulltext": acq["succeeded"] if acq else 0,
        "new_abstract": after_counts.get("abstract_only", 0) - before_counts.get("abstract_only", 0),
        "updated_versions": 0,
        "failed_items": acq["failed"] if acq else 0,
        "failed_reasons": failed_pages + ([acq["stop_reason"]] if acq and acq.get("stop_reason") else []),
        "notable_new_papers": [r["title"] for r in store.db.execute(
            "SELECT title FROM candidates WHERE query_theme='incremental' ORDER BY relevance_score DESC LIMIT 5")],
        "api_resources": client.budget.as_dict(),
        "pending_human_review": [dict(r) for r in store.db.execute(
            "SELECT candidate_id, title, relevance_score FROM candidates "
            "WHERE needs_human_review=1 AND state NOT IN ('indexed','verified') LIMIT 10")],
    }
    path = store.root / "manifests" / f"incremental_{since}_{today}_{'dry' if dry_run else 'run'}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    store.log.log("incremental_update", report=str(path), new_candidates=new_candidates,
                  new_fulltext=report["new_fulltext"])
    return report
