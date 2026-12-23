"""Owner CLI. No HTTP, model credentials, or changes to the legacy RAG index."""
import argparse
import json
import sqlite3
from time import monotonic

from literature.registry import OWNER, PILOT, storage_bytes
from literature.research import open_library


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for action in ("grant", "revoke"):
        p = sub.add_parser(action)
        p.add_argument("artifact")
        p.add_argument("--basis", required=True)
        p.add_argument("--sha256", required=action == "grant", default="")
    build = sub.add_parser("publish")
    build.add_argument("artifacts", nargs="+")
    build.add_argument("--hybrid", action="store_true")
    sub.add_parser("list")
    sub.add_parser("status")
    sub.add_parser("rollback").add_argument("generation")
    replay = sub.add_parser("replay")
    replay.add_argument("generation")
    replay.add_argument("chunk_id")
    ask = sub.add_parser("ask")
    ask.add_argument("query")
    ask.add_argument("--artifact")
    ask.add_argument("--fts", action="store_true")
    args = parser.parse_args()
    with open_library() as lib:
        action = args.command
        started = monotonic()
        if action in ("grant", "revoke"):
            lib.decide(args.artifact, args.sha256, args.basis, action == "grant")
            result = {action: args.artifact}
        elif action == "publish":
            m = lib.publish(args.artifacts, hybrid=args.hybrid)
            result = dict(generation=m["gen"], mode=m["mode"], chunks=len(m["ids"]),
                          members=lib.catalog(OWNER, m), excluded=m["excluded"])
        elif action == "rollback":
            lib.rollback(args.generation)
            result = {"rollback": args.generation}
        elif action == "status":
            result = {"events": [dict(row) for row in lib.db.execute("SELECT * FROM events ORDER BY rowid DESC LIMIT 20")]}
        elif action == "list":
            result = {"members": lib.catalog(OWNER)}
        elif action == "replay":
            result = lib.replay(args.generation, args.chunk_id, OWNER)
        else:
            from rag.agent import answer_query
            result = answer_query(args.query, library=lib, principal=OWNER, artifact=args.artifact,
                                  use_vector=not args.fts)
        print(json.dumps(dict(result, seconds=round(monotonic()-started, 4),
                              storage_bytes=storage_bytes(PILOT)), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, RuntimeError) as error:
        raise SystemExit(f"Local operation failed: {type(error).__name__}")
