"""L4 retrieval: metadata filtering, hybrid RRF, local vectors, reranking, hierarchical & multi-doc."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from math import log
from pathlib import Path
import re
import statistics
import time

import numpy as np

from literature.local_vectors import SETTINGS, vector
from literature.passages import terms

from .taxonomy import abbreviation_expansion


class VectorIndex:
    """Cached deterministic local lexical-hash vectors for one release generation."""

    def __init__(self, store):
        self.store = store
        active = store.active()
        self.gen = active["gen"] if active else None
        self.dir = store.root / "index"
        self.ids_path = self.dir / f"ids_{self.gen}.json"
        self.mat_path = self.dir / f"vec_{self.gen}.npy"
        self.ids = None
        self.mat = None
        self.meta = {}

    def ensure(self):
        if self.ids is not None and self.mat is not None:
            return self
        if self.ids_path.is_file() and self.mat_path.is_file():
            self.ids = json.loads(self.ids_path.read_text("utf-8"))
            self.mat = np.load(self.mat_path)
            for row in self.store.db.execute(
                    "SELECT cid, artifact_id, work_id, layer, year, directions FROM chunks WHERE gen=?",
                    (self.gen,)):
                self.meta[row["cid"]] = {"artifact_id": row["artifact_id"], "work_id": row["work_id"],
                                         "layer": row["layer"], "year": row["year"],
                                         "directions": json.loads(row["directions"] or "[]")}
            return self
        m = self.store.active()
        if m["gen"] != self.gen:
            raise RuntimeError("Release changed during vector build")
        rows = self.store.db.execute("SELECT cid, artifact_id, work_id, layer, year, directions, payload "
                                     "FROM chunks WHERE gen=? ORDER BY cid", (self.gen,)).fetchall()
        ids, vecs = [], []
        for row in rows:
            item = json.loads(row["payload"])
            ids.append(row["cid"])
            vecs.append(vector(item["input"]))
            self.meta[row["cid"]] = {"artifact_id": row["artifact_id"], "work_id": row["work_id"],
                                     "layer": row["layer"], "year": row["year"],
                                     "directions": json.loads(row["directions"] or "[]")}
        self.ids = ids
        self.mat = np.asarray(vecs, dtype=np.float32)
        np.save(self.mat_path, self.mat)
        self.ids_path.write_text(json.dumps(ids), encoding="utf-8")
        return self

    def rank(self, query, *, filters=None, limit=20):
        if not self.gen:
            return []
        self.ensure()
        q = np.asarray(vector(" ".join(abbreviation_expansion(query))), dtype=np.float32)
        scores = self.mat @ q
        allowed = []
        for idx, cid in enumerate(self.ids):
            md = self.meta[cid]
            if filters and not _match_filters(md, filters):
                continue
            allowed.append((float(scores[idx]), cid))
        allowed.sort(key=lambda x: (-x[0], x[1]))
        return [cid for _, cid in allowed[:limit]]


def _match_filters(md, filters):
    if filters.get("artifact") and md["artifact_id"] != filters["artifact"]:
        return False
    if filters.get("layer") and md["layer"] != filters["layer"]:
        return False
    if filters.get("year_from") and int(md["year"] or 0) < int(filters["year_from"]):
        return False
    if filters.get("year_to") and int(md["year"] or 9999) > int(filters["year_to"]):
        return False
    if filters.get("direction") and filters["direction"] not in md["directions"]:
        return False
    return True


def rrf(rankings, k=60):
    scores = defaultdict(float)
    for ids in rankings:
        for pos, cid in enumerate(ids, 1):
            scores[cid] += 1.0 / (k + pos)
    return sorted(scores, key=lambda cid: (-scores[cid], cid))


IDENT_RE = re.compile(r"^(?=.*[a-z])(?=.*\d)[a-z0-9]{5,}$")


def idf_stats(store):
    """Document frequency weights and counts over the active release."""
    gen = store.active()["gen"]
    df = Counter()
    total = 0
    for row in store.db.execute("SELECT body FROM fts_" + gen):
        total += 1
        for w in set(terms(row["body"] or "")):
            df[w] += 1
    return {w: log((total + 1) / (n + 1)) + 1.0 for w, n in df.items()}, total, df


def idf_weights(store):
    """Document frequency weights over the active release for IDF-aware scoring."""
    weights, total, _ = idf_stats(store)
    return weights, total


def rerank(query, hits, *, weights=None, boost_sections=("results", "methods", "materials")):
    """Deterministic local reranker: IDF-weighted distinctive term coverage, no LLM."""
    words = set(terms(query))
    if not words:
        return hits
    weights = weights or {}

    def score(hit):
        text = (hit.get("text") or "").lower()
        sec = " ".join(hit.get("section") or []).lower()
        got = [w for w in words if re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text)]
        denom = sum(weights.get(w, 1.0) for w in words) or 1.0
        cov = sum(weights.get(w, 1.0) for w in got) / denom
        sec_boost = 0.03 if any(s in sec for s in boost_sections) else 0.0
        layer_boost = 0.02 if hit.get("layer") == "L2" else 0.0
        return cov + sec_boost + layer_boost

    return sorted(hits, key=lambda h: (-score(h), h["chunk_id"]))


def evidence_gate(query, hits, *, weights=None, df=None, threshold=0.35):
    """Abstain when IDF-weighted distinctive query terms are not supported by evidence.

    Unique alphanumeric identifiers (e.g. trial numbers, compound codes, sequence IDs)
    are hard constraints: if such an identifier is absent from the entire active corpus,
    no amount of generic domain-word overlap can make the question answerable; if it is
    present in the corpus, a supporting chunk must actually mention it.
    """
    words = set(terms(query))
    if not words or not hits:
        return False, 0.0
    ident = sorted(w for w in words if IDENT_RE.match(w))
    if df is not None and any(df.get(w, 0) == 0 for w in ident):
        return False, 0.0
    weights = weights or {}
    denom = sum(weights.get(w, 1.0) for w in words) or 1.0
    best = 0.0
    for h in hits:
        txt = (h.get("text") or "").lower()
        if any(not re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", txt) for w in ident):
            continue
        got = sum(weights.get(w, 1.0) for w in words
                  if re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", txt))
        best = max(best, got / denom)
    return best >= threshold, round(best, 4)


def hierarchical(store, query, *, doc_limit=5, k=10, filters=None):
    """First identify relevant papers, then search within those papers."""
    words = terms(query)
    work_scores = defaultdict(float)
    for w in words:
        for row in store.db.execute("SELECT work_id FROM candidates WHERE "
                                    "(title LIKE ? OR abstract LIKE ?) AND relevance_score>=0.3",
                                    (f"%{w}%", f"%{w}%")):
            work_scores[row["work_id"]] += 1.0
    for row in store.db.execute("SELECT DISTINCT work_id FROM chunks WHERE gen=?", (store.active()["gen"],)):
        work_scores.setdefault(row["work_id"], 0.0)
    top_works = [wid for wid, _ in sorted(work_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:doc_limit]]
    hits = []
    for wid in top_works:
        sub = store.search(query, k=max(1, k // max(len(top_works), 1)),
                           artifact=filters.get("artifact") if filters else None,
                           use_vector=False)
        for h in sub["hits"]:
            if h["work_id"] == wid:
                hits.append(h)
    # Deduplicate by chunk id, keep capped k
    seen, out = set(), []
    for h in hits:
        if h["chunk_id"] not in seen:
            seen.add(h["chunk_id"])
            out.append(h)
        if len(out) >= k:
            break
    return out


def multi_document(store, query, *, k=10):
    """Split comparison questions and retrieve each target paper separately."""
    parts = [p.strip() for p in re.split(r"\b(?:versus|vs\.?|compared with|and)\b", query, flags=re.I) if p.strip()]
    if len(parts) < 2:
        return {"split": False, "hits": []}
    seen, hits = set(), []
    for part in parts[:4]:
        for h in store.search(part, k=max(2, k // len(parts[:4])))["hits"]:
            if h["chunk_id"] not in seen:
                seen.add(h["chunk_id"])
                hits.append(h)
    return {"split": True, "subqueries": parts[:4], "hits": hits[:k]}


class Retriever:
    def __init__(self, store):
        self.store = store
        self.vec = None
        self._weights = None
        self._df = None
        self._replay_cache = {"artifacts": {}, "parses": {}}
        # Default chosen by L7 ablation on the real snapshot (hybrid RRF outperformed
        # rerank/hierarchical variants on Recall@5/10 and nDCG@10).
        self.default_strategy = "hybrid"

    def _vector(self):
        if self.vec is None:
            self.vec = VectorIndex(self.store)
        return self.vec

    def weights(self):
        if self._weights is None:
            self._weights, _, self._df = idf_stats(self.store)
        return self._weights

    def df(self):
        self.weights()
        return self._df

    def run(self, query, *, strategy=None, k=10, filters=None, expand=False):
        t0 = time.perf_counter()
        strategy = strategy or self.default_strategy
        filters = filters or {}
        if not self.store.active():
            return {"strategy": strategy, "query": query, "k": k, "hits": [],
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 3)}
        q = query
        if expand:
            q = " ".join(abbreviation_expansion(query))
        cache = self._replay_cache
        bm = self.store.search(q, k=max(k * 3, 30), cache=cache, **{
            key: val for key, val in filters.items()
            if key in ("artifact", "layer", "year_from", "year_to", "direction")
        })
        bm_hits = bm["hits"]
        vids = self._vector().rank(q, filters=filters, limit=max(k * 3, 30))
        by_id = {h["chunk_id"]: h for h in bm_hits}
        for cid in vids:
            if cid not in by_id:
                try:
                    by_id[cid] = self.store.replay(bm["generation"], cid, cache=cache)
                except Exception:  # noqa: BLE001
                    continue
        if strategy == "bm25_only":
            hits = bm_hits[:k]
        elif strategy == "dense_only":
            hits = [by_id[cid] for cid in vids if cid in by_id][:k]
        elif strategy == "hybrid":
            hits = [by_id[cid] for cid in rrf([[h["chunk_id"] for h in bm_hits], vids]) if cid in by_id][:k]
        elif strategy == "hybrid_reranker":
            fused = [by_id[cid] for cid in rrf([[h["chunk_id"] for h in bm_hits], vids]) if cid in by_id][:k * 3]
            hits = rerank(query, fused, weights=self.weights())[:k]
        elif strategy == "hybrid_hierarchical":
            fused = [by_id[cid] for cid in rrf([[h["chunk_id"] for h in bm_hits], vids]) if cid in by_id][:k * 3]
            chosen = {h["work_id"] for h in rerank(query, fused, weights=self.weights())[:max(2, k // 2)]}
            hits = rerank(query, [h for h in fused if h["work_id"] in chosen], weights=self.weights())[:k]
        else:
            raise ValueError(f"Unknown strategy: {strategy}")
        return {"strategy": strategy, "query": query, "k": k, "hits": hits,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 3)}


def recall_at_k(retrieved, relevant, k):
    if not relevant:
        return None
    return sum(1 for x in retrieved[:k] if x in relevant) / len(relevant)


def mrr(retrieved, relevant):
    if not relevant:
        return None
    for pos, x in enumerate(retrieved, 1):
        if x in relevant:
            return 1.0 / pos
    return 0.0


def ndcg_at_k(retrieved, relevant, k):
    if not relevant:
        return None
    dcg = sum((1.0 / log(pos + 2, 2)) for pos, x in enumerate(retrieved[:k]) if x in relevant)
    ideal = sum((1.0 / log(pos + 2, 2)) for pos in range(min(k, len(relevant))))
    return dcg / ideal if ideal else 0.0


def ablation(store, questions, strategies=("bm25_only", "dense_only", "hybrid",
                                           "hybrid_reranker", "hybrid_hierarchical"), k=10):
    """Run same snapshot, same questions, same scoring rules across strategies."""
    r = Retriever(store)
    results = {}
    for strat in strategies:
        lat, rec5, rec10, mrrs, ndcg = [], [], [], [], []
        per_q = []
        for q in questions:
            out = r.run(q["query"], strategy=strat, k=k)
            ids = [h["chunk_id"] for h in out["hits"]]
            rel = set(q.get("relevant_chunks") or [])
            lat.append(out["latency_ms"])
            if rel:
                rec5.append(recall_at_k(ids, rel, 5))
                rec10.append(recall_at_k(ids, rel, 10))
                mrrs.append(mrr(ids, rel))
                ndcg.append(ndcg_at_k(ids, rel, 10))
            per_q.append({"query": q["query"], "retrieved": ids[:10],
                          "hit_works": list(dict.fromkeys(h["work_id"] for h in out["hits"]))})
        results[strat] = {
            "questions": len(questions),
            "recall@5": round(statistics.mean(rec5), 4) if rec5 else None,
            "recall@10": round(statistics.mean(rec10), 4) if rec10 else None,
            "mrr": round(statistics.mean(mrrs), 4) if mrrs else None,
            "ndcg@10": round(statistics.mean(ndcg), 4) if ndcg else None,
            "p50_ms": round(statistics.median(lat), 3),
            "p95_ms": round(sorted(lat)[int(0.95 * (len(lat) - 1))], 3),
            "per_query": per_q,
        }
    return results
