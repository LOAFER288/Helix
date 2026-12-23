"""Offline milestone A release, access and end-to-end fixtures."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from literature.europe_pmc import ImportProblem, digest
from literature.parse_store import ParseStore
from literature.registry import OWNER, Registry
from literature.research import Library
from test_literature_parse import JATS
from test_literature_pilot import FixtureSource, article


class Pilot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.registry = Registry(Path(tmp.name), access_check=lambda _: None)
        self.addCleanup(self.registry.close)
        self.store = ParseStore(self.registry)
        self.addCleanup(self.store.close)
        self.lib = Library(self.store)
        self.addCleanup(self.lib.close)
        self.a = self.add(70001)

    def add(self, number, data=JATS, allow=True):
        pmc = f"PMC{number}"
        raw = data.replace(b"70001", str(number).encode())
        source = FixtureSource(article(pmc), raw)
        self.registry.import_batch(f"batch-{number}", [("pmcid", pmc)], source)
        aid = self.registry.db.execute("SELECT artifact_id FROM artifacts WHERE sha256=?", (digest(raw),)).fetchone()[0]
        self.store.authorize(aid, digest(raw), "fixture")
        if allow:
            self.lib.decide(aid, digest(raw), "fixture")
        return aid

    def revoke(self):
        self.lib.decide(self.a, "", "fixture revoked", False)


class ReleaseTests(Pilot):
    def test_no_implicit_rights(self):
        b = self.add(70002, allow=False)
        with self.assertRaises(ImportProblem):
            self.lib.publish([b])
        self.assertIsNone(self.lib.active())
        for action in ("external_embedding", "external_llm", "qa_log", "web_display", "export"):
            with self.assertRaises(ImportProblem):
                self.lib.check(self.a, action, OWNER)
        self.lib.publish([self.a])
        for user in ("admin", "demo", "user", None):
            self.assertFalse(self.lib.search("Control", user)["hits"])

    def test_incremental_repeat_and_restore(self):
        first = self.lib.publish([self.a])
        b = self.add(70002)
        second = self.lib.publish([b])
        self.assertEqual(len(second["members"]), 2)
        self.assertEqual(self.lib.publish([b]), second)
        self.lib.rollback(first["gen"])
        self.assertEqual(self.lib.active(), first)
        self.assertEqual(len(self.lib.catalog(OWNER)), 1)

    def test_switch_crash(self):
        first = self.lib.publish([self.a])
        b = self.add(70002)
        with patch.object(self.lib, "_switch", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.lib.publish([b])
        self.assertEqual(self.lib.active(), first)
        self.assertEqual(self.lib.db.execute("SELECT count(*) FROM releases").fetchone()[0], 1)
        self.assertEqual(len(self.lib.publish([b])["members"]), 2)

    def test_revoke_denies_history_and_rollback(self):
        first = self.lib.publish([self.a])
        self.revoke()
        self.assertFalse(self.lib.search("Control", OWNER)["hits"])
        with self.assertRaises(ImportProblem):
            self.lib.replay(first["gen"], first["ids"][0], OWNER)
        second = self.lib.publish([self.add(70002)])
        with self.assertRaises(ImportProblem):
            self.lib.rollback(first["gen"])
        self.assertEqual(self.lib.active(), second)

    def test_license_revision_changes(self):
        self.lib.publish([self.a])
        self.registry.db.execute("UPDATE licenses SET state='denied'")
        self.assertFalse(self.lib.catalog(OWNER))

    def test_evidence_table_and_abstract(self):
        self.lib.publish([self.a])
        hit = self.lib.search("25", OWNER)["hits"][0]
        self.assertEqual(hit["grid"]["column"], 2)
        self.assertTrue(all(w in hit["text"] for w in ("25*", "Control", "Time (ms)", "Before", "Matched")))
        self.assertFalse(hit["gaps"])
        hit = self.lib.search("总体下降", OWNER)["hits"][0]
        self.assertEqual(hit["layer"], "L1")
        self.assertFalse(self.lib.search("总体下降", OWNER, layer="L2")["hits"])

    def test_parse_upgrade_pinned(self):
        old = self.lib.publish([self.a])
        self.store.parser_version = "upgrade"
        new = self.lib.publish([self.a])
        self.assertFalse(set(old["ids"]) & set(new["ids"]))
        hit = self.lib.replay(old["gen"], old["ids"][0], OWNER)
        self.assertEqual(hit["parse_id"], old["members"][0]["parse_id"])
        with self.assertRaises(ImportProblem):
            self.lib.replay(new["gen"], old["ids"][0], OWNER)

    def test_modified_chunk(self):
        m = self.lib.publish([self.a])
        self.lib.db.execute("UPDATE chunks SET payload=replace(payload,'Synthetic','changed')")
        with self.assertRaises(ImportProblem):
            self.lib.replay(m["gen"], m["ids"][0], OWNER)

    def test_blank_header_and_missing_note(self):
        aid = self.add(70003, JATS.replace(b"Time (ms)", b" ").replace(b'rid="fn1"', b'rid="lost"'))
        self.lib.publish([aid])
        hit = self.lib.search("25", OWNER)["hits"][0]
        self.assertIn("header_empty", hit["gaps"])
        self.assertIn("footnote_unresolved", hit["gaps"])


class AnswerTests(Pilot):
    def setUp(self):
        super().setUp()
        self.lib.publish([self.a])

    def test_both_routes_zero_outbound_and_zero_log(self):
        from rag.agent import answer_query
        from unittest.mock import Mock
        spy = Mock()
        with patch("database.save_log", spy), patch("database.save_tool_log", spy):
            for route in ("rag", "hybrid"):
                result = answer_query("25", library=self.lib, principal=OWNER, literature_route=route,
                                      history=[{"role":"assistant","content":"sensitive"}],
                                      llm=spy, embedder=spy, on_delta=spy)
                self.assertTrue(result["rag_ok"])
                self.assertIn("Matched conditions", result["answer"])
                self.assertFalse(result["used_llm"])
                self.assertEqual(result["claims"][0]["semantic_status"], "unreviewed")
        self.assertEqual(spy.mock_calls, [])

    def test_template_and_missing_literature(self):
        import database
        from rag.agent import answer_query
        path = str(self.registry.root / "fixture.db")
        database.init_database(path)
        result = answer_query("已获批的 PCSK9 靶向药物有哪些？", db_path=path,
                              library=self.lib, principal=OWNER, literature_route="hybrid")
        self.assertTrue(result["sql_ok"])
        self.assertFalse(result["rag_ok"])
        self.assertEqual(result["evidence_status"], "insufficient_evidence")

    def test_permission_and_history(self):
        from rag.agent import answer_query
        with self.assertRaises(ImportProblem):
            answer_query("25", library=self.lib, principal="admin")
        self.revoke()
        self.assertFalse(answer_query("25", library=self.lib, principal=OWNER)["sources"])

    def test_abstract_not_method(self):
        from rag.research import excerpts
        hit = self.lib.search("总体下降", OWNER)["hits"]
        self.assertEqual(excerpts(hit, "具体方法？")[0]["status"], "insufficient_evidence")


class VectorTests(Pilot):
    def test_chroma_same_generation_and_fallback(self):
        m = self.lib.publish([self.a], hybrid=True)
        result = self.lib.search("Control", OWNER)
        self.assertEqual(result["mode"], "hybrid")
        self.assertTrue(all(h["generation"] == m["gen"] for h in result["hits"]))
        fts = self.lib.search("Control", OWNER, use_vector=False)
        for mock in ({"side_effect": OSError}, {"return_value": ["old-key"]}):
            with patch("literature.local_vectors.rank", **mock):
                fallback = self.lib.search("Control", OWNER)
                self.assertEqual(fallback["mode"], "fts_only")
                self.assertTrue(fallback["reason"])
                self.assertEqual(fallback["hits"], fts["hits"])
        self.assertFalse(self.lib.search("ztxyzzzzz", OWNER)["hits"])

    def test_metadata_strict(self):
        from literature.local_vectors import validate, SETTINGS
        m = {"gen": "g", "vector_inputs": {"cid": "sha"}}
        md = {"model": SETTINGS["model"], "gen": "g", "sha": "sha"}
        for bad in (dict(md, gen="old"), dict(md, sha="old"), dict(md, model="old")):
            with self.assertRaises(ImportProblem):
                validate(m, ["cid"], [bad])
        with self.assertRaises(ImportProblem):
            validate(m, ["cid", "cid"], [md, md])

    def test_vector_build_failure_keeps_fts(self):
        first = self.lib.publish([self.a])
        with patch("literature.local_vectors.build", side_effect=OSError):
            with self.assertRaises(OSError):
                self.lib.publish([self.a], hybrid=True)
        self.assertEqual(self.lib.active(), first)


class GuardTests(Pilot):
    def test_query_keeps_generation_across_switch(self):
        old = self.lib.publish([self.a], hybrid=True)
        b = self.add(70002)
        def switch(*_):
            self.lib.publish([b], allow_downgrade=True)
            return [old["ids"][0]]
        with patch("literature.local_vectors.rank", side_effect=switch):
            result = self.lib.search("Control", OWNER)
        self.assertNotEqual(old["gen"], self.lib.active()["gen"])
        self.assertTrue(result["hits"])
        self.assertEqual({h["generation"] for h in result["hits"]}, {old["gen"]})

    def test_revoked_during_search(self):
        self.lib.publish([self.a], hybrid=True)
        with patch("literature.local_vectors.rank", side_effect=lambda *_: self.revoke()):
            with self.assertRaises(ImportProblem):
                self.lib.search("Control", OWNER)

    def test_repeated_abstract_and_body(self):
        b = self.add(70002, JATS.replace("总体下降。".encode(), "仿真条件。".encode()))
        self.lib.publish([b])
        hits = self.lib.search("仿真条件", OWNER)["hits"]
        self.assertEqual([h["layer"] for h in hits], ["L2"])

    def test_invalid_part_of_batch_cannot_remove(self):
        old = self.lib.publish([self.a])
        with self.assertRaises(ImportProblem):
            self.lib.publish([self.add(70002), "not-approved"])
        self.assertEqual(self.lib.active(), old)

    def test_storage_or_corruption_blocks_rollback(self):
        old = self.lib.publish([self.a])
        new = self.lib.publish([self.add(70002)])
        self.lib.db.execute("UPDATE releases SET manifest='{}' WHERE gen=?", (old["gen"],))
        with self.assertRaises(ImportProblem):
            self.lib.rollback(old["gen"])
        self.assertEqual(self.lib.active(), new)
