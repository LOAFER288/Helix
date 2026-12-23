"""A deterministic local baseline for Chroma. Never use automatic embeddings."""
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
from math import isfinite, log, sqrt
import re

from literature.evidence import checksum
from literature.europe_pmc import ImportProblem
from literature.registry import is_redirected_root

SETTINGS = {"model": "local-lexical-hash-v1", "dimension": 1024, "metric": "cosine",
            "endpoint": "offline", "collection_prefix": "helix_a_"}


def tokens(text):
    return re.findall(r"[a-z0-9α-ω]+|[\u4e00-\u9fff]", text.lower())


def vector(text):
    out = [0.] * SETTINGS["dimension"]
    for word, count in Counter(tokens(text)).items():
        raw = sha256(word.encode()).digest()
        out[int.from_bytes(raw[:4], "big") % len(out)] += (1 + log(count)) * (1 if raw[4] & 1 else -1)
    norm = sqrt(sum(x*x for x in out))
    if not norm or not isfinite(norm):
        raise ImportProblem("Invalid local vector")
    return [x/norm for x in out]


@contextmanager
def collection(root, m, create=False):
    import chromadb
    from chromadb.config import Settings

    directory = root / "research_vectors"
    if m["vectors"] != SETTINGS or is_redirected_root(directory) or (not create and not directory.is_dir()):
        raise ImportProblem("Vector snapshot unavailable")
    name = SETTINGS["collection_prefix"] + m["gen"]
    client = chromadb.PersistentClient(path=str(directory), settings=Settings(anonymized_telemetry=False))
    try:
        if create:
            yield client.create_collection(name=name, metadata={"hnsw:space": "cosine"},
                                           embedding_function=None)
        else:
            yield client.get_collection(name=name, embedding_function=None)
    finally:
        client.close()


def build(root, m, items):
    hashes = {i["chunk_id"]: checksum(i["input"]) for i in items}
    m["vector_inputs"] = hashes
    with collection(root, m, create=True) as col:
        for start in range(0, len(items), 64):
            batch = items[start:start+64]
            # Compute each keyed record directly, no positional provider responses.
            col.add(ids=[i["chunk_id"] for i in batch],
                    embeddings=[vector(i["input"]) for i in batch],
                    metadatas=[dict(gen=m["gen"], artifact=i["artifact_id"], layer=i["layer"],
                                    sha=hashes[i["chunk_id"]], model=SETTINGS["model"]) for i in batch])
    verify(root, m)


def verify(root, m):
    with collection(root, m) as col:
        data = col.get(include=["metadatas"])
        validate(m, data["ids"], data["metadatas"])
        if sorted(data["ids"]) != m["ids"]:
            raise ImportProblem("Incomplete vector collection")


def validate(m, ids, meta):
    if len(ids) != len(set(ids)) or len(ids) != len(meta):
        raise ImportProblem("Vector result shape mismatch")
    for cid, md in zip(ids, meta):
        if (md["gen"] != m["gen"] or md["model"] != SETTINGS["model"]
                or md["sha"] != m["vector_inputs"][cid]):
            raise ImportProblem("Vector identity mismatch")


def rank(root, m, words, selected, layer, limit):
    where = {"artifact": {"$in": selected}}
    if layer:
        where = {"$and": [where, {"layer": layer}]}
    with collection(root, m) as col:
        if col.count() != len(m["ids"]):
            raise ImportProblem("Vector count mismatch")
        data = col.query(query_embeddings=[vector(" ".join(words))], where=where,
                         n_results=min(limit, len(m["ids"])), include=["metadatas", "distances"])
    ids, meta, dist = (data[key][0] for key in ("ids", "metadatas", "distances"))
    validate(m, ids, meta)
    if len(ids) != len(dist) or not all(isfinite(d) for d in dist):
        raise ImportProblem("Invalid vector distances")
    return [cid for cid, d in zip(ids, dist) if d < 1]
