"""CLI for L-Expansion staged execution (checkpointed, bounded, resumable)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from literature.lexpansion.pipeline import acquire, discover, discover_broad, make_http  # noqa: E402
from literature.lexpansion.store import LStore  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=("discover", "discover_broad", "acquire", "status", "replay"))
    ap.add_argument("--root", default=None)
    ap.add_argument("--pages", type=int, default=2)
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--max-minutes", type=float, default=180)
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--max-fulltext-requests", type=int, default=0)
    ap.add_argument("--task-id", default=None)
    ap.add_argument("--replay-all", action="store_true")
    args = ap.parse_args()

    store = LStore(args.root)
    try:
        budget = None
        http = make_http(store.root, max_attempts=3, retry_delay=1.0, retry_max_delay=8.0,
                         read_timeout=60.0, connect_timeout=8.0,
                         budget=__import__("literature.lexpansion.reliability",
                                           fromlist=["Budget"]).Budget(
                                               max_minutes=args.max_minutes,
                                               max_fulltext_requests=args.max_fulltext_requests))
        if args.stage == "discover":
            res = discover(store, http, max_pages_per_theme=args.pages, task_id=args.task_id)
        elif args.stage == "discover_broad":
            res = discover_broad(store, http, pages=args.pages, task_id=args.task_id)
        elif args.stage == "acquire":
            res = acquire(store, http, limit=args.limit, max_workers=args.workers,
                          task_id=args.task_id, retry_failed=args.retry_failed)
        elif args.stage == "status":
            m = store.active()
            res = {"candidates": store.candidate_counts(), "tasks": store.tasks(),
                   "active": {"gen": m["gen"], "members": len(m["members"]),
                              "chunks": len(m["ids"])} if m else None,
                   "works": store.db.execute("SELECT count(*) FROM works").fetchone()[0],
                   "artifacts": store.db.execute("SELECT count(*) FROM artifacts").fetchone()[0],
                   "storage_bytes": store.used_bytes()}
        elif args.stage == "replay":
            m = store.active()
            ids = m["ids"] if args.replay_all else m["ids"][:10]
            ok = fail = 0
            for cid in ids:
                try:
                    store.replay(m["gen"], cid)
                    ok += 1
                except Exception as exc:  # noqa: BLE001
                    fail += 1
                    print("REPLAY_FAIL", cid, type(exc).__name__, exc, file=sys.stderr)
            res = {"gen": m["gen"], "checked": len(ids), "ok": ok, "failed": fail}
        print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    main()
