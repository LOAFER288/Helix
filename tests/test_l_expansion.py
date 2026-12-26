"""Offline unit tests for the L-Expansion scalable literature pipeline."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from literature.evidence import identity_hash  # noqa: E402
from literature.lexpansion.identity import canonical_ids, norm_title, work_key  # noqa: E402
from literature.lexpansion.reliability import Budget, CircuitBreaker, HttpClient, ResponseCache  # noqa: E402
from literature.lexpansion.retrieval import Retriever, evidence_gate, idf_stats, rrf, VectorIndex  # noqa: E402
from literature.lexpansion.sources import PubMedAdapter, parse_epmc_row  # noqa: E402
from literature.lexpansion.store import LStore  # noqa: E402
from literature.lexpansion.taxonomy import screen  # noqa: E402


JATS = """<?xml version="1.0" encoding="UTF-8"?>
<article xmlns:xlink="http://www.w3.org/1999/xlink">
 <front><article-meta>
  <article-id pub-id-type="pmid">12345678</article-id>
  <article-id pub-id-type="pmc">PMC9999999</article-id>
  <article-id pub-id-type="doi">10.1234/test.sirna.2026</article-id>
  <title-group><article-title>siRNA efficacy prediction using a controlled benchmark</article-title></title-group>
  <permissions><license xlink:href="http://creativecommons.org/licenses/by/4.0/"/></permissions>
 </article-meta></front>
 <body><sec><title>Results</title>
  <p id="p1">Chemically modified siRNA reduced target mRNA expression by 62% at 10 nM in HeLa cells.</p>
  <p id="p2">However, this effect was not significant in primary hepatocytes under the same conditions.</p>
 </sec></body>
</article>
"""


def sample_record():
    return {
        "source": "MED", "id": "12345678", "pmid": "12345678", "pmcid": "PMC9999999",
        "doi": "10.1234/test.sirna.2026", "title": "siRNA efficacy prediction using a controlled benchmark",
        "authorString": "Doe J, Smith A", "pubYear": "2026", "firstPublicationDate": "2026-01-10",
        "isOpenAccess": "Y", "license": "http://creativecommons.org/licenses/by/4.0/",
        "pubTypeList": {"pubType": ["Journal Article"]},
        "abstractText": "We evaluate siRNA efficacy and chemical modification on a controlled benchmark.",
    }


class IdentityTests(unittest.TestCase):
    def test_canonical_ids_and_work_key(self):
        ids = canonical_ids({"doi": "DOI:10.1234/Test.X", "pmid": "12345678", "pmcid": "pmc9999999"})
        self.assertEqual(ids["doi"], "10.1234/test.x")
        self.assertEqual(ids["pmcid"], "PMC9999999")
        self.assertEqual(work_key(ids, ""), "doi:10.1234/test.x")
        self.assertEqual(norm_title("siRNA — Efficacy!"), "sirnaefficacy")

    def test_screen_accepts_sirna_and_rejects_out_of_scope(self):
        row = parse_epmc_row(sample_record())
        v = screen(row, "D1")
        self.assertGreater(v["score"], 0.35)
        self.assertIn("D1", v["directions"])
        bad = parse_epmc_row({"source": "MED", "id": "1", "title": "Mosquito virus surveillance",
                              "abstractText": "No siRNA here"})
        self.assertEqual(screen(bad)["score"], 0.0)


class ReliabilityTests(unittest.TestCase):
    def test_cache_and_budget_and_circuit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = ResponseCache(root)
            self.assertIsNone(cache.get("abc"))
            cache.put("abc", b"payload")
            self.assertEqual(cache.get("abc"), b"payload")
            budget = Budget(max_requests=2)
            budget.check()
            budget.requests = 2
            with self.assertRaises(Exception):
                budget.check()
            circuit = CircuitBreaker(threshold=2, cooldown=0.01)
            self.assertTrue(circuit.allow()[0])
            circuit.failure()
            circuit.failure()
            self.assertFalse(circuit.allow()[0])


class SourceAdapterTests(unittest.TestCase):
    def test_pmc_efetch_unwraps_article_root(self):
        class FakeHttp:
            def get(self, url, **kwargs):
                self.called = (url, kwargs)
                return (b'<?xml version="1.0"?><pmc-articleset>'
                        + JATS.encode("utf-8").replace(b"<?xml version=\"1.0\" encoding=\"UTF-8\"?>", b"")
                        + b'</pmc-articleset>')

        http = FakeHttp()
        out = PubMedAdapter(http).fulltext({"ids": {"pmcid": "PMC9999999"}})
        self.assertTrue(out.startswith(b"<article"))
        self.assertIn(b"siRNA efficacy prediction", out)
        self.assertEqual(http.called[1]["params"]["db"], "pmc")
        self.assertIsNone(PubMedAdapter(http).fulltext({"ids": {}}))


class StorePipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = LStore(self.tmp, access_check=None)

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_register_parse_publish_replay_and_idempotency(self):
        row = parse_epmc_row(sample_record())
        data = JATS.encode("utf-8")
        aid, status = self.store.register_fulltext(row, data)
        self.assertEqual(status, "registered")
        aid2, status2 = self.store.register_fulltext(row, data)
        self.assertEqual(aid2, aid)
        self.assertEqual(status2, "reused")
        art = self.store.artifact(aid)
        self.assertEqual(art["license_type"], "CC BY")
        parse_id = identity_hash([aid, art["sha256"], "7.2.2", {}, json.dumps([])])
        identity = {"work_id": art["work_id"], "version_id": art["version_id"],
                    "artifact_id": aid, "parse_id": parse_id, "sha": art["sha256"]}
        from literature.jats import JatsParser
        from literature.passages import CONFIG
        product = JatsParser(data, identity).parse()
        product.update(identity=identity, parser_version="7.2.2", config=CONFIG, directions=["D1"])
        self.store.save_parse(aid, product)
        m, items = self.store.publish({aid: product}, mode="hybrid")
        self.assertEqual(len(m["members"]), 1)
        self.assertGreater(len(m["ids"]), 0)
        replay = self.store.replay_all(m["gen"])
        self.assertEqual(replay["failed"], 0)
        self.assertEqual(replay["ok"], replay["total"])
        persisted = self.store.latest_replay(m["gen"])
        self.assertEqual(persisted["ok"], replay["ok"])
        self.assertEqual(persisted["failed"], 0)
        weights, _, df = idf_stats(self.store)
        generic_hits = [{"text": "siRNA efficacy prediction benchmark 62% at 10 nM"}]
        supported, _ = evidence_gate("候选物 QXZ9999 的 siRNA 给药剂量是多少？", generic_hits,
                                     weights=weights, df=df)
        self.assertFalse(supported)
        with_id = [{"text": "siRNA efficacy QXZ9999 dosed at 10 nM"}]
        supported2, _ = evidence_gate("候选物 QXZ9999 的 siRNA 给药剂量是多少？", with_id,
                                      weights=weights, df=dict(df, qxz9999=1))
        self.assertTrue(supported2)
        res = self.store.search("siRNA efficacy", k=3)
        self.assertGreater(len(res["hits"]), 0)
        self.assertEqual(self.store.active()["gen"], m["gen"])
        self.store.rollback(m["gen"])
        self.assertEqual(self.store.active()["gen"], m["gen"])

    def test_rejects_unlicensed_original(self):
        row = parse_epmc_row(sample_record())
        bad = JATS.replace("creativecommons.org/licenses/by/4.0", "example.org/unknown").encode("utf-8")
        aid, status = self.store.register_fulltext(row, bad)
        self.assertIsNone(aid)
        self.assertTrue(status.startswith("verify_failed:"))

    def test_retrieval_metadata_filter_and_rrf(self):
        self.assertEqual(rrf([["a", "b"], ["b", "c"]])[0], "b")
        r = Retriever(self.store)
        out = r.run("siRNA efficacy", strategy="hybrid_reranker", k=3)
        self.assertEqual(out["hits"], [])


class ScreeningAndBenchmarkInvariants(unittest.TestCase):
    def test_unanswerable_never_fabricates_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LStore(tmp, access_check=None)
            try:
                from evaluation.l_expansion_benchmark import build_dataset
                with self.assertRaises(RuntimeError):
                    build_dataset(store)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
