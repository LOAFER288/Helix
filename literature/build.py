"""Resume a bounded Europe PMC build in the private owner pilot.

Unattended mode: retries transient failures with backoff, stops through a
circuit breaker on repeated network failures, checkpoints after every step and
never publishes a silent FTS-only downgrade of an active hybrid index.
"""
import argparse
from dataclasses import asdict
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import re
import sys
import time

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


def chroma_available():
    try:
        return importlib.util.find_spec("chromadb") is not None
    except (ImportError, ValueError):
        return False


def stderr_progress(kind, **fields):
    detail = " ".join(f"{key}={value}" for key, value in fields.items()
                      if value is not None and value != "")
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] {kind}" + (f" {detail}" if detail else ""), file=sys.stderr, flush=True)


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


class CircuitBreaker:
    """Consecutive transient failures open the circuit; one probe after cooldown."""

    def __init__(self, threshold=3, cooldown=45.0, clock=time.monotonic):
        self.threshold = threshold
        self.cooldown = cooldown
        self.clock = clock
        self.failures = 0
        self.opened_at = None
        self.half_open = False
        self.hard_open = False

    def allow_request(self):
        if self.opened_at is None:
            return True
        if self.hard_open:
            return False
        if self.clock() - self.opened_at >= self.cooldown:
            self.half_open = True
            return True
        return False

    def record_success(self, fulltext):
        if self.opened_at is not None:
            if not self.half_open:
                return
            if not fulltext:
                # A lookup alone does not prove the fulltext path recovered.
                return
            self.failures = 0
            self.opened_at = None
            self.half_open = False
        elif fulltext:
            self.failures = 0

    def record_failure(self):
        self.failures += 1
        if self.opened_at is not None and self.half_open:
            # The single probe after cooldown failed: stay open until a later run.
            self.hard_open = True
            self.opened_at = self.clock()
            self.half_open = False
        elif self.opened_at is None and self.failures >= self.threshold:
            self.opened_at = self.clock()
            self.half_open = False


class Candidates:
    """Per-batch client view that enforces the shared circuit breaker."""

    def __init__(self, client, rows, circuit=None):
        self.client = client
        self.source = client.source
        self.rows = {r.identifiers["pmcid"]: r for r in rows}
        self.circuit = circuit

    def __getattr__(self, name):
        return getattr(self.client, name)

    def _guarded(self, fn, fulltext, *args, **kwargs):
        if self.circuit is not None and not self.circuit.allow_request():
            raise ImportProblem("Europe PMC circuit open; request withheld",
                                retryable=True, stop=True)
        try:
            result = fn(*args, **kwargs)
        except ImportProblem as exc:
            if exc.retryable and self.circuit is not None:
                self.circuit.record_failure()
                if self.circuit.opened_at is not None:
                    raise ImportProblem(str(exc), retryable=True, stop=True) from exc
            raise
        else:
            if self.circuit is not None:
                self.circuit.record_success(fulltext)
            return result

    def lookup(self, *args, **kwargs):
        return self._guarded(self.client.lookup, False, *args, **kwargs)

    def download(self, *args, **kwargs):
        return self._guarded(self.client.download, True, *args, **kwargs)


def atomic_report(path, data, registry):
    raw = json_text(data).encode("utf-8")
    if len(raw) > registry._space():
        raise ImportProblem("Construction report exceeds remaining space", stop=True)
    part = path.with_suffix(".part")
    part.write_bytes(raw)
    part.replace(path)


def construct(lib, client, run_id, target, basis, abstracts=REPO / "data" / "literature", *,
              max_attempts=3, retry_delay=5.0, retry_max_delay=60.0, max_minutes=0.0, max_new=0,
              circuit_threshold=3, circuit_cooldown=45.0, hybrid=True, allow_fts_fallback=False,
              sleep=time.sleep, clock=time.monotonic, progress=None):
    if not re.fullmatch(r"[A-Za-z0-9-]{1,35}", run_id) or not 1 <= target <= 120 or not basis.strip():
        raise ImportProblem("Specify a short run ID, target 1–120 and the local approval basis")
    if not 1 <= max_attempts <= 10 or not 0 <= max_minutes <= 1440 or not 0 <= max_new <= 120:
        raise ImportProblem("Retry, time budget or max-new arguments are outside the supported range")
    if not 0 <= retry_delay <= 3600 or not retry_delay <= retry_max_delay <= 3600:
        raise ImportProblem("Backoff delays are outside the supported range")
    if not 1 <= circuit_threshold <= 20 or not 0 <= circuit_cooldown <= 3600:
        raise ImportProblem("Circuit breaker arguments are outside the supported range")

    started = clock()
    deadline = started + max_minutes * 60 if max_minutes > 0 else None
    registry = lib.registry
    path = registry.manifests / f"build-{run_id}.json"

    def emit(kind, **fields):
        if progress is not None:
            progress(kind, **fields)

    # Refuse downgrade or an unsupported runtime before any network request or state change.
    active_before = lib.active()
    requested_hybrid = bool(hybrid)
    notes = []
    downgraded = False
    if hybrid and not chroma_available():
        if not allow_fts_fallback:
            raise ImportProblem(
                "ChromaDB is unavailable in this Python; refusing to publish an FTS-only index. "
                "Start through Start-LiteratureBuild.ps1 (or the Helix venv), or pass "
                "--allow-fts-fallback explicitly.")
        hybrid = False
        downgraded = bool(active_before and active_before["mode"] == "hybrid")
        notes.append("ChromaDB absent in this Python; explicit FTS-only fallback")
    elif not hybrid and active_before and active_before["mode"] == "hybrid" and not allow_fts_fallback:
        raise ImportProblem(
            "Refusing to downgrade an active hybrid index to FTS-only without --allow-fts-fallback")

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

    waited_seconds = 0.0
    retry_waits = 0
    wait_events = 0
    circuit = CircuitBreaker(circuit_threshold, circuit_cooldown, clock)
    progress_state = {"state": "running", "phase": "discovery", "total_indexed": None,
                      "target": target, "max_new": max_new}

    def snapshot(**extra):
        atomic_report(path, dict(basis=basis, target=target, discovery_steps=next_page, cursor=cursor,
                                 candidates=[asdict(r) for r in pool.values()],
                                 progress=dict(progress_state), **extra), registry)

    def wait_for(seconds, reason, **fields):
        nonlocal waited_seconds, retry_waits, wait_events
        if seconds <= 0:
            return True
        if deadline is not None and clock() + seconds > deadline:
            return False
        emit("wait", reason=reason, seconds=round(seconds, 2), **fields)
        sleep(seconds)
        waited_seconds += seconds
        wait_events += 1
        if reason in {"retry", "discovery_retry"}:
            retry_waits += 1
        return True

    emit("start", run_id=run_id, target=target, max_new=max_new, max_minutes=max_minutes,
         max_attempts=max_attempts, mode="hybrid" if hybrid else "fts_only",
         total_indexed=len(lib.catalog(OWNER)))

    discovery_failed = False
    stopped_reason = None
    for step, (query, page) in enumerate(tasks[next_page:], next_page):
        if deadline is not None and clock() >= deadline:
            stopped_reason = "time_budget"
            break
        if page == 0:
            cursor = "*"
        if cursor is not None:
            tries = 0
            while True:
                try:
                    rows, cursor = client.search_page(query + " AND OPEN_ACCESS:Y", cursor)
                    break
                except ImportProblem as exc:
                    tries += 1
                    if exc.retryable and tries < max_attempts:
                        delay = min(retry_max_delay, retry_delay * (2 ** (tries - 1)))
                        if not wait_for(delay, reason="discovery_retry", step=step):
                            stopped_reason = "time_budget"
                            break
                        continue
                    failures.append(str(exc))
                    discovery_failed = True
                    stopped_reason = "discovery_failed"
                    break
            if stopped_reason:
                break
            for row in rows:
                pool.setdefault(row.source_record, row)
        next_page = step + 1
        emit("discovery", step=next_page, steps=len(tasks), candidates=len(pool))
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

    acquired, parsed, indexed, items = {}, [], [], {}
    existing = {d["work_id"] for d in lib.catalog(OWNER)}
    total = len(existing)
    start_total = total
    run_limit = min(target, start_total + max_new) if max_new else target
    seen_works = set(existing)
    total_attempts = 0
    circuit_open_announced = False

    if not discovery_failed and not stopped_reason:
        for start in range(0, len(plan), 10):
            if stopped_reason:
                break
            if total >= run_limit:
                break
            if deadline is not None and clock() >= deadline:
                stopped_reason = "time_budget"
                break
            group = plan[start:start+10]
            batch_id = f"build-{run_id}-{start//10}"
            try:
                prior_report = registry.batch_report(batch_id)
                seen_attempts = {row["member"]: row["attempts"] for row in prior_report["items"]}
            except ImportProblem:
                seen_attempts = {}
            attempts_run = {f"pmcid:{pmc}": 0 for pmc in group}
            round_no = 0
            while True:
                if total >= run_limit:
                    break
                if deadline is not None and clock() >= deadline:
                    stopped_reason = "time_budget"
                    break
                if circuit.opened_at is not None and not circuit.hard_open:
                    remaining = circuit.opened_at + circuit.cooldown - clock()
                    if remaining > 0:
                        if not wait_for(remaining, reason="circuit_cooldown"):
                            stopped_reason = "time_budget"
                            break
                        emit("circuit", state="probe")
                skip = {member for member in attempts_run if attempts_run[member] >= max_attempts}
                active_members = [f"pmcid:{pmc}" for pmc in group if f"pmcid:{pmc}" not in skip]
                if not active_members:
                    break
                rows = [unique[member.split(":", 1)[1]] for member in active_members]
                client_view = Candidates(client, rows, circuit=circuit)
                emit("batch", batch_id=batch_id, members=len(active_members), total_indexed=total,
                     target=target)
                try:
                    report = registry.import_batch(batch_id, [("pmcid", pmc) for pmc in group],
                                                   client_view, skip_members=skip)
                except ImportProblem as exc:
                    failures.append(str(exc))
                    stopped_reason = "registry_error"
                    break
                attempted = []
                for item in report["items"]:
                    member = item["member"]
                    delta = item["attempts"] - seen_attempts.get(member, 0)
                    if delta > 0:
                        attempts_run[member] = attempts_run.get(member, 0) + delta
                        total_attempts += delta
                        seen_attempts[member] = item["attempts"]
                        attempted.append(item)
                    items[(batch_id, member)] = item
                for item in report["items"]:
                    aid = item["artifact_id"]
                    if not aid or aid in acquired:
                        continue
                    try:
                        row = lib.store.source(aid)
                        acquired[aid] = item["member"]
                        if row["work_id"] in seen_works or total >= run_limit:
                            continue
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
                for item in attempted:
                    emit("item", member=item["member"], outcome=item["outcome"],
                         attempts=item["attempts"], reason=item["reason"],
                         total_indexed=total)
                if circuit.hard_open:
                    stopped_reason = "circuit_open"
                    emit("circuit", state="open", stopped=True)
                    break
                if circuit.opened_at is not None:
                    if not circuit_open_announced:
                        emit("circuit", state="open", consecutive_failures=circuit.failures)
                        circuit_open_announced = True
                elif circuit_open_announced:
                    emit("circuit", state="closed")
                    circuit_open_announced = False
                retryable = [item for item in report["items"]
                             if item["outcome"] == "failed" and item["retryable"]
                             and attempts_run.get(item["member"], 0) < max_attempts]
                if not retryable or total >= run_limit:
                    break
                round_no += 1
                delay = min(retry_max_delay, retry_delay * (2 ** (round_no - 1))) if retry_delay else 0.0
                if circuit.opened_at is not None:
                    delay = max(delay, circuit.opened_at + circuit.cooldown - clock())
                emit("retry", batch_id=batch_id, pending=len(retryable), round=round_no,
                     delay=round(max(delay, 0.0), 2))
                if not wait_for(max(delay, 0.0), reason="retry", batch_id=batch_id):
                    stopped_reason = "time_budget"
                    break
            progress_state.update(phase="acquiring", total_indexed=total,
                                  stopped_reason=stopped_reason)
            snapshot(plan=plan)

    published = None
    if parsed:
        progress_state.update(phase="publishing", total_indexed=total)
        try:
            published = lib.publish(parsed, hybrid=hybrid, allow_downgrade=allow_fts_fallback)
            indexed = [d["artifact_id"] for d in published["members"] if d["artifact_id"] in parsed]
            emit("publish", generation=published["gen"], mode=published["mode"],
                 chunks=len(published["ids"]), total_indexed=total)
        except (ValueError, OSError, RuntimeError) as exc:
            failures.append(f"Publish: {type(exc).__name__}: {exc}")
            if stopped_reason is None:
                stopped_reason = "publish_failed"
    if stopped_reason is None:
        if total >= target:
            stopped_reason = "target_reached"
        elif max_new and total >= run_limit:
            stopped_reason = "max_new_reached"
        else:
            stopped_reason = "plan_exhausted"

    for item in items.values():
        if item["outcome"] == "failed" and item.get("reason"):
            entry = f"{item['member']}: {item['reason']}"
            if entry not in failures:
                failures.append(entry)

    active = lib.catalog(OWNER)
    active_pmcids = {d["identifiers"].get("pmcid") for d in active}
    active_release = lib.active()
    stats = dict(candidate_count=len(pool), relevant_count=len(relevant), eligible_count=len(unique),
                 candidate_metadata_without_index=sum(r.identifiers.get("pmcid") not in active_pmcids
                                                      for r in relevant),
                 abstracts_retained=old_count, prior_abstract_titles_selected=len(pmids),
                 metadata_license_rejected=sum(bool(r.license_basis) and not normalize_license(r.license_basis)
                                               for r in relevant),
                 license_rejected=sum(i["outcome"] == "license_denied" for i in items.values()),
                 review_count=sum(i["outcome"] == "review" for i in items.values()),
                 registered_this_run=len(acquired), parsed_this_run=len(parsed), indexed_this_run=len(indexed),
                 total_indexed=len(active), failures=failures, requests=client.requests,
                 fulltext_requests=client.fulltext_requests, downloads=client.downloads,
                 bytes_received=client.bytes_read, cache_hits=sum(i["cache_hits"] for i in items.values()),
                 seconds=round(clock()-started, 3), storage_bytes=storage_bytes(registry.root),
                 model_api_calls=0, model_cost=0,
                 mode_requested="hybrid" if requested_hybrid else "fts_only",
                 mode_published=published["mode"] if published else None,
                 index_mode=active_release["mode"] if active_release else None,
                 mode_downgraded=downgraded, notes=notes, stopped_reason=stopped_reason,
                 attempts_this_run=total_attempts, retry_waits=retry_waits, wait_events=wait_events,
                 waited_seconds=round(waited_seconds, 3),
                 circuit_open=circuit.opened_at is not None, circuit_hard_stopped=circuit.hard_open,
                 max_new=max_new, max_minutes=max_minutes, max_attempts=max_attempts,
                 remaining_to_target=max(0, target - len(active)))
    progress_state.update(state="finished", phase="done", total_indexed=len(active),
                          stopped_reason=stopped_reason)
    snapshot(plan=plan, summary=stats, batches=list(items.values()))
    emit("done", run_id=run_id, total_indexed=len(active), target=target,
         indexed_this_run=len(indexed), stopped_reason=stopped_reason,
         started_indexed=start_total, mode=stats["index_mode"],
         failures=len(failures), seconds=stats["seconds"])
    return stats


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("--target", type=int, default=50)
    parser.add_argument("--basis", required=True, help="Owner approval for local-only indexing of verified articles")
    parser.add_argument("--max-attempts", type=int, default=3, help="Per-candidate attempt cap in this run")
    parser.add_argument("--retry-delay", type=float, default=5.0, help="Base backoff seconds")
    parser.add_argument("--retry-max-delay", type=float, default=60.0, help="Maximum backoff seconds")
    parser.add_argument("--max-minutes", type=float, default=90.0, help="Wall-clock budget; 0 disables")
    parser.add_argument("--max-new", type=int, default=0, help="Cap newly indexed articles this run; 0 = up to target")
    parser.add_argument("--circuit-threshold", type=int, default=3, help="Consecutive transient failures to open")
    parser.add_argument("--circuit-cooldown", type=float, default=45.0, help="Seconds before a probe request")
    parser.add_argument("--connect-timeout", type=float, default=10.0)
    parser.add_argument("--read-timeout", type=float, default=45.0)
    parser.add_argument("--fts-only", action="store_true", help="Explicitly skip vector index (not for hybrid builds)")
    parser.add_argument("--allow-fts-fallback", action="store_true",
                        help="Explicitly allow FTS-only when ChromaDB is missing or downgrading")
    parser.add_argument("--quiet", action="store_true", help="Suppress progress lines on stderr")
    args = parser.parse_args(argv)
    progress = None if args.quiet else stderr_progress
    try:
        with open_library() as lib:
            result = construct(
                lib, EuropePMC(connect_timeout=args.connect_timeout, read_timeout=args.read_timeout),
                args.run_id, args.target, args.basis, max_attempts=args.max_attempts,
                retry_delay=args.retry_delay, retry_max_delay=args.retry_max_delay,
                max_minutes=args.max_minutes, max_new=args.max_new,
                circuit_threshold=args.circuit_threshold, circuit_cooldown=args.circuit_cooldown,
                hybrid=not args.fts_only, allow_fts_fallback=args.allow_fts_fallback, progress=progress)
    except (ImportProblem, OSError) as exc:
        print(json_text({"error": str(exc)}))
        return 2
    print(json_text(result))
    return 0 if result["total_indexed"] >= args.target else 2


if __name__ == "__main__":
    raise SystemExit(main())
