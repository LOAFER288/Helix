"""L6 incremental update verification: dry-run, idempotency, bounded run and rollback."""
from __future__ import annotations

import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from literature.lexpansion.incremental import incremental_update  # noqa: E402
from literature.lexpansion.store import LStore  # noqa: E402

OUT = REPO / "docs" / "l-expansion"


def main():
    store = LStore()
    try:
        from literature.lexpansion.pipeline import make_http
        before = store.active()
        counts_before = store.candidate_counts()
        d1 = incremental_update(store, since="2026-12-19", max_new=0, dry_run=True, pages=2)
        d2 = incremental_update(store, since="2026-12-19", max_new=0, dry_run=True, pages=2)
        # Dry-run must not change candidate counts or active release.
        dry_idempotent = (d1.get("deduplicated_new_candidates") == d2.get("deduplicated_new_candidates")
                          and store.active()["gen"] == before["gen"]
                          and store.candidate_counts() == counts_before)
        http = make_http(store.root, max_attempts=2, read_timeout=25.0)
        formal = incremental_update(store, since="2026-12-19", max_new=3, dry_run=False,
                                    pages=2, max_minutes=10, http=http, publish=True)
        after = store.active()
        # Roll back to the pre-incremental generation and verify evidence replay.
        rolled = store.rollback(before["gen"])
        replay = store.replay_all(rolled["gen"])
        # Restore the post-incremental head so the final snapshot remains canonical.
        store.rollback(after["gen"])
        result = {
            "before": {"gen": before["gen"], "members": len(before["members"]),
                       "chunks": len(before["ids"])},
            "dry_run_1": d1, "dry_run_2": d2, "dry_run_idempotent": dry_idempotent,
            "formal_single_run": formal,
            "after": {"gen": after["gen"], "members": len(after["members"]),
                      "chunks": len(after["ids"])},
            "rollback_to": rolled["gen"], "rollback_replay": replay,
            "restored_head": store.active()["gen"],
            "production_scheduler_enabled": False,
        }
        (OUT / "L6_VERIFICATION.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: result[k] for k in
                          ("before", "dry_run_idempotent", "after", "rollback_to",
                           "rollback_replay", "restored_head", "production_scheduler_enabled")},
                         ensure_ascii=False, indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    main()
