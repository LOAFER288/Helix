"""Checkpointed discovery -> screening -> acquisition -> parsing -> publishing pipeline."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path
import time

from literature.evidence import article_xml, find_node, identity_hash, projection, replay_text
from literature.europe_pmc import ImportProblem
from literature.jats import JatsParser
from literature.passages import CONFIG, passages

from .identity import canonical_ids
from .reliability import Budget, CircuitBreaker, HttpClient, JsonlLogger
from .sources import EuropePMCAdapter, PubMedAdapter
from .store import LStore, OWNER_BASIS
from .taxonomy import THEMES, screen


OA_CLAUSE = 'OPEN_ACCESS:Y AND (LICENSE:"CC BY" OR LICENSE:"CC0") AND SRC:MED'
CITED_QUERIES = [
    ('D1', 'cited_sirna_design', f'(TITLE:siRNA OR TITLE:"small interfering RNA") AND {OA_CLAUSE} SORT:CITED desc'),
    ('D2', 'cited_modification', f'(ABSTRACT:siRNA AND (ABSTRACT:modification OR ABSTRACT:chemical)) AND {OA_CLAUSE} SORT:CITED desc'),
    ('D3', 'cited_offtarget', f'(ABSTRACT:siRNA AND ABSTRACT:"off-target") AND {OA_CLAUSE} SORT:CITED desc'),
    ('D4', 'cited_rnai', f'(TITLE:"RNA interference" OR TITLE:Argonaute) AND {OA_CLAUSE} SORT:CITED desc'),
    ('D6', 'cited_dataset', f'(ABSTRACT:siRNA AND (ABSTRACT:dataset OR ABSTRACT:benchmark)) AND {OA_CLAUSE} SORT:CITED desc'),
]


# Bibliographic breadth queries (metadata/abstracts only; fulltext still requires
# verified CC BY/CC0 OA). These extend high-relevance records without relaxing
# the original-artifact licensing gate.
BIBLIO_QUERIES = [
    ('D1', 'bib_sirna_efficacy', 'TITLE:siRNA AND (ABSTRACT:efficacy OR ABSTRACT:potency) AND SRC:MED'),
    ('D1', 'bib_sirna_design', '(TITLE:siRNA OR TITLE:"small interfering RNA") AND (ABSTRACT:design OR ABSTRACT:predict*) AND SRC:MED'),
    ('D1', 'bib_sirna_sequence', 'ABSTRACT:siRNA AND (ABSTRACT:sequence OR ABSTRACT:thermodynamic) AND SRC:MED'),
    ('D2', 'bib_chem_mod', 'ABSTRACT:siRNA AND (ABSTRACT:"2-O-methyl" OR ABSTRACT:phosphorothioate OR ABSTRACT:"locked nucleic acid") AND SRC:MED'),
    ('D2', 'bib_sar', 'ABSTRACT:siRNA AND ABSTRACT:"structure-activity" AND SRC:MED'),
    ('D3', 'bib_offtarget', 'ABSTRACT:siRNA AND (ABSTRACT:"off-target" OR ABSTRACT:toxicity OR ABSTRACT:safety) AND SRC:MED'),
    ('D3', 'bib_seed', 'ABSTRACT:siRNA AND ABSTRACT:"seed region" AND SRC:MED'),
    ('D4', 'bib_rnai', '(TITLE:"RNA interference" OR ABSTRACT:"RNA interference") AND ABSTRACT:Argonaute AND SRC:MED'),
    ('D4', 'bib_risc', 'ABSTRACT:"RNA-induced silencing complex" AND SRC:MED'),
    ('D5', 'bib_galnac', 'ABSTRACT:siRNA AND (ABSTRACT:GalNAc OR ABSTRACT:asialoglycoprotein) AND SRC:MED'),
    ('D5', 'bib_delivery', 'ABSTRACT:siRNA AND (ABSTRACT:delivery OR ABSTRACT:"lipid nanoparticle") AND SRC:MED'),
    ('D6', 'bib_dataset', 'ABSTRACT:siRNA AND (ABSTRACT:dataset OR ABSTRACT:benchmark) AND SRC:MED'),
    ('D7', 'bib_ml', 'ABSTRACT:siRNA AND (ABSTRACT:"machine learning" OR ABSTRACT:"deep learning" OR ABSTRACT:transformer) AND SRC:MED'),
    ('D7', 'bib_ai_design', 'ABSTRACT:"RNA interference" AND (ABSTRACT:"neural network" OR ABSTRACT:"foundation model") AND SRC:MED'),
    ('D1', 'bib_clinical', 'TITLE:siRNA AND (ABSTRACT:"clinical trial" OR ABSTRACT:"phase 1" OR ABSTRACT:"phase 2") AND SRC:MED'),
    ('D5', 'bib_targets', 'ABSTRACT:siRNA AND (ABSTRACT:"target gene" OR ABSTRACT:knockdown) AND SRC:MED'),
]


def build_queries():
    out = []
    for direction, name, frag in THEMES:
        out.append({"direction": direction, "theme": name,
                    "query": f"({frag}) AND {OA_CLAUSE}"})
    for direction, name, q in CITED_QUERIES:
        out.append({"direction": direction, "theme": name, "query": q})
    for direction, name, q in BIBLIO_QUERIES:
        out.append({"direction": direction, "theme": name, "query": q})
    return out


def discover(store: LStore, http: HttpClient, *, max_pages_per_theme=5, max_records=0,
             task_id=None, min_score=0.35):
    """Run configurable theme queries with cursor checkpoints; returns a real summary."""
    adapter = EuropePMCAdapter(http)
    queries = build_queries()
    tid = task_id or store.create_task("discover", {"max_pages_per_theme": max_pages_per_theme,
                                                    "max_records": max_records, "min_score": min_score},
                                       total=len(queries))
    task = store.task(tid)
    cp = json.loads(task["checkpoint_json"] or "{}")
    processed = int(task["processed"])
    new_records = 0
    scanned = 0
    for qi, q in enumerate(queries):
        if qi < processed:
            continue
        cursor = cp.get(q["theme"], "*")
        pages = 0
        while pages < max_pages_per_theme:
            if max_records and scanned >= max_records:
                break
            try:
                page = adapter.search(q["query"], cursor=cursor, page_size=20)
            except ImportProblem as exc:
                store.log.log("discover_error", theme=q["theme"], cursor=cursor, reason=str(exc),
                              stop=getattr(exc, "stop", False))
                if getattr(exc, "stop", False):
                    store.update_task(tid, state="paused", checkpoint=cp, processed=qi,
                                      error_summary=str(exc))
                    return {"task_id": tid, "state": "paused", "reason": str(exc),
                            "new_records": new_records, "scanned": scanned}
                break
            for row in page["rows"]:
                scanned += 1
                verdict = screen(row, q["direction"], min_score=min_score)
                ids = canonical_ids(row.get("ids"))
                if verdict["score"] <= 0 or ids.get("pmcid") and row.get("is_retracted"):
                    continue
                if ids.get("pmcid") and row.get("is_open_access") and (
                        "cc by" in (row.get("license_declared") or "").lower()
                        or "cc0" in (row.get("license_declared") or "").lower()):
                    state_note = "fulltext_candidate"
                elif row.get("abstract"):
                    state_note = "abstract_only"
                else:
                    state_note = "metadata_only"
                cid, fresh = store.upsert_candidate(row, score=verdict["score"],
                                                    directions=verdict["directions"],
                                                    reason=verdict["reason"], review=verdict["review"],
                                                    theme=q["theme"])
                if fresh:
                    new_records += 1
                    with store.transaction():
                        store.db.execute("UPDATE candidates SET state=? WHERE candidate_id=? AND state='discovered'",
                                         (state_note, cid))
            pages += 1
            cursor = page["next_cursor"]
            cp[q["theme"]] = cursor
            store.update_task(tid, checkpoint=cp, processed=qi, error_summary="")
            if not cursor:
                break
        processed = qi + 1
        store.update_task(tid, checkpoint=cp, processed=processed, error_summary="")
        store.log.log("discover_theme", theme=q["theme"], pages=pages, scanned=scanned,
                      new_records=new_records)
    store.update_task(tid, state="completed", checkpoint=cp, processed=len(queries))
    return {"task_id": tid, "state": "completed", "themes": len(queries),
            "scanned": scanned, "new_records": new_records,
            "candidate_counts": store.candidate_counts()}


BROAD_QUERIES = [
    ('D1', 'broad_sirna', f'(TITLE:siRNA OR TITLE:"small interfering RNA" OR ABSTRACT:siRNA) AND {OA_CLAUSE}'),
    ('D4', 'broad_rnai', f'(TITLE:"RNA interference" OR TITLE:Argonaute OR TITLE:RISC OR ABSTRACT:"RNA interference") AND {OA_CLAUSE}'),
    ('D2', 'broad_mod', f'(ABSTRACT:siRNA AND (ABSTRACT:"chemical modification" OR ABSTRACT:"2-O-methyl" OR ABSTRACT:GalNAc)) AND {OA_CLAUSE}'),
]


def discover_broad(store: LStore, http: HttpClient, *, pages=120, max_records=0,
                   min_score=0.35, task_id=None):
    """Cursor-paginated broad discovery for 3,000–5,000 high-relevance bibliographic records."""
    adapter = EuropePMCAdapter(http)
    tid = task_id or store.create_task("discover_broad", {"pages": pages, "min_score": min_score},
                                       total=len(BROAD_QUERIES) * pages)
    cp = json.loads(store.task(tid)["checkpoint_json"] or "{}")
    scanned = new_records = accepted = 0
    for direction, name, query in BROAD_QUERIES:
        cursor = cp.get(name, "*")
        for page_no in range(pages):
            if max_records and scanned >= max_records:
                break
            try:
                page = adapter.search(query, cursor=cursor, page_size=20)
            except ImportProblem as exc:
                store.update_task(tid, state="paused", checkpoint=cp, error_summary=str(exc))
                return {"task_id": tid, "state": "paused", "reason": str(exc),
                        "scanned": scanned, "new_records": new_records}
            for row in page["rows"]:
                scanned += 1
                verdict = screen(row, direction, min_score=min_score)
                if verdict["score"] < min_score:
                    continue
                accepted += 1
                state_note = ("fulltext_candidate" if row.get("pmcid") and row.get("is_open_access")
                              else "abstract_only" if row.get("abstract") else "metadata_only")
                cid, fresh = store.upsert_candidate(row, score=verdict["score"],
                                                    directions=verdict["directions"],
                                                    reason=verdict["reason"], review=verdict["review"],
                                                    theme=name)
                if fresh:
                    new_records += 1
                    with store.transaction():
                        store.db.execute("UPDATE candidates SET state=? WHERE candidate_id=? AND state='discovered'",
                                         (state_note, cid))
            cursor = page["next_cursor"]
            cp[name] = cursor
            if (page_no + 1) % 10 == 0 or not cursor:
                store.update_task(tid, checkpoint=cp, processed=0, error_summary="")
            if not cursor:
                break
    store.update_task(tid, state="completed", checkpoint=cp, error_summary="")
    return {"task_id": tid, "state": "completed", "scanned": scanned,
            "accepted": accepted, "new_records": new_records,
            "candidate_counts": store.candidate_counts()}


def _candidate_record(cand: dict):
    return {
        "source": cand["source"], "source_record": cand["source_record"],
        "ids": {k: cand[k] for k in ("doi", "pmid", "pmcid") if cand.get(k)},
        "title": cand["title"], "authors": cand["authors"] or "", "year": cand["year"] or "",
        "first_pdate": cand["first_pdate"] or "", "pub_types": json.loads(cand["pub_types"] or "[]"),
        "abstract": cand["abstract"] or "", "journal": cand["journal"] or "",
        "license_declared": cand["license_declared"] or "", "is_open_access": True,
        "is_retracted": False, "origin": "MED", "version": "",
        "raw": json.loads(cand["raw_json"] or "{}"),
    }


def _download_one(adapter: EuropePMCAdapter, cand: dict, fallback: PubMedAdapter = None):
    """Network-only worker; database writes happen on the main thread.

    NCBI PMC efetch JATS (P0) is primary for reliability; EBI Europe PMC fullTextXML
    is the fallback when NCBI efetch fails. Both paths pass the same verify_artifact
    identity/license check and JatsParser anchoring.
    """
    record = _candidate_record(cand)
    endpoint = "ncbi-pmc-efetch"
    data = fallback.fulltext(record) if fallback is not None else None
    if data is None:
        endpoint = "europe-pmc-fulltextxml"
        data = adapter.fulltext(record)
    return cand, data, endpoint if data is not None else "none"


def _register_and_parse(store: LStore, cand: dict, data: bytes):
    """Verify, register, parse and anchor-check one original (main thread only)."""
    record = _candidate_record(cand)
    aid, status = store.register_fulltext(record, data)
    if aid is None:
        return {"member": cand["source_record"], "state": "quarantined", "reason": status,
                "retryable": status.startswith("verify_failed:Europe PMC connection")
                or status.startswith("store_error:")}
    art = store.artifact(aid)
    parse_id = identity_hash([aid, art["sha256"], "7.2.2", CONFIG,
                              json.loads(cand["direction_tags"] or "[]")])
    identity = {"work_id": art["work_id"], "version_id": art["version_id"],
                "artifact_id": aid, "parse_id": parse_id, "sha": art["sha256"]}
    try:
        product = JatsParser(data, identity).parse()
        if product["status"] != "parsed":
            return {"member": cand["source_record"], "state": "quarantined",
                    "reason": "incomplete_jats_body", "retryable": False, "artifact_id": aid}
        root = article_xml(data)
        for anchor in product["anchors"].values():
            if anchor["status"] == "located":
                replay_text(anchor, projection(find_node(root, anchor["location"]["path"])))
        product["directions"] = json.loads(cand["direction_tags"] or "[]")
        product.update(identity=identity, parser_version="7.2.2", config=CONFIG)
        store.save_parse(aid, product)
        with store.transaction():
            store.db.execute("UPDATE candidates SET state=?, filter_reason=? WHERE candidate_id=?",
                             ("parsed", "jats_verified", cand["candidate_id"]))
        return {"member": cand["source_record"], "state": "parsed", "reason": "",
                "retryable": False, "work_id": art["work_id"], "version_id": art["version_id"],
                "artifact_id": aid, "sha256": art["sha256"], "product": product}
    except (ImportProblem, Exception) as exc:  # noqa: BLE001 - failure isolation per item
        return {"member": cand["source_record"], "state": "quarantined",
                "reason": f"parse_failed:{type(exc).__name__}:{str(exc)[:120]}",
                "retryable": False, "artifact_id": aid}


def acquire(store: LStore, http: HttpClient, *, limit=20, max_workers=3, task_id=None,
            publish=True, min_score=0.45, retry_failed=False):
    """Acquire a bounded batch of real fulltexts with checkpointing and 100% replay gate."""
    cands = store.candidates_for_fulltext(limit=limit * 4, retry_failed=retry_failed)
    cands = [c for c in cands if c["relevance_score"] >= min_score][:limit]
    tid = task_id or store.create_task("acquire", {"limit": limit, "max_workers": max_workers,
                                                   "min_score": min_score}, total=len(cands))
    adapter = EuropePMCAdapter(http)
    fallback = PubMedAdapter(http)
    products = {}
    succeeded = failed = 0

    def handle(cand, data, endpoint="local_reused"):
        nonlocal succeeded, failed
        if data is None:
            res = {"member": cand["source_record"], "state": "failed",
                   "reason": "download_failed", "retryable": True}
        else:
            res = _register_and_parse(store, cand, data)
        product = res.pop("product", None)
        store.set_task_item(tid, res["member"], state=res["state"], attempts=1,
                            reason=res["reason"], retryable=res["retryable"],
                            work_id=res.get("work_id"), version_id=res.get("version_id"),
                            artifact_id=res.get("artifact_id"), sha256=res.get("sha256"))
        if product is not None:
            products[res["artifact_id"]] = product
            succeeded += 1
        else:
            failed += 1
            with store.transaction():
                store.db.execute("UPDATE candidates SET state=?, filter_reason=? WHERE candidate_id=?",
                                 (res["state"], res["reason"][:200], cand["candidate_id"]))
        store.log.log("acquire_item", member=res["member"], state=res["state"],
                      reason=res["reason"], task_id=tid, endpoint=endpoint)

    # Idempotency: reuse already verified local originals instead of re-downloading.
    to_download = []
    for cand in cands:
        aid = store.artifact_for_record(cand["source_record"])
        if aid:
            try:
                _, raw = store.original(aid)
                handle(cand, raw)
            except ImportProblem as exc:
                handle(cand, None)
        else:
            to_download.append(cand)
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_download_one, adapter, c, fallback): c for c in to_download}
        for fut in as_completed(futures):
            cand = futures[fut]
            try:
                _, data, endpoint = fut.result()
            except Exception as exc:  # noqa: BLE001 - never abort the batch on one item
                store.log.log("worker_error", member=cand["source_record"], reason=type(exc).__name__)
                data, endpoint = None, "none"
            handle(cand, data, endpoint)
    released = None
    if products and publish:
        pre = store.active()
        try:
            released, items = store.publish(products, mode="hybrid")
            replay = store.replay_all(released["gen"])
            if replay["failed"]:
                raise ImportProblem(f"Evidence replay gate failed: {replay['failed']}/{replay['total']}")
            with store.transaction():
                store.db.execute("""UPDATE candidates SET state='indexed' WHERE state='parsed'
                                    AND source_record IN (
                                      SELECT v.source_record FROM artifacts a
                                      JOIN versions v USING(version_id)
                                      WHERE a.artifact_id IN (SELECT value FROM json_each(?))
                                    )""", (json.dumps(list(products)),))
            store.log.log("release_published", gen=released["gen"], members=len(released["members"]),
                          chunks=len(released["ids"]), replay_ok=len(released["ids"]))
        except Exception as exc:  # noqa: BLE001 - rollback to previous generation on failed gate
            if pre:
                store.rollback(pre["gen"])
            store.log.log("release_failed", reason=f"{type(exc).__name__}:{exc}")
            raise
    store.update_task(tid, state="completed", succeeded=succeeded, failed=failed,
                      processed=len(cands), checkpoint={"published_gen": released["gen"] if released else None})
    return {"task_id": tid, "attempted": len(cands), "succeeded": succeeded, "failed": failed,
            "release": {"gen": released["gen"], "members": len(released["members"]),
                        "chunks": len(released["ids"])} if released else None,
            "budget": http.budget.as_dict(), "stop_reason": http.stop_reason}


def publish_pending(store: LStore, *, mode="hybrid"):
    """Publish all verified parse products not yet in the active release (batch gate)."""
    active = store.active()
    known = {d["artifact_id"] for d in active["members"]} if active else set()
    products = {}
    for row in store.db.execute("SELECT artifact_id, payload FROM parse_products WHERE status='parsed'"):
        if row["artifact_id"] not in known:
            products[row["artifact_id"]] = json.loads(row["payload"])
    if not products:
        return {"gen": active["gen"], "members": len(active["members"]),
                "chunks": len(active["ids"]), "added": 0} if active else None
    pre = active["gen"] if active else None
    try:
        released, _ = store.publish(products, mode=mode)
        replay = store.replay_all(released["gen"])
        if replay["failed"]:
            raise ImportProblem(f"Evidence replay gate failed: {replay['failed']}/{replay['total']}")
        with store.transaction():
            store.db.execute("""UPDATE candidates SET state='indexed' WHERE state='parsed'
                                AND source_record IN (
                                  SELECT v.source_record FROM artifacts a JOIN versions v USING(version_id)
                                  WHERE a.artifact_id IN (SELECT value FROM json_each(?))
                                )""", (json.dumps(list(products)),))
        store.log.log("batch_published", gen=released["gen"], added=len(products),
                      members=len(released["members"]), chunks=len(released["ids"]),
                      replay_ok=replay["ok"])
        return {"gen": released["gen"], "members": len(released["members"]),
                "chunks": len(released["ids"]), "added": len(products), "replay": replay}
    except Exception as exc:  # noqa: BLE001 - rollback on any gate failure
        if pre:
            store.rollback(pre)
        store.log.log("batch_publish_failed", reason=f"{type(exc).__name__}:{exc}")
        raise


def make_http(root: Path, **kwargs):
    budget = kwargs.pop("budget", None) or Budget()
    circuit = kwargs.pop("circuit", None) or CircuitBreaker()
    logger = kwargs.pop("logger", None) or JsonlLogger(root)
    kwargs.setdefault("min_interval", 0.35)  # respect NCBI E-utilities 3 req/s without API key
    return HttpClient(root, budget=budget, circuit=circuit, logger=logger, **kwargs)
