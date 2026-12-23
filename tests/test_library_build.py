from pathlib import Path
from unittest.mock import Mock, patch

from literature.build import construct
from literature.cards import cards
from test_research import Pilot
from test_literature_pilot import FixtureSource, article
from test_literature_parse import JATS


class BatchBuildTests(Pilot):
    def test_verified_candidate_indexes_once_and_resumes(self):
        oa = article("PMC70002", title="siRNA therapeutic review")
        nc = article("PMC70003", title="siRNA dataset survey", license_basis="cc by-nc")
        client = FixtureSource(oa, JATS.replace(b"70001", b"70002"))
        client.search_page = Mock(return_value=([oa, nc], None))
        with patch.object(self.lib, "publish", wraps=self.lib.publish) as publish:
            self.lib.publish([self.a])
            publish.reset_mock()
            report = construct(self.lib, client, "fixture", 2, "fixture approved", Path("no-fixtures"))
            self.assertEqual(report["metadata_license_rejected"], 1)
            self.assertEqual(report["registered_this_run"], 1)
            self.assertEqual(report["indexed_this_run"], 1)
            self.assertEqual(publish.call_count, 1)
            count = client.requests
            client.search_page.reset_mock()
            construct(self.lib, client, "fixture", 2, "fixture approved", Path("no-fixtures"))
            self.assertEqual(client.requests, count)
            client.search_page.assert_not_called()
            self.assertEqual(publish.call_count, 1)

    def test_cards_have_distinct_primary_sources(self):
        records = cards()
        self.assertEqual(len(records), 30)
        self.assertEqual(len({c["paper"] for c in records}), 30)
