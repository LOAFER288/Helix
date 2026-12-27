"""Tests for verified full-text topic cards and optional QA augmentation."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from literature.jats import JatsParser
from literature.lexpansion.store import LStore
from literature.lexpansion.topic_cards import category_for, filter_fulltext_cards, load_fulltext_cards
from rag.expansion_qa import augment_hits, translate_query
from test_l_expansion import JATS, sample_record


def _published_store(root):
    store = LStore(root, access_check=None)
    row = sample_record()
    from literature.lexpansion.sources import parse_epmc_row
    from literature.passages import CONFIG
    from literature.evidence import identity_hash

    record = parse_epmc_row(row)
    aid, _ = store.register_fulltext(record, JATS.encode("utf-8"))
    art = store.artifact(aid)
    parse_id = identity_hash([aid, art["sha256"], "7.2.2", {}, json.dumps([])])
    identity = {"work_id": art["work_id"], "version_id": art["version_id"],
                "artifact_id": aid, "parse_id": parse_id, "sha": art["sha256"]}
    product = JatsParser(JATS.encode("utf-8"), identity).parse()
    product.update(identity=identity, parser_version="7.2.2", config=CONFIG, directions=["D1"])
    store.save_parse(aid, product)
    store.publish({aid: product}, mode="hybrid")
    return store


class FulltextTopicCardsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_category_mapping(self):
        self.assertEqual(category_for(["D1"], "siRNA design"), "A")
        self.assertEqual(category_for(["D6"], "siRBench"), "D")
        self.assertEqual(category_for(["D7"], "RNA language model"), "B")
        self.assertEqual(category_for(["D7"], "active learning"), "C")

    def test_cards_are_traceable_to_active_release(self):
        store = _published_store(self.tmp)
        try:
            cards = load_fulltext_cards(store)
            self.assertEqual(len(cards), 1)
            c = cards[0]
            self.assertEqual(c["category"], "A")
            self.assertEqual(c["license_type"], "CC BY")
            self.assertTrue(c["link"].startswith("https://"))
            self.assertEqual(len(c["sha256"]), 64)
            self.assertTrue(c["excerpt"])
            self.assertEqual(c["release"], store.active()["gen"])
            self.assertEqual(len(filter_fulltext_cards(cards, "siRNA", "A")), 1)
            self.assertEqual(len(filter_fulltext_cards(cards, "missing-term-xyz", "A")), 0)
        finally:
            store.close()

    def test_query_translation_and_augmentation(self):
        store = _published_store(self.tmp)
        try:
            self.assertIn("delivery", translate_query("小核酸药物的递送方式有哪些？"))
            self.assertIn("deep learning", translate_query("siRNA 的 AI 研究进展"))
            env = patch.dict(os.environ, {"HELIX_LITERATURE_HUB": "1", "HELIX_LITERATURE_ROOT": self.tmp})
            env.start()
            with patch("rag.expansion_qa._CLIENT_CACHE", {}):
                hits, info = augment_hits([], "什么是 siRNA？", limit=2)
            env.stop()
            self.assertTrue(info["enabled"])
            self.assertEqual(info["added"], len(hits))
            self.assertGreater(len(hits), 0)
            self.assertEqual(hits[0]["source_type"], "开放获取全文")
            self.assertTrue(hits[0]["chunk_id"])
            self.assertTrue(hits[0]["url"].startswith("https://"))
        finally:
            store.close()

    def test_disabled_by_flag(self):
        env = patch.dict(os.environ, {"HELIX_LITERATURE_HUB": "1",
                                      "HELIX_LITERATURE_ROOT": self.tmp,
                                      "HELIX_QA_FULLTEXT": "0"})
        env.start()
        try:
            hits, info = augment_hits([], "siRNA", limit=2)
        finally:
            env.stop()
        self.assertEqual(hits, [])
        self.assertFalse(info["enabled"])


if __name__ == "__main__":
    unittest.main()
