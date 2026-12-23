"""Literature registration, local parsing and evidence replay."""

import argparse
from contextlib import closing
from dataclasses import asdict
import sqlite3
import sys

from literature.europe_pmc import EuropePMC, ImportProblem
from literature.parse_store import ParseStore
from literature.registry import PILOT, Registry, json_text, storage_bytes


def identifier(token):
    namespace, sep, value = token.partition(":")
    if not sep or namespace.lower() not in {"doi", "pmid", "pmcid"} or not value:
        raise argparse.ArgumentTypeError("Use doi:10..., pmid:123 or pmcid:PMC123")
    return namespace.lower(), value


def parse_command(args, registry):
    with closing(ParseStore(registry)) as store:
        if args.command == "parse-authorize":
            return store.authorize(args.artifact_id, args.sha256, args.basis)
        if args.command == "parse-list":
            return {"artifacts": store.list_allowed()}
        if args.command == "parse-status":
            return store.status(args.artifact_id)
        if args.command == "parse-show":
            _, payload = store.load(args.parse_id)
            payload["anchors"] = {key: {k: v for k, v in anchor.items() if k != "text"}
                                  for key, anchor in payload["anchors"].items()}
            return payload
        if args.command == "parse-replay":
            return store.replay(args.parse_id, args.anchor_id, args.start, args.end)
        if not 1 <= len(args.artifact_ids) <= 10:
            raise ImportProblem("Parse requires between 1 and 10 explicit artifact IDs")
        return {"results": [store.parse(artifact_id) for artifact_id in dict.fromkeys(args.artifact_ids)]}


def main(argv=None, *, client_factory=EuropePMC):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=str, default=str(PILOT), help="Private pilot root")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Verify directory access and initialize the registry")
    search = sub.add_parser("search", help="Search Europe PMC metadata")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=10)
    lookup = sub.add_parser("lookup", help="Resolve an exact DOI, PMID or PMCID")
    lookup.add_argument("identifier", type=identifier)
    ingest = sub.add_parser("import", help="Incrementally register up to 10 approved candidates")
    ingest.add_argument("batch_id")
    ingest.add_argument("identifiers", type=identifier, nargs="+")
    ingest.add_argument("--mode", choices=("incremental",), default="incremental")
    show = sub.add_parser("report", help="Read the registry's batch manifest")
    show.add_argument("batch_id")
    grant = sub.add_parser("parse-authorize", help="Record explicit owner approval for one exact original")
    grant.add_argument("artifact_id")
    grant.add_argument("--sha256", required=True)
    grant.add_argument("--basis", required=True)
    sub.add_parser("parse-list", help="List the originals currently approved for local parsing")
    parse = sub.add_parser("parse", help="Parse one or more approved originals locally")
    parse.add_argument("artifact_ids", nargs="+")
    status = sub.add_parser("parse-status", help="Show products and failures for an approved original")
    status.add_argument("artifact_id")
    structure = sub.add_parser("parse-show", help="Show structure and locate evidence in a parse")
    structure.add_argument("parse_id")
    replay = sub.add_parser("parse-replay", help="Verify and replay the original range for an anchor")
    replay.add_argument("parse_id")
    replay.add_argument("anchor_id")
    replay.add_argument("--start", type=int)
    replay.add_argument("--end", type=int)
    args = parser.parse_args(argv)
    client = None
    try:
        if args.command in {"search", "lookup"}:
            client = client_factory()
            records = (client.search(args.query, args.limit) if args.command == "search"
                       else [client.lookup(*args.identifier)])
            print(json_text({"results": [asdict(record) for record in records],
                             "requests": client.requests}))
            return 0
        with closing(Registry(args.root)) as registry:
            if args.command == "init":
                result = {"database": str(registry.root / "registry.sqlite3"),
                          "storage_bytes": storage_bytes(registry.root), "acl_checked": True}
            elif args.command == "report":
                result = registry.batch_report(args.batch_id)
            elif args.command.startswith("parse"):
                result = parse_command(args, registry)
            else:
                client = client_factory()
                result = registry.import_batch(args.batch_id, args.identifiers, client, mode=args.mode)
            print(json_text(result))
        if args.command == "import" and result["state"] in {"paused", "partial"}:
            return 2
        if args.command == "parse" and any(row["status"] in {"denied", "parse_failed"}
                                           for row in result["results"]):
            return 2
        return 0
    except (ImportProblem, OSError, sqlite3.Error) as exc:
        print(json_text({"error": str(exc), "requests": getattr(client, "requests", 0),
                         "fulltext_requests": getattr(client, "fulltext_requests", 0)}), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted. Resume using the same batch ID and member list.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
