"""Offline R02/R05 fixtures and parse-store lifecycle."""

from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from literature.europe_pmc import ImportProblem, digest
from literature.evidence import context_status, replay_jats
from literature.jats import JatsParser
from literature.parse_store import ParseStore
from literature.pdf_text import build_pdf, replay_pdf_pages
from literature.registry import Registry
from test_literature_pilot import FixtureSource, article


IDENTITY = {"work_id": "work", "version_id": "version", "artifact_id": "artifact", "parse_id": "parse"}
JATS = """<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>
<article-id pub-id-type="pmc">70001</article-id>
<title-group><article-title>Fixture α &amp; β</article-title></title-group>
<permissions><license xlink:href="https://creativecommons.org/licenses/by/4.0/"/></permissions>
<abstract><p id="ab">总体下降。</p></abstract></article-meta></front>
<body><sec id="methods"><title>2. Materials and Methods</title><p>仿真条件。</p>
<sec><title>Other</title><p id="p1">仅在<italic>A</italic>组下降。</p>
<p id="p2">α<sub>2</sub> &amp; x<sup>3</sup></p>
<fig><caption><p>Fixture image caption</p></caption><graphic xlink:href="image.png"/></fig>
<table-wrap id="tbl"><label>Table 1</label><caption><p>Fixture conditions</p></caption>
<table><thead><tr><th rowspan="2" id="group">Group</th><th colspan="2" id="unit">Time (ms)</th></tr>
<tr><th id="before">Before</th><th id="after">After</th></tr></thead>
<tbody><tr><th id="label">Control</th><td headers="label unit before">25<xref ref-type="table-fn" rid="fn1">*</xref></td>
<td>27</td></tr></tbody></table>
<table-wrap-foot><fn id="fn1"><p>Matched conditions only.</p></fn></table-wrap-foot></table-wrap>
</sec></sec><supplementary-material xlink:href="supp.pdf"><caption>Related file</caption></supplementary-material>
</body><back><ref-list><ref id="ref"><element-citation><article-title>Other paper</article-title>
<pub-id pub-id-type="doi">10.5555/ref</pub-id></element-citation></ref></ref-list></back></article>""".encode()


def anchor(product, node_id, kind=None):
    return next(a for a in product["anchors"].values()
                if a["location"].get("xml_id") == node_id and (kind is None or a["kind"] == kind))


def selection(entry, start=None, end=None):
    return (entry["anchor_id"], entry["range"][0] if start is None else start,
            entry["range"][1] if end is None else end)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.product = JatsParser(JATS, IDENTITY).parse()

    def test_jats_unicode_range_replay_and_qualifier(self):
        a = anchor(self.product, "p1")
        self.assertEqual(a["range"], [0, 7])
        self.assertEqual(replay_jats(JATS, a, 0, 7)["text"], "仅在A组下降。")
        self.assertEqual(context_status(self.product["anchors"], [selection(a, 4, 6)],
                                        [selection(a)], require_fulltext=True), "context_missing")
        self.assertEqual(context_status(self.product["anchors"], [selection(a)],
                                        [selection(a)], require_fulltext=True), "declared_context_present")
        b = anchor(self.product, "p2")
        self.assertEqual(b["location"]["path"][-1], ["p", 2])
        self.assertEqual(replay_jats(JATS, b)["text"], "α2 & x3")
        with self.assertRaisesRegex(ImportProblem, "checksum"):
            replay_jats(JATS.replace("下降".encode(), "升高".encode()), a)

    def test_paths_support_namespaces_and_sibling_ordinals(self):
        document = JATS.replace(b'<article xmlns:xlink=', b'<article xmlns="urn:example" xmlns:xlink=')
        product = JatsParser(document, IDENTITY).parse()
        a = anchor(product, "p2")
        self.assertEqual(a["location"]["path"][-1], ["{urn:example}p", 2])
        self.assertEqual(replay_jats(document, a)["text"], "α2 & x3")

    def test_structure_and_non_experimental_records(self):
        sections = self.product["sections"]
        self.assertEqual(sections[0]["kind"], "methods")
        self.assertEqual(sections[1]["parent"], sections[0]["path"])
        self.assertEqual(anchor(self.product, "p1")["section_path"], [s["path"] for s in sections])
        self.assertEqual(self.product["stats"]["article_title"], 1)
        self.assertEqual(self.product["stats"]["figure_caption"], 1)
        ref = next(r for r in self.product["records"] if r["kind"] == "reference")
        self.assertEqual(ref["scope"], "reference")
        self.assertEqual(ref["links"][0]["value"], "10.5555/ref")
        supplement = next(r for r in self.product["records"] if r["kind"] == "supplement")
        self.assertEqual(supplement["links"][0]["value"], "supp.pdf")

    def test_table_multilevel_headers_span_unit_and_footnote(self):
        table = self.product["tables"][0]
        self.assertEqual(table["label"], "Table 1")
        cell = next(c for c in table["cells"] if (c["row"], c["column"]) == (3, 2))
        self.assertEqual(cell["text"], "25*")
        anchors = self.product["anchors"]
        self.assertEqual([anchors[aid]["text"] for aid in cell["headers"]],
                         ["Control", "Time (ms)", "Before"])
        self.assertEqual(cell["unit_candidates"], [{"label": "ms", "anchor_id": cell["headers"][1]}])
        self.assertEqual(anchors[cell["footnotes"][0]]["text"], "Matched conditions only.")
        spanning = next(c for c in table["cells"] if (c["row"], c["column"]) == (1, 2))
        self.assertEqual(spanning["column_end"], 3)
        required = [selection(anchors[aid]) for aid in [cell["anchor_id"], *cell["headers"], *cell["footnotes"]]]
        self.assertEqual(context_status(anchors, required[:-1], required), "context_missing")

    def test_unresolved_note_and_bad_span(self):
        document = JATS.replace(b'rid="fn1"', b'rid="unknown"')
        table = JatsParser(document, IDENTITY).parse()["tables"][0]
        cell = next(c for c in table["cells"] if c["text"] == "25*")
        self.assertEqual(cell["unresolved_footnotes"], ["unknown"])
        self.assertEqual(cell["status"], "context_missing")
        result = JatsParser(JATS.replace(b'rowspan="2"', b'rowspan="900"'), IDENTITY).parse()
        table = result["tables"][0]
        self.assertEqual(table["status"], "context_missing")
        self.assertFalse(table["cells"])
        self.assertIn(table["raw_anchor"], result["anchors"])

    def test_abstract_is_not_fulltext(self):
        incomplete = JATS.split(b"<body>", 1)[0] + b"</article>"
        product = JatsParser(incomplete, IDENTITY).parse()
        a = anchor(product, "ab")
        self.assertEqual(product["status"], "partial")
        self.assertEqual(a["scope"], "abstract")
        self.assertEqual(context_status(product["anchors"], [selection(a)], [selection(a)],
                                        require_fulltext=True), "insufficient_evidence")

    def test_malformed_xml_and_internal_entities_are_rejected(self):
        for data in (JATS[:-8], b'<!DOCTYPE article [<!ENTITY item "fake">]><article/>'):
            with self.subTest(data=data[:50]), self.assertRaises(ImportProblem):
                JatsParser(data, IDENTITY).parse()

    def test_pdf_projection_cross_page_coordinates_and_missing_text(self):
        pages = [{"physical_page": i, "printed_label": str(i + 106), "rotation": 0,
                  "page_size": [600, 800], "blocks": []} for i in range(1, 9)]
        for i, text in [(7, "Only in group A:"), (8, "a decrease.")]:
            pages[i - 1]["blocks"] = [{"box": [20, 40, 80, 50], "text": text}]
        product = build_pdf(pages, IDENTITY)
        a, b = product["anchors"].values()
        self.assertEqual((a["location"]["physical_page"], a["location"]["printed_label"]), (7, "113"))
        self.assertEqual(b["location"]["physical_page"], 8)
        self.assertEqual(replay_pdf_pages(pages, a)["text"], "Only in group A:")
        self.assertEqual(replay_pdf_pages(pages, b)["text"], "a decrease.")
        self.assertEqual(context_status(product["anchors"], [selection(a)], [selection(a), selection(b)]),
                         "context_missing")
        self.assertEqual(product["pages"][0]["status"], "no_text_layer")


class ParseStoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "pilot"
        self.root.mkdir()
        self.registry = Registry(self.root, access_check=Mock())
        self.addCleanup(self.registry.close)
        self.client = FixtureSource(article(), JATS)
        record = self.registry.import_batch("fixture", [("pmcid", "PMC70001")], self.client)["items"][0]
        self.artifact_id = record["artifact_id"]
        self.sha = record["sha256"]
        self.store = ParseStore(self.registry)
        self.addCleanup(self.store.close)

    def authorize(self):
        return self.store.authorize(self.artifact_id, self.sha, "Explicit fixture approval")

    def test_normal_authorized_parse_matches_identity_and_reuses_cache(self):
        grant = self.authorize()
        self.assertEqual(self.store.list_allowed()[0]["artifact_id"], self.artifact_id)
        parsed = self.store.parse(self.artifact_id)
        cached = self.store.parse(self.artifact_id)
        self.assertEqual(cached["status"], "cached")
        self.assertEqual(parsed["parse_id"], cached["parse_id"])
        status = self.store.status(self.artifact_id)
        self.assertEqual(len(status["attempts"]), 1)
        row, product = self.store.load(parsed["parse_id"])
        self.assertEqual(product["identity"]["work_id"], row["work_id"])
        self.assertEqual(product["identity"]["version_id"], row["version_id"])
        self.assertEqual(product["identity"]["artifact_id"], self.artifact_id)
        self.assertEqual(set(json.loads(grant["operations"])),
                         {"local_parse", "local_verify", "local_store"})
        target = anchor(product, "p1")
        self.assertEqual(self.store.replay(parsed["parse_id"], target["anchor_id"])["text"], "仅在A组下降。")
        self.assertEqual((self.root / row["storage_path"]).read_bytes(), JATS)

    def test_denied_without_explicit_approval_and_after_license_changes(self):
        self.assertFalse(self.store.list_allowed())
        self.assertEqual(self.store.parse(self.artifact_id)["status"], "denied")
        self.authorize()
        first = self.store.parse(self.artifact_id)
        self.client.entries["PMC70001"] = replace(article(), license_basis="")
        self.registry.import_batch("changed", [("pmcid", "PMC70001")], self.client)
        self.assertFalse(self.store.list_allowed())
        self.assertEqual(self.store.parse(self.artifact_id)["status"], "denied")
        with self.assertRaisesRegex(ImportProblem, "license"):
            self.store.load(first["parse_id"])

    def test_upgrade_interruption_failure_and_recovery_keep_prior_product(self):
        self.authorize()
        previous = self.store.parse(self.artifact_id)
        with closing(ParseStore(self.registry, parser_version="next")) as next_version:
            with patch("literature.parse_store.JatsParser.parse", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    next_version.parse(self.artifact_id)
            with patch("literature.parse_store.JatsParser.parse", side_effect=ImportProblem("malformed artifact")):
                self.assertEqual(next_version.parse(self.artifact_id)["status"], "parse_failed")
            self.assertEqual(len(next_version.status(self.artifact_id)["products"]), 1)
            new = next_version.parse(self.artifact_id)
            self.assertNotEqual(new["parse_id"], previous["parse_id"])
            statuses = [a["status"] for a in next_version.status(self.artifact_id)["attempts"]]
            self.assertEqual(statuses, ["parsed", "interrupted", "parse_failed", "parsed"])
            _, old = next_version.load(previous["parse_id"])
            result = next_version.replay(previous["parse_id"], anchor(old, "p1")["anchor_id"])
            self.assertEqual(result["text"], "仅在A组下降。")

    def test_corrupted_original_rejected_even_with_existing_cache(self):
        self.authorize()
        parse_id = self.store.parse(self.artifact_id)["parse_id"]
        original = self.root / "artifacts" / digest(JATS)
        original.write_bytes(JATS.replace(b"Fixture", b"Changed", 1))
        result = self.store.parse(self.artifact_id)
        self.assertEqual(result["status"], "parse_failed")
        self.assertIn("SHA-256", result["reason"])
        _, saved = self.store.load(parse_id)
        with self.assertRaisesRegex(ImportProblem, "SHA-256"):
            self.store.replay(parse_id, anchor(saved, "p1")["anchor_id"])

    def test_corrupted_cache_fails_closed(self):
        self.authorize()
        previous = self.store.parse(self.artifact_id)
        self.store.db.execute("UPDATE products SET payload=? WHERE parse_id=?", (b"{}", previous["parse_id"]))
        problem = self.store.parse(self.artifact_id)
        self.assertEqual(problem["status"], "parse_failed")
        self.assertIn("checksum", problem["reason"])


if __name__ == "__main__":
    unittest.main()
