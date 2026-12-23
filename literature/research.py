"""Single-owner local index. The only publication boundary is SQLite head."""
from contextlib import closing, contextmanager
import json
import re
import sqlite3
from uuid import uuid4

from literature.europe_pmc import ImportProblem, normalize_license
from literature.evidence import checksum
from literature.parse_store import ParseStore
from literature.passages import CONFIG, passages, passage_id, terms
from literature.registry import OWNER, PILOT, Registry, is_redirected_root, json_text, now

LOCAL = ("local_index", "local_read", "local_replay")
OUTBOUND = ("external_embedding", "external_llm")
SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions(
 seq INTEGER PRIMARY KEY, artifact TEXT, sha TEXT, license TEXT, principal TEXT,
 action TEXT, allowed INTEGER, basis TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS releases(
 gen TEXT PRIMARY KEY, manifest TEXT NOT NULL, digest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS head(id INTEGER PRIMARY KEY CHECK(id=1), gen TEXT, digest TEXT);
CREATE TABLE IF NOT EXISTS chunks(
 gen TEXT, cid TEXT, artifact TEXT, layer TEXT, payload TEXT, PRIMARY KEY(gen,cid));
CREATE TABLE IF NOT EXISTS events(ts TEXT, gen TEXT, state TEXT, reason TEXT);
"""


@contextmanager
def open_library(root=PILOT):
    with closing(Registry(root)) as registry, closing(ParseStore(registry)) as store:
        with closing(Library(store)) as library:
            yield library


def fts(gen):
    if not re.fullmatch("[0-9a-f]{32}", gen):
        raise ImportProblem("Invalid release")
    return "fts_" + gen


class Library:
    """Only construct inside a trusted local owner process after Registry ACL checks."""

    def __init__(self, store):
        self.store = store
        self.registry = store.registry
        path = self.registry.root / "research.sqlite3"
        if is_redirected_root(path):
            raise ImportProblem("Redirected index")
        self.registry._space()
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def decide(self, artifact, sha, basis, grant=True):
        if not basis.strip():
            raise ImportProblem("Approval basis required")
        if grant:
            row = self.store.source(artifact)
            self.store.authorization(row)
            license_info = normalize_license(row["license_type"])
            if (row["sha256"] != sha or row["format"] != "xml"
                    or not license_info or not license_info[1]):
                raise ImportProblem("Unverified local indexing scope")
            self.store.original(row)
            license_id = row["current_license"]
        else:
            license_id = None  # Denial must work even when the source has disappeared.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.executemany("INSERT INTO decisions VALUES(NULL,?,?,?,?,?,?,?,?)", [
                (artifact, sha, license_id, OWNER, op, int(grant and op in LOCAL), basis, now())
                for op in (*LOCAL, *OUTBOUND, "qa_log", "web_display", "export", "file_download")])
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def check(self, artifact, action, principal):
        # No external grant issuer exists in this milestone. Neither operation can
        # inherit a local grant, even when provider credentials are installed.
        if action in OUTBOUND:
            raise ImportProblem(f"{action} denied: no provider approval or budget", status="denied")
        if principal != OWNER or action not in LOCAL:
            raise ImportProblem("Operation denied", status="denied")
        row = self.store.source(artifact)
        self.store.authorization(row)
        status = self.registry.db.execute("SELECT academic_status FROM versions WHERE version_id=?",
                                          (row["version_id"],)).fetchone()
        if not status or status[0] != "no_notice_in_metadata":
            raise ImportProblem("Academic status requires review", status="denied")
        decision = self.db.execute(
            "SELECT * FROM decisions WHERE artifact=? AND action=? AND principal=? ORDER BY seq DESC LIMIT 1",
            (artifact, action, principal)).fetchone()
        if (not decision or not decision["allowed"] or decision["license"] != row["current_license"]
                or decision["sha"] != row["sha256"] or not decision["basis"]):
            raise ImportProblem("No current local grant", status="denied")
        return row, decision["seq"]

    def member(self, aid):
        row, revision = self.check(aid, "local_index", OWNER)
        summary = self.store.parse(aid)
        if summary["status"] not in {"parsed", "cached"}:
            raise ImportProblem("Parsing unavailable")
        pid = summary["parse_id"]
        _, p = self.store.load(pid)
        if p["status"] != "parsed" or not p["stats"]["body_paragraphs"]:
            raise ImportProblem("Incomplete JATS body")
        v = self.registry.db.execute("SELECT * FROM versions WHERE version_id=?", (row["version_id"],)).fetchone()
        ids = dict(self.registry.db.execute(
            "SELECT namespace,identifier FROM external_identifiers WHERE version_id=?", (row["version_id"],)))
        payload_sha = self.store.db.execute("SELECT payload_sha256 FROM products WHERE parse_id=?", (pid,)).fetchone()[0]
        return dict(p["identity"], sha=row["sha256"], license=row["current_license"],
                    license_type=row["license_type"], revision=revision, title=row["title"],
                    source=row["source_url"], identifiers=ids, version=v["version_type"],
                    parser=p["parser_version"], config=p["config"], payload_sha=payload_sha)

    def _current(self, m, principal, action):
        row, rev = self.check(m["artifact_id"], "local_index", principal)
        self.check(m["artifact_id"], action, principal)
        if (row["sha256"], row["current_license"], rev, row["version_id"], row["work_id"]) != (
                m["sha"], m["license"], m["revision"], m["version_id"], m["work_id"]):
            raise ImportProblem("Stale approval or identity", status="denied")
        rec = self.store.db.execute("SELECT payload_sha256 FROM products WHERE parse_id=?", (m["parse_id"],)).fetchone()
        if not rec or rec[0] != m["payload_sha"]:
            raise ImportProblem("Evidence snapshot unavailable")
        return row

    def active(self):
        row = self.db.execute("SELECT gen,digest FROM head WHERE id=1").fetchone()
        return self.release(row[0], row[1]) if row else None

    def release(self, gen, expected=None):
        result = self.db.execute("SELECT manifest,digest FROM releases WHERE gen=?", (gen,)).fetchone()
        if not result or checksum(result[0]) != result[1] or (expected and result[1] != expected):
            raise ImportProblem("Unverified release")
        manifest = json.loads(result[0])
        if manifest["gen"] != gen or manifest["config"] != CONFIG:
            raise ImportProblem("Incompatible release")
        return manifest

    def catalog(self, principal, manifest=None):
        m = manifest or self.active()
        allowed = []
        for doc in m["members"] if m else []:
            try:
                self._current(doc, principal, "local_read")
            except ImportProblem as exc:
                if exc.status != "denied":
                    raise
                continue
            allowed.append(doc)
        return allowed

    def _validate(self, m):
        gen = m["gen"]
        expected = set(m["ids"])
        found = set()
        rows = self.db.execute(f"SELECT c.*, f.body, f.section, f.title FROM chunks c "
                               f"JOIN {fts(gen)} f ON c.cid=f.cid WHERE c.gen=?", (gen,))
        for row in rows:
            item = json.loads(row["payload"])
            if (passage_id(item) != row["cid"] or item["chunk_id"] != row["cid"]
                    or row["artifact"] != item["artifact_id"] or row["layer"] != item["layer"]
                    or (row["body"], row["section"], row["title"]) != (
                        item["text"], "\n".join(item["section"]), item["title"])):
                raise ImportProblem("Index content mismatch")
            found.add(row["cid"])
        if (found != expected or len(expected) != self.db.execute(
                f"SELECT count(*) FROM {fts(gen)}").fetchone()[0] or len(expected) != self.db.execute(
                    "SELECT count(*) FROM chunks WHERE gen=?", (gen,)).fetchone()[0]):
            raise ImportProblem("Incomplete index")

    def _switch(self, m, parent, event):
        current = self.active()
        if (current and current["gen"]) != parent:
            raise ImportProblem("Publication conflict")
        self._validate(m)
        for member in m["members"]:
            self._current(member, OWNER, "local_index")
        self.registry._space()
        self.db.execute("INSERT OR REPLACE INTO head VALUES(1,?,?)", (m["gen"], checksum(json_text(m))))
        self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (now(), m["gen"], event, ""))

    def prepare(self, doc):
        row, product = self.store.load(doc["parse_id"])
        if any(product["identity"][k] != doc[k] for k in ("artifact_id", "version_id", "work_id")):
            raise ImportProblem("Source identity changed")
        self.store.original(row)
        parts = list(passages(product, doc["title"]))
        if not any(item["layer"] == "L2" for item in parts):
            raise ImportProblem("No body passages")
        return parts

    def publish(self, artifacts, *, hybrid=False, allow_downgrade=False):
        if not artifacts or len(artifacts) > 120:
            raise ImportProblem("Specify 1–120 approved originals")
        gen = uuid4().hex
        previous = self.active()
        if previous and previous["mode"] == "hybrid" and not hybrid and not allow_downgrade:
            raise ImportProblem("Refusing to downgrade an active hybrid index to FTS-only "
                                "without explicit approval")
        parent = previous and previous["gen"]
        try:
            members = {d["version_id"]: d for d in previous["members"]} if previous else {}
            for aid in dict.fromkeys(artifacts):
                doc = self.member(aid)
                members[doc["version_id"]] = doc
            # Never treat omission from an incremental input as deletion.
            # Only explicit withdrawal / changed rights can exclude old members.
            included, excluded, items = [], [], []
            for doc in members.values():
                try:
                    self._current(doc, OWNER, "local_index")
                except ImportProblem as exc:
                    if exc.status != "denied" or doc["artifact_id"] in artifacts:
                        raise
                    excluded.append(doc["artifact_id"])
                    continue
                parts = self.prepare(doc)
                items.extend(parts)
                included.append(dict(doc, count=len(parts)))
            mode = "hybrid" if hybrid else "fts_only"
            m = dict(gen=gen, parent=parent, mode=mode, members=included, excluded=excluded,
                     ids=sorted(i["chunk_id"] for i in items), config=CONFIG, created=now())
            if hybrid:
                from literature.local_vectors import SETTINGS
                m["vectors"] = SETTINGS
            if previous and all(previous.get(k) == m.get(k) for k in ("members", "ids", "mode", "vectors")):
                self._validate(previous)
                return previous
            if self.registry._space() < 4 * len(json_text(items).encode()) + (16 << 20 if hybrid else 0):
                raise ImportProblem("Insufficient space for new release")
            if hybrid:
                from literature.local_vectors import build
                build(self.registry.root, m, items)
            self.db.execute("BEGIN IMMEDIATE")
            table = fts(gen)
            self.db.execute(f"CREATE VIRTUAL TABLE {table} USING fts5("
                            "cid UNINDEXED,title,section,body,tokenize='porter unicode61')")
            self.db.executemany("INSERT INTO chunks VALUES(?,?,?,?,?)", [
                (gen, i["chunk_id"], i["artifact_id"], i["layer"], json_text(i)) for i in items])
            self.db.executemany(f"INSERT INTO {table} VALUES(?,?,?,?)", [
                (i["chunk_id"], i["title"], "\n".join(i["section"]), i["text"]) for i in items])
            serialized = json_text(m)
            self.db.execute("INSERT INTO releases VALUES(?,?,?)", (gen, serialized, checksum(serialized)))
            self._switch(m, parent, "published")
            self.db.commit()
            return m
        except BaseException as exc:
            self.db.rollback()
            self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (now(), gen, "failed", type(exc).__name__))
            raise

    def rollback(self, gen):
        m = self.release(gen)
        parent = self.active()["gen"]
        if m["mode"] == "hybrid":
            from literature.local_vectors import verify
            verify(self.registry.root, m)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self._switch(m, parent, "rollback")
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def replay(self, gen, cid, principal):
        m = self.release(gen)
        if cid not in m["ids"]:
            raise ImportProblem("Unknown reference")
        row = self.db.execute("SELECT artifact FROM chunks WHERE gen=? AND cid=?", (gen, cid)).fetchone()
        member = next((d for d in m["members"] if row and d["artifact_id"] == row[0]), None)
        if not member:
            raise ImportProblem("No source")
        self._current(member, principal, "local_read")
        self._current(member, principal, "local_replay")
        item = json.loads(self.db.execute("SELECT payload FROM chunks WHERE gen=? AND cid=?", (gen, cid)).fetchone()[0])
        if (passage_id(item) != cid or item["chunk_id"] != cid or any(
                item[k] != member[k] for k in ("parse_id", "artifact_id", "version_id", "work_id"))):
            raise ImportProblem("Reference mismatch")
        verified = []
        for r in item["ranges"]:
            actual = self.store.replay(item["parse_id"], r["anchor_id"], *r["range"])
            if actual["text_sha256"] != r["sha256"] or actual["anchor"]["location"] != r["location"]:
                raise ImportProblem("Original mismatch")
            verified.append(actual["text"])
        if "\n".join(verified) != item["text"]:
            raise ImportProblem("Wrong excerpt")
        self._current(member, principal, "local_read")
        return dict(item, generation=gen, identifiers=member["identifiers"], source=member["source"])

    def search(self, query, principal, *, k=5, artifact=None, layer=None, use_vector=True):
        m = self.active()
        docs = self.catalog(principal, m)
        selected = [d["artifact_id"] for d in docs if not artifact or artifact == d["artifact_id"]]
        words = terms(query)
        if not selected or not words or not 1 <= k <= 20 or layer not in (None, "L1", "L2"):
            return {"mode": "none", "hits": [], "reason": "no_authorized_match"}
        gen = m["gen"]
        table = fts(gen)
        marks = ",".join("?" for _ in selected)
        expr = " OR ".join(f'{block} : "{w}"' for w in words for block in ("section", "body"))
        args = [expr, gen, *selected, layer, layer, max(k * 4, 20)]
        ranked = [r[0] for r in self.db.execute(
            f"SELECT f.cid FROM {table} f JOIN chunks c ON c.cid=f.cid WHERE {table} MATCH ? "
            f"AND c.gen=? AND c.artifact IN ({marks}) AND (? IS NULL OR c.layer=?) "
            f"ORDER BY bm25({table},0,0.15,3,1), f.cid LIMIT ?", args)]
        mode, reason = "fts_only", ""
        if m["mode"] == "hybrid" and use_vector:
            try:
                from literature.local_vectors import rank
                other = rank(self.registry.root, m, words, selected, layer, args[-1])
                # Lexical hashing can collide. Require a real shared token.
                checked = []
                for cid in other:
                    row = self.db.execute(f"SELECT payload FROM chunks WHERE gen=? AND cid=? "
                                          f"AND artifact IN ({marks})", (gen, cid, *selected)).fetchone()
                    item = json.loads(row[0])
                    if (cid not in m["ids"] or passage_id(item) != cid
                            or checksum(item["input"]) != m["vector_inputs"][cid]
                            or item["artifact_id"] not in selected or (layer and item["layer"] != layer)):
                        raise ImportProblem("Stale vector")
                    context = "\n".join([*item["section"], item["text"]]).lower()
                    if any(re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", context)
                           for w in words):
                        checked.append(cid)
                other = checked
                if other:
                    scores = {}
                    for ids in (ranked, other):
                        for n, cid in enumerate(ids, 1):
                            scores[cid] = scores.get(cid, 0) + 1 / (60 + n)
                    ranked = sorted(scores, key=lambda key: (-scores[key], key))
                    mode = "hybrid"
                else:
                    reason = "no_vector_match"
            except Exception:
                reason = "vector_unavailable_or_mismatched"
        hits, seen = [], set()
        for cid in ranked:
            hit = self.replay(gen, cid, principal)
            if hit["artifact_id"] not in selected or (layer and hit["layer"] != layer):
                raise ImportProblem("Scope mismatch")
            key = (hit["version_id"], hit["text"], str(hit["grid"]), tuple(hit["section"]))
            if key not in seen:
                hits.append(hit)
                seen.add(key)
            if len(hits) == k:
                break
        for hit in hits:
            self.check(hit["artifact_id"], "local_read", principal)
        return dict(generation=gen, mode=mode, reason=reason, hits=hits)
