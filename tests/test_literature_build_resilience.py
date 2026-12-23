"""Offline resilience tests for the unattended literature build."""
from pathlib import Path
from unittest.mock import patch

import literature.build as build_mod
from literature.build import construct, chroma_available
from literature.europe_pmc import ImportProblem
from literature.registry import OWNER
from test_literature_pilot import article, jats
from test_research import Pilot


class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class RetrySource:
    """Synthetic Europe PMC source with configurable transient failures."""

    source = "offline-fixture"

    def __init__(self, records, failures=None, lookup_failures=None):
        self.records = {r.identifiers["pmcid"]: r for r in records}
        self.order = [r.identifiers["pmcid"] for r in records]
        self.data = {pmcid: jats(record) for pmcid, record in self.records.items()}
        self.requests = self.fulltext_requests = self.downloads = self.bytes_read = 0
        self.failures = dict(failures or {})
        self.lookup_failures = dict(lookup_failures or {})
        self.download_calls = {pmcid: 0 for pmcid in self.order}
        self.search_calls = 0

    def lookup(self, namespace, value):
        self.requests += 1
        match = [pmcid for pmcid, record in self.records.items()
                 if record.identifiers.get(namespace) == value]
        if not match:
            raise ImportProblem("Unknown fixture identifier", status="review")
        pmcid = match[0]
        if self.lookup_failures.get(pmcid, 0) > 0:
            self.lookup_failures[pmcid] -= 1
            raise ImportProblem("Europe PMC connection failed (ReadTimeout)", retryable=True)
        return self.records[pmcid]

    def download(self, record, limit, etag):
        self.requests += 1
        self.fulltext_requests += 1
        pmcid = record.identifiers["pmcid"]
        self.download_calls[pmcid] += 1
        if self.failures.get(pmcid, 0) > 0:
            self.failures[pmcid] -= 1
            raise ImportProblem("Europe PMC connection failed (ReadTimeout)", retryable=True)
        payload = self.data[pmcid]
        self.downloads += 1
        self.bytes_read += len(payload)
        return payload, f'"etag-{pmcid}"'

    def search_page(self, query, cursor="*"):
        self.search_calls += 1
        return list(self.records.values()), None


def records(*numbers):
    return [article(f"PMC{n}", title="siRNA therapeutic review") for n in numbers]


class RetryTests(Pilot):
    def test_transient_download_retried_with_backoff_until_success(self):
        client = RetrySource(records(80001, 80002), failures={"PMC80002": 2})
        clock = FakeTime()
        events = []
        stats = construct(self.lib, client, "retry-ok", 2, "fixture approved", Path("no-fixtures"),
                          max_attempts=3, retry_delay=2.0, retry_max_delay=10.0, hybrid=False,
                          sleep=clock.sleep, clock=clock.clock,
                          progress=lambda kind, **fields: events.append((kind, fields)))
        self.assertEqual(stats["total_indexed"], 2)
        self.assertEqual(stats["indexed_this_run"], 2)
        self.assertEqual(client.download_calls["PMC80002"], 3)
        self.assertEqual(stats["retry_waits"], 2)
        self.assertAlmostEqual(stats["waited_seconds"], 6.0)
        self.assertEqual(clock.sleeps, [2.0, 4.0])
        self.assertEqual(stats["stopped_reason"], "target_reached")
        kinds = [event[0] for event in events]
        self.assertIn("item", kinds)
        self.assertIn("retry", kinds)
        self.assertIn("publish", kinds)
        self.assertIn("done", kinds)

    def test_exhausted_candidate_does_not_block_later_candidates(self):
        client = RetrySource(records(80011, 80012, 80013), failures={"PMC80011": 99})
        clock = FakeTime()
        stats = construct(self.lib, client, "retry-exhaust", 3, "fixture approved",
                          Path("no-fixtures"), max_attempts=2, retry_delay=1.0, hybrid=False,
                          sleep=clock.sleep, clock=clock.clock)
        self.assertEqual(stats["total_indexed"], 2)
        self.assertEqual(client.download_calls["PMC80011"], 2)
        pmcids = {doc["identifiers"]["pmcid"] for doc in self.lib.catalog(OWNER)}
        self.assertEqual(pmcids, {"PMC80012", "PMC80013"})
        self.assertTrue(any("PMC80011" in failure for failure in stats["failures"]))
        self.assertNotEqual(stats["stopped_reason"], "target_reached")

    def test_circuit_breaker_stops_after_cooldown_probe_failure(self):
        client = RetrySource(records(80021, 80022),
                             lookup_failures={"PMC80021": 99, "PMC80022": 99})
        clock = FakeTime()
        stats = construct(self.lib, client, "circuit", 2, "fixture approved", Path("no-fixtures"),
                          max_attempts=5, retry_delay=0.0, circuit_threshold=2,
                          circuit_cooldown=10.0, hybrid=False,
                          sleep=clock.sleep, clock=clock.clock)
        self.assertEqual(stats["stopped_reason"], "circuit_open")
        self.assertTrue(stats["circuit_hard_stopped"])
        self.assertEqual(stats["total_indexed"], 0)
        # Two failures open the circuit, the single probe after cooldown fails.
        self.assertEqual(client.requests, 3)
        self.assertEqual(clock.sleeps, [10.0])

    def test_consecutive_download_timeouts_open_circuit_despite_good_lookups(self):
        client = RetrySource(records(80025, 80026, 80027, 80028),
                             failures={"PMC80025": 99, "PMC80026": 99, "PMC80027": 99, "PMC80028": 99})
        clock = FakeTime()
        stats = construct(self.lib, client, "circuit-dl", 4, "fixture approved", Path("no-fixtures"),
                          max_attempts=3, retry_delay=0.0, circuit_threshold=2,
                          circuit_cooldown=10.0, hybrid=False,
                          sleep=clock.sleep, clock=clock.clock)
        self.assertEqual(stats["stopped_reason"], "circuit_open")
        self.assertTrue(stats["circuit_hard_stopped"])
        # Two timeouts open the circuit; one probe after cooldown fails and hard-stops.
        self.assertEqual(client.download_calls["PMC80025"], 2)
        self.assertEqual(client.download_calls["PMC80026"], 1)
        self.assertEqual(client.download_calls["PMC80027"], 0)
        self.assertEqual(clock.sleeps, [10.0])

    def test_continues_after_partial_batch_and_reaches_later_batches(self):
        numbers = list(range(80031, 80043))  # 12 candidates: batch of 10 + batch of 2
        client = RetrySource(records(*numbers), failures={"PMC80031": 99})
        clock = FakeTime()
        stats = construct(self.lib, client, "multi-batch", 12, "fixture approved",
                          Path("no-fixtures"), max_attempts=2, retry_delay=1.0, hybrid=False,
                          sleep=clock.sleep, clock=clock.clock)
        self.assertEqual(stats["total_indexed"], 11)
        self.assertEqual(client.download_calls["PMC80031"], 2)
        self.assertIn("PMC80042", {doc["identifiers"]["pmcid"] for doc in self.lib.catalog(OWNER)})
        self.assertEqual(stats["stopped_reason"], "plan_exhausted")

    def test_max_new_caps_run_and_is_resumable(self):
        client = RetrySource(records(80051, 80052, 80053, 80054))
        clock = FakeTime()
        first = construct(self.lib, client, "capped", 4, "fixture approved", Path("no-fixtures"),
                          max_new=2, hybrid=False, clock=clock.clock, sleep=clock.sleep)
        self.assertEqual(first["total_indexed"], 2)
        self.assertEqual(first["parsed_this_run"], 2)
        self.assertEqual(first["stopped_reason"], "max_new_reached")
        second = construct(self.lib, client, "capped", 4, "fixture approved", Path("no-fixtures"),
                           max_new=2, hybrid=False, clock=clock.clock, sleep=clock.sleep)
        self.assertEqual(second["total_indexed"], 4)
        self.assertEqual(second["stopped_reason"], "target_reached")
        self.assertEqual(second["parsed_this_run"], 2)


class DowngradeGuardTests(Pilot):
    def test_build_refuses_missing_chroma_without_explicit_fallback(self):
        client = RetrySource(records(80061))
        with patch.object(build_mod, "chroma_available", return_value=False):
            with self.assertRaisesRegex(ImportProblem, "ChromaDB is unavailable"):
                construct(self.lib, client, "no-chroma", 1, "fixture approved", Path("no-fixtures"))
        self.assertEqual(client.requests, 0)
        self.assertIsNone(self.lib.active())

    def test_publish_refuses_hybrid_downgrade_then_allows_explicit(self):
        if not chroma_available():
            self.skipTest("chromadb not installed")
        hybrid = self.lib.publish([self.a], hybrid=True)
        b = self.add(80062)
        with self.assertRaisesRegex(ImportProblem, "downgrade"):
            self.lib.publish([b])
        self.assertEqual(self.lib.active(), hybrid)
        downgraded = self.lib.publish([b], allow_downgrade=True)
        self.assertEqual(downgraded["mode"], "fts_only")

    def test_build_explicit_fallback_marks_downgrade(self):
        if not chroma_available():
            self.skipTest("chromadb not installed")
        self.lib.publish([self.a], hybrid=True)
        client = RetrySource(records(80063))
        with patch.object(build_mod, "chroma_available", return_value=False):
            stats = construct(self.lib, client, "downgrade", 2, "fixture approved",
                              Path("no-fixtures"), allow_fts_fallback=True, hybrid=True,
                              progress=None)
        self.assertTrue(stats["mode_downgraded"])
        self.assertEqual(stats["index_mode"], "fts_only")
        self.assertEqual(stats["mode_requested"], "hybrid")
        self.assertEqual(stats["mode_published"], "fts_only")
