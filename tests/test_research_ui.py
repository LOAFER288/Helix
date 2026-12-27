import os
from unittest.mock import patch
from contextlib import contextmanager, closing

from streamlit.testing.v1 import AppTest
from test_router_sql_app import ROOT, SqlFixture
from test_literature_parse import JATS
from test_literature_pilot import article, FixtureSource
from literature.cards import cards, find_cards
from literature.evidence import checksum
from literature.europe_pmc import digest
from literature.registry import Registry
from literature.research import Library, ParseStore


class ReaderTests(SqlFixture):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"APP_PASSWORD": "test-user", "ADMIN_PASSWORD": "test-admin",
                                     "SIRNA_DB_PATH": self.db_path, "DEEPSEEK_API_KEY": "",
                                     "DASHSCOPE_API_KEY": "", "ALLOW_LOCAL_DEMO": "0"})
        env.start()
        self.addCleanup(env.stop)
        loaded = patch("rag.env._LOADED", True)
        loaded.start()
        self.addCleanup(loaded.stop)

    def login(self):
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=45).run()
        at.text_input(key="login_password").set_value("test-admin")
        next(b for b in at.button if b.label == "进入系统").click().run()
        self.assertFalse(at.exception)
        return at

    def test_cards(self):
        self.assertEqual({r["category"] for r in cards()}, set("ABCD"))
        for field, word in [("dataset", "ArchiveII"), ("task", "二级结构"), ("model", "RiNALMo"),
                            ("algorithm", "语言模型"), ("transfer", "跨家族")]:
            self.assertEqual(find_cards(word, field=field)[0]["model"], "RiNALMo")
        self.assertFalse(find_cards("ArchiveII", "A"))
        at = self.login()
        at.radio(key="research_page").set_value("AI 方法专题").run()
        at.text_input(key="topic_query").set_value("ArchiveII").run()
        self.assertFalse(at.exception)
        self.assertTrue(any("RiNALMo" in e.label for e in at.expander))
        self.assertFalse(any("BatchBALD" in e.label for e in at.expander))

    def test_admin_cannot_read(self):
        with patch("literature.workspace.local_digest", return_value=""), patch("literature.workspace.open_library") as spy:
            at = self.login()
            at.radio(key="research_page").set_value("全文文献问答").run()
            self.assertFalse(at.exception)
            spy.assert_not_called()
            self.assertTrue(any("仅限负责人" in e.value for e in at.info))

    def test_owner_search_and_revoke(self):
        root = self.tmp_root / "private"
        root.mkdir()

        @contextmanager
        def fixture():
            with closing(Registry(root, access_check=lambda _: None)) as reg, closing(ParseStore(reg)) as store:
                with closing(Library(store)) as lib:
                    yield lib

        with fixture() as lib:
            lib.registry.import_batch("ui", [("pmcid","PMC70001")], FixtureSource(article(), JATS))
            aid = lib.registry.db.execute("SELECT artifact_id FROM artifacts").fetchone()[0]
            lib.store.authorize(aid, digest(JATS), "test")
            lib.decide(aid, digest(JATS), "test")
            lib.publish([aid])
        with patch("literature.workspace.local_digest", return_value=checksum("fixture")), patch(
                "literature.workspace.open_library", fixture):
            at = self.login()
            at.radio(key="research_page").set_value("全文文献问答").run()
            at.text_input(key="reader_token").set_value("fixture")
            next(b for b in at.button if b.label == "解锁本地文献").click().run()
            at.text_input(key="reader_question").set_value("25")
            next(b for b in at.button if b.label == "检索原文").click().run()
            self.assertFalse(at.exception)
            self.assertTrue(any("Matched conditions" in t.value for t in at.text))
            self.assertFalse(at.session_state["qa_messages"])
            self.assertFalse(self.query("SELECT id FROM chat_logs"))
            with fixture() as lib:
                lib.decide(aid, "", "withdrawn", False)
            at.run()
            self.assertFalse(at.exception)
            self.assertFalse(any("Matched conditions" in t.value for t in at.text))

    def test_remote_reader_gate_requires_explicit_opt_in(self):
        from literature.workspace import local_digest
        from types import SimpleNamespace
        remote_ctx = SimpleNamespace(ip_address="203.0.113.1")
        with patch.dict(os.environ, {"HELIX_READER_DIGEST": "test-digest"}, clear=False):
            with patch.dict(os.environ, {"HELIX_READER_REMOTE": ""}, clear=False), \
                    patch("literature.workspace.st.get_option", return_value="0.0.0.0"), \
                    patch("literature.workspace.st.context", remote_ctx):
                self.assertEqual(local_digest(), "")
            with patch.dict(os.environ, {"HELIX_READER_REMOTE": "1"}, clear=False), \
                    patch("literature.workspace.st.get_option", return_value="0.0.0.0"), \
                    patch("literature.workspace.st.context", remote_ctx):
                self.assertEqual(local_digest(), "test-digest")
