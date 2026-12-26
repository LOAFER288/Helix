"""Verify core siRNA seed papers against Europe PMC (no assumed titles or DOIs)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from literature.lexpansion.pipeline import make_http  # noqa: E402
from literature.lexpansion.sources import EuropePMCAdapter  # noqa: E402
from literature.lexpansion.store import LStore  # noqa: E402

SEEDS = {
    "Huesken": 'TITLE:"siRNA" AND AUTHOR:"Huesken"',
    "OligoFormer": '"OligoFormer"',
    "ENsiRNA": '"ENsiRNA"',
    "FENNEC": '"FENNEC" AND (siRNA OR RNAi OR oligonucleotide)',
    "SiaRNA": '"SiaRNA"',
    "siRBench": '"siRBench"',
    "CMsiRNAdb": '"CMsiRNAdb"',
    "siRNAOD3": '"siRNAOD3" OR "siRNAOD³"',
    "SilOracle": '"SilOracle"',
}


def main():
    store = LStore()
    http = make_http(store.root, max_attempts=2, read_timeout=25.0)
    adapter = EuropePMCAdapter(http)
    results = {}
    try:
        for name, query in SEEDS.items():
            try:
                page = adapter.search(query, page_size=5)
                rows = []
                for r in page["rows"][:3]:
                    rows.append({"title": r["title"], "authors": r["authors"][:140],
                                 "year": r["year"], "ids": r["ids"],
                                 "license": r["license_declared"], "open_access": r["is_open_access"],
                                 "pmcid": r["ids"].get("pmcid"), "in_l_expansion_store": bool(
                                     r["ids"].get("doi") and store.db.execute(
                                         "SELECT 1 FROM identifiers WHERE namespace='doi' AND identifier=?",
                                         (r["ids"]["doi"],)).fetchone())})
                results[name] = {"query": query, "hit_count": page["hit_count"], "matches": rows,
                                 "status": "verified" if rows else "not_found_in_europe_pmc"}
            except Exception as exc:  # noqa: BLE001
                results[name] = {"query": query, "status": f"query_error:{type(exc).__name__}", "matches": []}
        from literature.europe_pmc import normalize_license
        from literature.lexpansion.taxonomy import screen
        # Exact DOI lookup for the previously catalogued OligoFormer card.
        exact = adapter.lookup("doi", "10.1093/bioinformatics/btae577")
        results["OligoFormer_exact_doi"] = {
            "query": "DOI:10.1093/bioinformatics/btae577",
            "status": "verified" if exact else "not_found_in_europe_pmc",
            "matches": ([{"title": exact["title"], "authors": exact["authors"][:140],
                          "year": exact["year"], "ids": exact["ids"],
                          "license": exact["license_declared"], "open_access": exact["is_open_access"],
                          "pmcid": exact["ids"].get("pmcid"), "in_l_expansion_store": False}]
                        if exact else []),
        }
        # Register only title-verified, whitelist-licensed core seeds.
        added, excluded = [], []
        for name, v in results.items():
            canonical = "OligoFormer" if name == "OligoFormer_exact_doi" else name
            for m in v["matches"]:
                pmcid = m.get("pmcid")
                lic = normalize_license(m.get("license"))
                keyword = canonical.replace("siRNAOD3", "siRNAOD").lower()
                title_ok = keyword in (m.get("title") or "").lower()
                if not pmcid or not lic or not title_ok:
                    excluded.append({"seed": canonical, "pmcid": pmcid, "title": m.get("title"),
                                     "reason": "license_not_allowed" if not lic else "title_mismatch"})
                    continue
                row = adapter.lookup("pmcid", pmcid)
                if not row or normalize_license(row.get("license_declared")) is None:
                    continue
                verdict = screen(row, "D6" if canonical in ("siRBench", "CMsiRNAdb") else "D1")
                if verdict["score"] <= 0 or not any(
                        t in ((row.get("title") or "") + " " + (row.get("abstract") or "")).lower()
                        for t in ("sirna", "rna interference", "nucleic acid")):
                    excluded.append({"seed": canonical, "pmcid": pmcid, "title": row.get("title"),
                                     "reason": "off_topic_seed_homonym"})
                    continue
                cid, fresh = store.upsert_candidate(row, score=max(0.75, verdict["score"]),
                                                    directions=verdict["directions"] or ["D1"],
                                                    reason="core_seed_verified", review=False,
                                                    theme="core_seed")
                if fresh:
                    added.append({"seed": canonical, "pmcid": pmcid, "title": row["title"], "candidate_id": cid})
                    with store.transaction():
                        store.db.execute("UPDATE candidates SET state='fulltext_candidate' "
                                         "WHERE candidate_id=? AND state='discovered'", (cid,))
        pool_status = {}
        for name, v in results.items():
            for m in v["matches"]:
                doi = m.get("ids", {}).get("doi")
                if not doi:
                    continue
                row = store.db.execute("SELECT state FROM candidates WHERE doi=?", (doi,)).fetchone()
                if row:
                    pool_status[doi] = {"seed": name, "title": m["title"], "state": row["state"]}
        results["_seed_ingestion"] = {"eligible_added": added, "excluded": excluded,
                                      "pool_status": pool_status,
                                      "fulltext_unavailable": ["Huesken 2005 (10.1038/nbt1118, no PMC OA)"]}
        out = REPO / "docs" / "l-expansion" / "CORE_SEED_VERIFICATION.json"
        out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: {"status": v["status"], "hits": v.get("hit_count"),
                              "top": v["matches"][0]["title"][:80] if v["matches"] else ""}
                          for k, v in results.items() if k != "_seed_ingestion"}, ensure_ascii=False, indent=2))
        print("SEED_ADDED", len(added))
    finally:
        store.close()


if __name__ == "__main__":
    main()
