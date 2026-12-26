"""Offline tests for Literature Hub real-data overview, task control and app entry."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from literature.evidence import identity_hash  # noqa: E402
from literature.lexpansion import hub  # noqa: E402
from literature.lexpansion.sources import parse_epmc_row  # noqa: E402
from literature.lexpansion.store import LStore  # noqa: E402
from literature.jats import JatsParser  # noqa: E402
from literature.passages import CONFIG  # noqa: E402
from tests.test_l_expansion import JATS, sample_record  # noqa: E402


def _make_store(root):
    store = LStore(root, access_check=None)
    row = parse_epmc_row(sample_record())
    data = JATS.encode("utf-8")
    store.upsert_candidate(row, score=0.85, directions=["D1"], reason="offline test fixture")
    store.db.execute("UPDATE candidates SET state='indexed'")
    aid, status = store.register_fulltext(row, data)
    if status == "registered":
        art = store.artifact(aid)
        pid = identity_hash([aid, art["sha256"], "7.2.2", {}, json.dumps([])])
        identity = {"work_id": art["work_id"], "version_id": art["version_id"],
                    "artifact_id": aid, "parse_id": pid, "sha": art["sha256"]}
        product = JatsParser(data, identity).parse()
        product.update(identity=identity, parser_version="7.2.2", config=CONFIG, directions=["D1"])
        store.save_parse(aid, product)
        store.publish({aid: product}, mode="hybrid")
    return store


class HubBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = _make_store(self.tmp)

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_overview_replay_is_real_and_persisted(self):
        ov = hub.overview(self.store)
        replay = ov["evidence_replay"]
        active = self.store.active()
        self.assertEqual(replay["gen"], active["gen"])
        self.assertEqual(replay["checked"], len(active["ids"]))
        self.assertEqual(replay["ok"], len(active["ids"]))
        self.assertEqual(replay["failed"], 0)
        self.assertEqual(self.store.latest_replay(active["gen"])["ok"], replay["ok"])
        self.assertEqual(ov["fulltext_artifacts"], 1)
        self.assertEqual(ov["needs_review"], 0)

    def test_task_lifecycle_states(self):
        tid = hub.create_collection_task(self.store, query="TITLE:siRNA", max_records=20)
        self.assertEqual(self.store.task(tid)["state"], "running")
        for state in ("paused", "running", "retry", "cancelled"):
            self.assertEqual(hub.set_task_state(self.store, tid, state)["state"], state)
        with self.assertRaises(ValueError):
            hub.set_task_state(self.store, tid, "bogus")

    def test_detail_and_list_use_real_records(self):
        items = hub.list_literature(self.store)["items"]
        self.assertTrue(items)
        d = hub.detail(self.store, items[0]["candidate_id"])
        self.assertEqual(d["title"], sample_record()["title"])
        self.assertIsNotNone(d["artifact"])
        self.assertEqual(d["artifact"]["license_type"], "CC BY")


class HubAppEntryTests(unittest.TestCase):
    def test_literature_hub_tab_renders_with_real_data(self):
        from streamlit.testing.v1 import AppTest
        with tempfile.TemporaryDirectory() as tmp:
            store = _make_store(tmp)
            try:
                env = dict(os.environ, HELIX_LITERATURE_HUB="1", HELIX_LITERATURE_ROOT=str(tmp),
                           APP_PASSWORD="test-user", ADMIN_PASSWORD="test-admin",
                           ALLOW_LOCAL_DEMO="0", DEEPSEEK_API_KEY="", DASHSCOPE_API_KEY="")
                with patch.dict(os.environ, env, clear=False), patch("rag.env._LOADED", True):
                    at = AppTest.from_file(str(REPO / "app.py"), default_timeout=90).run()
                    at.text_input(key="login_password").set_value("test-user")
                    next(b for b in at.button if b.label == "进入系统").click().run()
                self.assertFalse(at.exception, [str(e) for e in at.exception])
                labels = [t.label for t in at.tabs]
                self.assertIn("文献中心", labels)
                self.assertIn("智能问答", labels)
                self.assertIn("管线速查", labels)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
