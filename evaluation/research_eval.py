"""Local owner pilot only. Never output article text, queries from logs, or credentials."""
from collections import Counter
import json
from time import monotonic

from literature.evidence import path_label
from literature.registry import OWNER, storage_bytes
from literature.research import open_library
from rag.agent import answer_query

A, B, C = "PMC13859163", "PMC13807583", "PMC13725365"
STAT_A = (A, "body[1]/sec[3]/sec[13]/p[1]")
STAT_B = (B, "body[1]/sec[2]/sec[13]/p[1]")
ABSTRACT = "front[1]/article-meta[1]/abstract[1]/p[1]"
CASES = [
    ("统计分析", A, "L2", [STAT_A]),
    ("GraphPad Prism", B, "L2", [STAT_B]),
    ("统计分析", None, "L2", [STAT_A, STAT_B]),
    ("repeated measures", B, "L2", [(B, "body[1]/sec[2]/sec[13]/p[2]")]),
    ("结论", A, "L2", [(A, "body[1]/sec[4]/p[1]")]),
    ("conflicts", C, "L2", [(C, "body[1]/sec[1]/p[1]")]),
    ("data supporting", C, "L2", [(C, "body[1]/sec[4]/p[1]")]),
    ("endometriosis", B, "L1", [(B, ABSTRACT)]),
    ("nanoplatforms", A, "L1", [(A, ABSTRACT)]),
    ("RNAi therapeutics", C, "L2", [(C, "body[1]/p[1]")]),
    ("quasar spectroscopy", None, None, []),
    ("GraphPad Prism", B, "L1", []),
]


def run(lib, vector):
    docs = {d["identifiers"]["pmcid"]: d["artifact_id"] for d in lib.catalog(OWNER)}
    if set(docs) != {A, B, C}:
        raise ValueError("Approved pilot set changed")
    started = monotonic()
    counts = Counter()
    recalls, rr, results = [], [], []
    for n, (query, pmc, layer, expected) in enumerate(CASES, 1):
        result = answer_query(query, library=lib, principal=OWNER, artifact=docs.get(pmc),
                              layer=layer, use_vector=vector, literature_route="rag")
        positions = []
        counts[result["retrieval"]["mode"]] += 1
        for h, claim in zip(result["sources"], result["claims"], strict=True):
            ref = lib.replay(claim["generation"], claim["chunk_id"], OWNER)
            if (h["text"] != ref["text"] or claim["ranges"] != ref["ranges"]
                    or layer and h["layer"] != layer or claim["semantic_status"] != "unreviewed"):
                raise ValueError("Citation mismatch")
            counts["replayed"] += 1
            positions.append((h["identifiers"]["pmcid"], path_label(h["ranges"][0]["location"]["path"])
                              .removeprefix("/article[1]/")))
        ranks = [positions.index(gold)+1 if gold in positions else 0 for gold in expected]
        if expected:
            recalls.append(sum(bool(r) for r in ranks)/len(ranks))
            rr.append(max((1/r for r in ranks if r), default=0))
            counts["covered"] += int(all(ranks))
        else:
            counts["abstain"] += int(not positions and result["evidence_status"] == "insufficient_evidence")
        results.append([n, ranks, len(positions)])
    return dict(vector=vector, scores=counts, recall5=sum(recalls)/len(recalls), mrr5=sum(rr)/len(rr),
                seconds=round(monotonic()-started, 3), details=results)


if __name__ == "__main__":
    with open_library() as library:
        for vector in (False, True):
            print(json.dumps(run(library, vector)))
        print("bytes", storage_bytes(library.registry.root))
