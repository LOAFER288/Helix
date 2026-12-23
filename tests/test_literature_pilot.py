"""Phase 7.1 fixtures. These records are synthetic and never use network."""

from contextlib import closing, redirect_stdout
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import requests

from literature.europe_pmc import (
    BASE, Article, EuropePMC, ImportProblem, normalize_license, verify_artifact,
)
from literature.cli import main
from literature.registry import ADMIN_RESERVE, Registry, storage_bytes


def article(pmcid="PMC70001", **overrides):
    defaults = dict(
        identifiers={"pmcid": pmcid, "pmid": pmcid[3:], "doi": f"10.5555/{pmcid.lower()}"},
        source_record=f"MED:{pmcid[3:]}", version_key=f"MED:{pmcid[3:]}:", version_type="published",
        date="2026-01-01", academic_status="no_notice_in_metadata", title="Synthetic paper",
        authors="Fixture Author", year="2026", license_basis="cc by", open_access=True,
        url=f"{BASE}/{pmcid}/fullTextXML",
    )
    return Article(**(defaults | overrides))


def jats(record, body="Synthetic body.", license_url="https://creativecommons.org/licenses/by/4.0/"):
    pmcid = record.identifiers["pmcid"]
    return (f'<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>'
            f'<article-id pub-id-type="pmc">{pmcid[3:]}</article-id>'
            '<title-group><article-title>Synthetic paper</article-title></title-group>'
            f'<permissions><license xlink:href="{license_url}"/></permissions></article-meta></front>'
            f'<body><sec><p>{body}</p></sec></body></article>').encode()


class FixtureSource:
    source = "offline-fixture"

    def __init__(self, record, data=None):
        self.entries = {record.identifiers["pmcid"]: record}
        self.record = record
        self.data = data if data is not None else jats(record)
        self.etag = '"one"'
        self.requests = self.fulltext_requests = self.downloads = self.bytes_read = 0
        self.fail = {}

    def lookup(self, namespace, value):
        self.requests += 1
        if value in self.fail:
            raise self.fail[value]
        return next(row for row in self.entries.values() if row.identifiers[namespace] == value)

    def download(self, record, limit, etag):
        self.requests += 1
        self.fulltext_requests += 1
        if etag and etag == self.etag:
            return None, etag
        self.downloads += 1
        self.bytes_read += len(self.data)
        return self.data, self.etag


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(self.sandbox.cleanup)
        self.root = Path(self.sandbox.name) / "pilot"
        self.root.mkdir()
        self.registry = Registry(self.root, access_check=lambda path: None)
        self.addCleanup(self.registry.close)
        self.record = article()
        self.source = FixtureSource(self.record)
        self.counter = 0

    def run_import(self, *ids, batch=None):
        self.counter += 1
        return self.registry.import_batch(batch or f"batch-{self.counter}",
                                          ids or (("pmcid", "PMC70001"),), self.source)

    def items(self, table):
        return [dict(row) for row in self.registry.db.execute(f"SELECT * FROM {table}")]

    def test_register_and_restore_manifest(self):
        report = self.run_import(batch="initial")
        item = report["items"][0]
        original = self.items("artifacts")[0]
        self.assertEqual((report["state"], item["outcome"]), ("complete", "added"))
        self.assertEqual(item["artifact_id"], original["artifact_id"])
        self.assertEqual(item["sha256"], original["sha256"])
        self.assertEqual(original["integrity_status"], "verified")
        self.assertEqual(original["availability"], "registered")
        self.assertEqual((self.root / original["storage_path"]).read_bytes(), self.source.data)
        self.assertEqual(self.items("works")[0]["title"], self.record.title)
        self.assertEqual(json.loads((self.root / "manifests/initial.json").read_text())["actual_members"],
                         ["pmcid:PMC70001"])

    def test_doi_pmid_pmcid_share_work_version_and_artifact(self):
        for key, value in self.record.identifiers.items():
            self.run_import((key, value.upper()))
        self.assertEqual(len(self.items("works")), 1)
        self.assertEqual(len(self.items("versions")), 1)
        self.assertEqual(len(self.items("artifacts")), 1)
        self.assertEqual(len(self.items("external_identifiers")), 3)

    def test_versions_share_explicit_work_and_keep_separate_identity(self):
        preprint = replace(self.record, work_key="linked-paper", version_type="preprint")
        self.source.entries = {"PMC70001": preprint}
        self.run_import()
        revised = article("PMC70002", work_key="linked-paper", version_type="revision")
        self.source.entries["PMC70002"] = revised
        self.source.etag = '"two"'
        self.source.data = jats(revised)
        self.run_import(("pmcid", "PMC70002"))
        self.assertEqual(len(self.items("works")), 1)
        self.assertEqual({row["version_type"] for row in self.items("versions")}, {"preprint", "revision"})
        self.assertEqual(len(self.items("artifacts")), 2)

    def test_same_version_pdf_and_xml(self):
        self.run_import()
        self.source.entries["PMC70001"] = replace(self.record, format="pdf", url=BASE + "/fixture.pdf",
                                                   license_basis="CC BY 4.0")
        self.source.data = b"%PDF-1.4\nsynthetic container\n%%EOF\n"
        self.run_import()
        self.assertEqual(len(self.items("versions")), 1)
        self.assertEqual({row["format"] for row in self.items("artifacts")}, {"pdf", "xml"})

    def test_conditional_cache_and_completed_replay(self):
        self.run_import(batch="replay")
        manifest = self.root / "manifests/replay.json"
        mtime = manifest.stat().st_mtime_ns
        counters = (self.source.requests, self.source.fulltext_requests)
        self.run_import(batch="replay")
        self.assertEqual(counters, (self.source.requests, self.source.fulltext_requests))
        self.assertEqual(mtime, manifest.stat().st_mtime_ns)
        report = self.run_import()
        self.assertEqual(report["items"][0]["cache_hits"], 1)
        self.assertEqual(self.source.downloads, 1)

    def test_replacement_preserves_original(self):
        self.run_import()
        before = self.items("artifacts")[0]
        self.source.etag = '"new"'
        self.source.data = jats(self.record, "Changed.")
        report = self.run_import()
        self.assertEqual(report["items"][0]["outcome"], "updated")
        self.assertEqual(len(self.items("artifacts")), 2)
        self.assertEqual(self.items("artifacts")[0], before)

    def test_identical_bytes_share_blob_without_merging_sources(self):
        self.run_import()
        self.source.entries["PMC70001"] = replace(self.record, url=BASE + "/other-format-source")
        self.run_import()
        self.assertEqual(len(list(self.root.joinpath("artifacts").iterdir())), 1)
        self.assertEqual(len(self.items("artifacts")), 2)
        self.assertEqual(len(self.items("licenses")), 2)

    def test_missing_or_changed_license_denies_even_when_cached(self):
        self.run_import()
        self.source.entries["PMC70001"] = replace(self.record, license_basis="")
        report = self.run_import()
        self.assertEqual(report["items"][0]["outcome"], "license_denied")
        self.assertEqual(self.source.fulltext_requests, 1)
        revision = self.items("licenses")[-1]
        self.assertEqual(revision["revision"], 2)
        self.assertFalse(any(json.loads(revision["operations"]).values()))

    def test_local_only_scope_records_deny_for_all_external_use(self):
        self.run_import()
        policies = json.loads(self.items("licenses")[0]["operations"])
        self.assertTrue(all(policies[key] for key in ("acquire", "store", "integrity_check", "register")))
        for key in ("external_llm", "external_embedding", "web_display", "qa_log", "file_download", "export"):
            self.assertFalse(policies[key], key)

    def test_partial_and_resume_keep_previous_members(self):
        self.run_import()
        new = article("PMC70002")
        self.source.entries["PMC70002"] = new
        self.source.data = jats(new)
        self.source.fail["PMC70001"] = ImportProblem("temporary failure", retryable=True)
        members = (("pmcid", "PMC70002"), ("pmcid", "PMC70001"))
        report = self.run_import(*members, batch="partial")
        self.assertEqual(report["state"], "partial")
        self.assertEqual(len(self.items("artifacts")), 2)
        self.source.fail.clear()
        final = self.run_import(*members, batch="partial")
        self.assertEqual(final["state"], "complete")
        self.assertEqual([item["attempts"] for item in final["items"]], [1, 2])
        self.assertEqual(len(self.items("artifacts")), 2)

    def test_interruption_leaves_batch_resumable(self):
        self.source.fail["PMC70002"] = KeyboardInterrupt()
        members = (("pmcid", "PMC70001"), ("pmcid", "PMC70002"))
        with self.assertRaises(KeyboardInterrupt):
            self.run_import(*members, batch="interrupt")
        self.assertEqual(self.registry.batch_report("interrupt")["state"], "running")
        self.assertEqual(len(self.items("artifacts")), 1)
        second = article("PMC70002")
        self.source.fail.clear()
        self.source.entries["PMC70002"] = second
        self.source.data = jats(second)
        final = self.run_import(*members, batch="interrupt")
        self.assertEqual(final["state"], "complete")
        self.assertEqual(self.source.downloads, 2)

    def test_no_fulltext_and_invalid_files(self):
        self.source.entries["PMC70001"] = replace(self.record, url="")
        self.assertEqual(self.run_import()["items"][0]["outcome"], "skipped")
        self.source.entries["PMC70001"] = self.record
        snippets = (
            b"<html><body>Sign in</body></html>",
            jats(self.record).split(b"<body>")[0] + b"</article>",
            jats(article("PMC99999")),
            jats(self.record, license_url="https://creativecommons.org/licenses/by-nc/4.0/"),
        )
        for snippet in snippets:
            with self.subTest(data=snippet[:50]):
                self.source.data = snippet
                self.assertIn(self.run_import()["items"][0]["outcome"], {"review", "failed"})
                self.assertFalse(list((self.root / "artifacts").iterdir()))

    def test_single_file_limit_stops_batch(self):
        self.registry.artifact_limit = 64
        report = self.run_import(("pmcid", "PMC70001"), ("pmcid", "PMC70002"))
        self.assertEqual(report["state"], "paused")
        self.assertEqual(report["items"][1]["outcome"], "pending")
        self.assertFalse(self.items("artifacts"))

    def test_total_limit_counts_logs_and_stops_before_download(self):
        (self.root / "logs").mkdir()
        (self.root / "logs" / "prior.log").write_bytes(b"x" * 100)
        self.registry.storage_limit = ADMIN_RESERVE + storage_bytes(self.root) + 128 * 1024
        self.source.data = jats(self.record, "x" * (256 * 1024))
        report = self.run_import()
        item = report["items"][0]
        self.assertEqual(item["outcome"], "failed")
        self.assertTrue(item["retryable"])
        self.assertIn("storage limit", item["reason"])
        self.assertFalse(self.items("artifacts"))

    def test_unimplemented_modes_and_batch_conflicts(self):
        self.run_import(batch="stable")
        for mode in ("snapshot", "delete"):
            with self.assertRaisesRegex(ImportProblem, "incremental"):
                self.registry.import_batch("unsupported", [("pmcid", "PMC70001")], self.source, mode=mode)
        with self.assertRaisesRegex(ImportProblem, "different scope"):
            self.run_import(("pmcid", "PMC70002"), batch="stable")

    def test_registry_does_not_touch_legacy_sibling_and_rejects_repo_root(self):
        old = self.root.parent / "data" / "literature"
        old.mkdir(parents=True)
        existing = old / "old.md"
        existing.write_bytes(b"legacy")
        self.run_import()
        self.assertEqual(list(old.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b"legacy")
        with self.assertRaisesRegex(ImportProblem, "independent"):
            Registry(Path(__file__).resolve().parent / ("no-write-" + uuid4().hex))

    def test_directory_access_guard_before_database_creation(self):
        blocked = self.root.parent / "blocked"
        blocked.mkdir()
        with self.assertRaisesRegex(ImportProblem, "denied"):
            Registry(blocked, access_check=Mock(side_effect=ImportProblem("ACL denied")))
        self.assertFalse((blocked / "registry.sqlite3").exists())

    def test_plain_directory_does_not_require_path_is_junction(self):
        guard = Mock()
        with patch.object(type(self.root), "is_junction", None, create=True):
            with closing(Registry(self.root, access_check=guard)) as opened:
                self.assertEqual(opened.root, self.root.resolve())
        guard.assert_called_once_with(self.root.resolve())

    @unittest.skipUnless(os.name == "nt", "Windows filesystem attributes")
    def test_windows_reparse_flag_rejected_before_resolve_or_acl(self):
        attributes = Mock(return_value=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with patch("literature.registry.ctypes.WinDLL",
                   return_value=Mock(GetFileAttributesW=attributes)), \
                patch.object(type(self.root), "resolve") as resolve:
            guard = Mock()
            with self.assertRaisesRegex(ImportProblem, "reparse point"):
                Registry(self.root, access_check=guard)
        resolve.assert_not_called()
        guard.assert_not_called()

    def test_cli_import_and_report_on_private_registry(self):
        guard = Mock()
        path_args = ["--root", str(self.root)]
        capture = io.StringIO()
        with patch("literature.cli.Registry", side_effect=lambda path: Registry(path, access_check=guard)):
            with redirect_stdout(capture):
                self.assertEqual(main(path_args + ["import", "cli-test", "pmcid:PMC70001"],
                                      client_factory=lambda: self.source), 0)
                self.assertEqual(main(path_args + ["report", "cli-test"],
                                      client_factory=Mock(side_effect=AssertionError("network"))), 0)
        imported, reported = map(json.loads, capture.getvalue().splitlines())
        self.assertEqual(imported["items"][0]["outcome"], "added")
        self.assertEqual(imported["items"], reported["items"])
        self.assertEqual(guard.call_count, 2)


class TransportTests(unittest.TestCase):
    def test_transport_is_mock_only_and_redirects_are_rejected(self):
        session = MagicMock()
        response = MagicMock(status_code=302)
        session.get.return_value.__enter__.return_value = response
        client = EuropePMC(session)
        with patch.object(requests.sessions.Session, "send", side_effect=AssertionError("network")) as send:
            with self.assertRaisesRegex(ImportProblem, "HTTP 302"):
                client.search("siRNA")
            send.assert_not_called()
        session.get.assert_called_once()
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])

    def test_exact_lookup_filters_unrelated_records(self):
        session = MagicMock()
        response = MagicMock(status_code=200)
        rows = [
            dict(id="70002", source="MED", pmid="70002", pmcid="PMC70002", doi="10.5555/other"),
            dict(id="70001", source="MED", pmid="70001", pmcid="PMC70001", doi="10.5555/target",
                 license="cc by", isOpenAccess="Y"),
        ]
        response.headers = {}
        response.iter_content.return_value = [json.dumps({"resultList": {"result": rows}}).encode()]
        session.get.return_value.__enter__.return_value = response
        found = EuropePMC(session).lookup("doi", "https://doi.org/10.5555/TARGET")
        self.assertEqual(found.identifiers["pmcid"], "PMC70001")
        self.assertEqual(found.license_basis, "cc by")

    def test_streaming_limit_triggers_before_full_download(self):
        session = MagicMock()
        response = MagicMock(status_code=200)
        response.headers = {}
        response.iter_content.return_value = iter([b"a" * 10, b"b" * 10, b"last"])
        session.get.return_value.__enter__.return_value = response
        client = EuropePMC(session)
        with self.assertRaisesRegex(ImportProblem, "size limit"):
            client.download(article(), 20)
        self.assertEqual((client.fulltext_requests, client.downloads, client.bytes_read), (1, 0, 20))

    def test_unknown_and_restricted_license_refused(self):
        for text in ("CC BY-NC", "https://creativecommons.org/licenses/by-nd/4.0/",
                     "https://creativecommons.org.example/licenses/by/4.0/"):
            self.assertIsNone(normalize_license(text))
        with self.assertRaisesRegex(ImportProblem, "entity declarations"):
            verify_artifact(article(), b'<!DOCTYPE article [<!ENTITY x "x">]><article/>')


if __name__ == "__main__":
    unittest.main()
