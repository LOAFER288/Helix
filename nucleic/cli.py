"""Helix 里程碑 B 命令行入口（本地离线、零付费 API）。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.request import Request, urlopen

from nucleic.db import integrity_check, json_dump
from nucleic.extraction import extract_patent, persist_candidates
from nucleic.io_excel import export_from_store, preview_import
from nucleic.profiles import make_profile, nl_to_profile
from nucleic.store import Store
from nucleic.tasks import create_task, run_patent_extraction_task


def _store(args) -> Store:
    return Store(args.db)


def _fetch_google_patents_html(publication: str, lang: str = "en") -> dict:
    """从公开 Google Patents 页面获取出版方文本层，保存为受控辅助证据。"""
    url = f"https://patents.google.com/patent/{publication}/{lang}"
    req = Request(url, headers={"User-Agent": "HelixResearch/1.0 (academic offline curation)"})
    with urlopen(req, timeout=30) as resp:
        data = resp.read()
    return {"url": url, "html": data.decode("utf-8", errors="replace")}


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m nucleic.cli", description="Helix Milestone B")
    parser.add_argument("--db", default=None, help="独立小核酸 SQLite 路径")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-db")
    sub.add_parser("status")

    p = sub.add_parser("nl-profile")
    p.add_argument("text")

    p = sub.add_parser("fetch-aux")
    p.add_argument("publication")
    p.add_argument("--lang", default="en")
    p.add_argument("--out", required=True)

    p = sub.add_parser("extract")
    p.add_argument("--pdf", required=True)
    p.add_argument("--profile", default="full_experiment")
    p.add_argument("--html", default=None)
    p.add_argument("--st25", default=None)
    p.add_argument("--st26", default=None)
    p.add_argument("--task-id", default=None)

    p = sub.add_parser("preview-import")
    p.add_argument("path")
    p.add_argument("--sheet", default=None)
    p.add_argument("--map", default=None, help="JSON 字段映射")

    p = sub.add_parser("export")
    p.add_argument("--kind", required=True,
                   choices=["raw", "normalized", "approved", "training", "exceptions", "evidence"])
    p.add_argument("--out", required=True)
    p.add_argument("--format", default="helix_generic")

    p = sub.add_parser("review")
    p.add_argument("--entity", required=True)
    p.add_argument("--id", type=int, required=True)
    p.add_argument("--decision", required=True)
    p.add_argument("--reviewer", required=True)
    p.add_argument("--reason", default="")

    args = parser.parse_args()
    store = _store(args)

    if args.cmd == "init-db":
        print(json_dump({"init": "ok", **integrity_check(args.db), "db": str(store.path)}))
    elif args.cmd == "status":
        print(json_dump(integrity_check(args.db)))
    elif args.cmd == "nl-profile":
        print(json_dump(nl_to_profile(args.text)))
    elif args.cmd == "fetch-aux":
        result = _fetch_google_patents_html(args.publication, args.lang)
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(result["html"].encode("utf-8"))
        print(json_dump({"url": result["url"], "bytes": out.stat().st_size, "path": str(out)}))
    elif args.cmd == "extract":
        profile = make_profile(args.profile)
        paths = [args.pdf] + [x for x in (args.html, args.st25, args.st26) if x]
        if args.task_id:
            created = create_task(store, task_id=args.task_id, profile_key=args.profile,
                                  input_paths=paths)
            if created["created"]:
                output = run_patent_extraction_task(
                    store, args.task_id, pdf_path=args.pdf,
                    publisher_html_path=args.html, sequence_listing_path=args.st25,
                    st26_path=args.st26)
            else:
                output = {"reused_existing_task": created["task"]["task_id"]}
            print(json_dump(output))
        else:
            bundle = extract_patent(
                store, pdf_path=args.pdf, profile=profile,
                publisher_html_path=args.html, sequence_listing_path=args.st25,
                st26_path=args.st26)
            counts = persist_candidates(store, bundle)
            print(json_dump({"metadata": bundle["metadata"], "counts": counts,
                             "evidence_keys": len(bundle["evidence_keys"]),
                             "low_confidence_pages": bundle["low_confidence_pages"]}))
    elif args.cmd == "preview-import":
        cmap = json.loads(args.map) if args.map else None
        info = preview_import(args.path, column_map=cmap, sheet=args.sheet)
        info["preview"] = info["preview"][:10]
        print(json_dump(info))
    elif args.cmd == "export":
        print(json_dump(export_from_store(store, kind=args.kind,
                                          out_path=args.out, format_name=args.format)))
    elif args.cmd == "review":
        rid = store.review(entity_type=args.entity, entity_id=args.id, reviewer=args.reviewer,
                           decision=args.decision, reason=args.reason)
        print(json_dump({"review_event_id": rid}))


if __name__ == "__main__":
    main()
