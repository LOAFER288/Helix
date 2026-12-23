"""Resume a bounded Europe PMC build in the private owner pilot."""
import argparse
import importlib.util
from dataclasses import asdict
import json
from pathlib import Path
import re
from time import monotonic

from literature.europe_pmc import Article, ImportProblem, EuropePMC, normalize_license
from literature.registry import OWNER, REPO, json_text, storage_bytes
from literature.research import open_library

TOPICS = (
    'TITLE:siRNA AND (TITLE:prediction OR TITLE:efficacy OR TITLE:off-target OR TITLE:dataset)',
    'TITLE:siRNA AND (TITLE:therapeutics OR TITLE:silencing OR TITLE:modifications)',
    '(TITLE:"small interfering RNA" OR TITLE:siRNA) AND (TITLE:drug OR TITLE:therapy OR TITLE:clinical)',
    'TITLE:RNA AND (TITLE:"language model" OR TITLE:"foundation model")',
    'TITLE:siRNA AND (TITLE:review OR TITLE:database OR TITLE:clinical OR TITLE:approved)',
)
RELEVANT = re.compile(r"siRNA|small interfering RNA|short interfering RNA|RNA (?:language|foundation) model", re.I)
OUTSIDE = re.compile(r"virus|viral|bacteri|pathogen|influenza|sars|hiv|hepatitis|coronavirus|mosquito|insect", re.I)


def prior_abstracts(directory):
    paths = sorted(Path(directory).glob("*.md"))
    ids = []
    for path in paths:
        if not path.stem.isascii() or not path.stem.isdigit():
            continue
        title = next((line for line in path.read_text("utf-8").splitlines()[:16]
                      if line.startswith(("title:", "# "))), "")
        if RELEVANT.search(title) and not OUTSIDE.search(title):
            ids.append(path.stem)
    return len(paths), ids


class Candidates:
    def __init__(self, client, rows):
        self.client = client
        self.source = client.source
        self.rows = {r.identifiers["pmcid"]: r for r in rows}
        self.read_timeouts = 0

    def __getattr__(self, name):
        return getattr(self.client, name)

    def lookup(self, namespace, value):
        return self.rows[value]

    def download(self, *args, **kwargs):
        try:
            response = self.client.download(*args, **kwargs)
        except ImportProblem as exc:
            if "ReadTimeout" in str(exc):
                self.read_timeouts += 1
                raise ImportProblem(str(exc), retryable=True, stop=self.read_timeouts >= 2) from exc
            raise
        self.read_timeouts = 0
        return response


def atomic_report(path, data, registry):
    raw = json_text(data).encode("utf-8")
    if len(raw) > registry._space():
        raise ImportProblem("Construction report exceeds remaining space", stop=True)
    part = path.with_suffix(".part")
    part.write_bytes(raw)
    part.replace(path)


def construct(lib, client, run_id, target, basis, abstracts=REPO / "data" / "literature"):
    if not re.fullmatch(r"[A-Za-z0-9-]{1,35}", run_id) or not 1 <= target <= 120 or not basis.strip():
        raise ImportProblem("Specify a short run ID, target 1–120 and the local approval basis")
    started = monotonic()
    registry = lib.registry
    path = registry.manifests / f"build-{run_id}.json"
    old_count, pmids = prior_abstracts(abstracts)
    pool = {}
    failures = []
    previous = {}
    if path.exists():
        previous = json.loads(path.read_text("utf-8"))
        if (previous["basis"], previous["target"]) != (basis, target):
            raise ImportProblem("Resume with the original target and approval basis")
        pool = {r["source_record"]: Article(**r) for r in previous["candidates"]}
    queries = [f'({" OR ".join("EXT_ID:"+p for p in pmids[i:i+10])}) AND SRC:MED'
               for i in range(0, len(pmids), 10)]
    queries += list(TOPICS)
    next_page = previous.get("discovery_steps", 0)
    tasks = [(q, 0) for q in queries[:len(queries)-len(TOPICS)]]
    tasks += [(q, i) for q in TOPICS for i in range(4)]
    cursor = previous.get("cursor", "*")

    def snapshot(**extra):
        atomic_report(path, dict(basis=basis, target=target, discovery_steps=next_page, cursor=cursor,
                                 candidates=[asdict(r) for r in pool.values()], **extra), registry)

    for step, (query, page) in enumerate(tasks[next_page:], next_page):
        if page == 0:
            cursor = "*"
        if cursor is not None:
            try:
                rows, cursor = client.search_page(query + " AND OPEN_ACCESS:Y", cursor)
            except ImportProblem as exc:
                failures.append(str(exc))
                break
            for row in rows:
                pool.setdefault(row.source_record, row)
        next_page = step + 1
        snapshot()
    def eligible(r):
        return (r.open_access and r.url and r.identifiers.get("pmcid") and normalize_license(r.license_basis)
                and r.academic_status == "no_notice_in_metadata" and r.version_type == "published")

    relevant = [r for r in pool.values() if RELEVANT.search(r.title) and not OUTSIDE.search(r.title)]
    direct = [r for r in relevant if eligible(r)]
    unique = {}
    seen_doi = set()
    for row in direct:
        doi = row.identifiers.get("doi")
        if row.identifiers["pmcid"] in unique or doi and doi in seen_doi:
            continue
        unique[row.identifiers["pmcid"]] = row
        if doi:
            seen_doi.add(doi)

    # Freeze the request plan after the first ingest. Registry journals completed
    # members by batch ID, including partial batches.
    if previous.get("plan"):
        plan = previous["plan"]
    else:
        plan = list(unique)
    snapshot(plan=plan)
    acquired, parsed, indexed, items = {}, [], [], []
    original = lib.active()
    existing = {d["work_id"] for d in lib.catalog(OWNER)}
    total = len(existing)
    seen_works = set(existing)
    if not failures:
        client_view = Candidates(client, [unique[p] for p in plan])
        for start in range(0, len(plan), 10):
            if total >= target:
                break
            group = plan[start:start+10]
            identifier = f"build-{run_id}-{start//10}"
            report = registry.import_batch(identifier, [("pmcid", pmc) for pmc in group], client_view)
            items.extend(report["items"])
            for item in report["items"]:
                aid = item["artifact_id"]
                if not aid or aid in acquired:
                    continue
                row = lib.store.source(aid)
                acquired[aid] = item["member"]
                if row["work_id"] in seen_works or total >= target:
                    continue
                try:
                    try:
                        lib.store.authorization(row)
                    except ImportProblem:
                        lib.store.authorize(aid, row["sha256"], basis)
                    try:
                        lib.check(aid, "local_index", OWNER)
                    except ImportProblem:
                        lib.decide(aid, row["sha256"], basis)
                    doc = lib.member(aid)
                    # Exercise the exact passage constructor before the one-shot release.
                    lib.prepare(doc)
                    parsed.append(aid)
                    seen_works.add(row["work_id"])
                    total += 1
                except (ValueError, OSError) as exc:
                    failures.append(f"{item['member']} parse/index: {type(exc).__name__}")
            if report["state"] in {"partial", "paused"}:
                failures.extend(item["reason"] for item in report["items"] if item["reason"] and item["retryable"])
                break
    if parsed:
        try:
            hybrid = bool(original and original["mode"] == "hybrid" and
                          importlib.util.find_spec("chromadb"))
            if original and original["mode"] == "hybrid" and not hybrid:
                failures.append("ChromaDB absent in this Python; publishing FTS-only")
            m = lib.publish(parsed, hybrid=hybrid)
            indexed = [d["artifact_id"] for d in m["members"] if d["artifact_id"] in parsed]
        except (ValueError, OSError, RuntimeError) as exc:
            failures.append(f"Publish: {type(exc).__name__}: {exc}")
    active = lib.catalog(OWNER)
    active_pmcids = {d["identifiers"].get("pmcid") for d in active}
    stats = dict(candidate_count=len(pool), relevant_count=len(relevant), eligible_count=len(unique),
                 candidate_metadata_without_index=sum(r.identifiers.get("pmcid") not in active_pmcids
                                                      for r in relevant),
                 abstracts_retained=old_count, prior_abstract_titles_selected=len(pmids),
                 metadata_license_rejected=sum(bool(r.license_basis) and not normalize_license(r.license_basis)
                                               for r in relevant),
                 license_rejected=sum(i["outcome"] == "license_denied" for i in items),
                 review_count=sum(i["outcome"] == "review" for i in items),
                 registered_this_run=len(acquired), parsed_this_run=len(parsed), indexed_this_run=len(indexed),
                 total_indexed=len(active), failures=failures, requests=client.requests,
                 fulltext_requests=client.fulltext_requests, downloads=client.downloads,
                 bytes_received=client.bytes_read, cache_hits=sum(i["cache_hits"] for i in items),
                 seconds=round(monotonic()-started, 3), storage_bytes=storage_bytes(registry.root),
                 model_api_calls=0, model_cost=0)
    snapshot(plan=plan, summary=stats, batches=items)
    return stats



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("--target", type=int, default=50)
    parser.add_argument("--basis", required=True, help="Owner approval for local-only indexing of verified articles")
    args = parser.parse_args()
    with open_library() as lib:
        result = construct(lib, EuropePMC(), args.run_id, args.target, args.basis)
    print(json_text(result))
    return 0 if result["total_indexed"] >= args.target else 2


if __name__ == "__main__":
    raise SystemExit(main())
