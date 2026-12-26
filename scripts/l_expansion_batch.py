"""Checkpointed Pilot -> Batch A -> Batch B fulltext expansion driver."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from literature.lexpansion.pipeline import acquire, make_http, publish_pending  # noqa: E402
from literature.lexpansion.reliability import Budget, CircuitBreaker  # noqa: E402
from literature.lexpansion.store import LStore  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=None)
    ap.add_argument("--target", type=int, default=150, help="cumulative verified fulltexts")
    ap.add_argument("--batch-size", type=int, default=25)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--max-total-minutes", type=float, default=240)
    ap.add_argument("--publish-every", type=int, default=2, help="publish after N cycles")
    args = ap.parse_args()

    store = LStore(args.root)
    cp_path = store.root / "manifests" / "batch_checkpoint.json"
    started = time.monotonic()
    try:
        budget = Budget(max_minutes=args.max_total_minutes)
        http = make_http(store.root, budget=budget, circuit=CircuitBreaker(threshold=60, cooldown=60.0),
                         max_attempts=3, read_timeout=60.0, connect_timeout=8.0,
                         retry_delay=1.0, retry_max_delay=8.0)
        cycles = 0
        stagnant = 0
        while True:
            active = store.active()
            current = len(active["members"]) if active else 0
            available = store.candidate_counts().get("fulltext_candidate", 0)
            artifacts = store.db.execute("SELECT count(*) FROM artifacts").fetchone()[0]
            if current >= args.target or available == 0:
                break
            if time.monotonic() - started >= args.max_total_minutes * 60:
                break
            cycles += 1
            retry = cycles > 2
            res = acquire(store, http, limit=min(args.batch_size, args.target - current + 5),
                          max_workers=args.workers, publish=False, retry_failed=retry)
            published = None
            if cycles % args.publish_every == 0 or res["succeeded"] == 0:
                published = publish_pending(store)
            state = {
                "target": args.target, "cycles": cycles, "artifacts": artifacts,
                "active_members": len(store.active()["members"]) if store.active() else 0,
                "active_chunks": len(store.active()["ids"]) if store.active() else 0,
                "last_cycle": res, "published": published, "candidate_counts": store.candidate_counts(),
                "budget": http.budget.as_dict(), "elapsed_seconds": round(time.monotonic() - started, 1),
                "stop_reason": http.stop_reason,
            }
            cp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            store.log.log("batch_cycle", cycles=cycles, attempted=res["attempted"],
                          succeeded=res["succeeded"], failed=res["failed"],
                          artifacts=state["artifacts"], active_members=state["active_members"])
            stagnant = stagnant + 1 if res["succeeded"] == 0 else 0
            if stagnant >= 3:
                break
            if http.stop_reason:
                break
        final = publish_pending(store)
        summary = {"target": args.target, "cycles": cycles, "final_release": final,
                   "artifacts": store.db.execute("SELECT count(*) FROM artifacts").fetchone()[0],
                   "active_members": len(store.active()["members"]) if store.active() else 0,
                   "active_chunks": len(store.active()["ids"]) if store.active() else 0,
                   "candidate_counts": store.candidate_counts(),
                   "budget": http.budget.as_dict(), "elapsed_seconds": round(time.monotonic() - started, 1)}
        cp_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    main()
