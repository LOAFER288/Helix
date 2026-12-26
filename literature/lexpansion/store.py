"""Scalable private catalog, evidence store and versioned index for L-Expansion."""
from __future__ import annotations

from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from uuid import uuid4

from literature.europe_pmc import ImportProblem, normalize_license, verify_artifact
from literature.evidence import article_xml, checksum, find_node, projection, replay_text, xml_id
from literature.passages import CONFIG, passage_id, terms
from literature.registry import OWNER, is_redirected_root, json_text, now, verify_private_directory

from .identity import canonical_ids, version_key, work_key
from .reliability import JsonlLogger

APPLICATION_ID = 0x484C5831
OWNER_BASIS = ("L-Expansion 负责人授权：仅采集并本地解析、索引 Europe PMC 明确声明 "
               "CC BY / CC0 且 JATS 内许可一致的开放全文；禁止外发、再分发及付费 API 调用。")

SCHEMA = """
CREATE TABLE IF NOT EXISTS works (
 work_id TEXT PRIMARY KEY, work_key TEXT UNIQUE, title TEXT NOT NULL,
 authors TEXT NOT NULL, year TEXT, source TEXT NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS versions (
 version_id TEXT PRIMARY KEY, work_id TEXT NOT NULL REFERENCES works,
 source TEXT NOT NULL, source_record TEXT NOT NULL, version_key TEXT NOT NULL,
 version_type TEXT NOT NULL, publication_date TEXT, academic_status TEXT NOT NULL,
 title TEXT NOT NULL, authors TEXT NOT NULL, year TEXT, UNIQUE(source, version_key));
CREATE TABLE IF NOT EXISTS identifiers (
 namespace TEXT NOT NULL, identifier TEXT NOT NULL, version_id TEXT NOT NULL REFERENCES versions,
 source TEXT NOT NULL, PRIMARY KEY(namespace, identifier, version_id));
CREATE INDEX IF NOT EXISTS idx_identifiers_lookup ON identifiers(namespace, identifier);
CREATE TABLE IF NOT EXISTS licenses (
 license_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions,
 source_url TEXT NOT NULL, format TEXT NOT NULL, principal TEXT NOT NULL,
 revision INTEGER NOT NULL, basis TEXT, evidence_source TEXT NOT NULL,
 license_type TEXT, state TEXT NOT NULL, operations TEXT NOT NULL, reason TEXT,
 checked_at TEXT NOT NULL, UNIQUE(version_id, source_url, format, revision));
CREATE TABLE IF NOT EXISTS artifacts (
 artifact_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions,
 format TEXT NOT NULL, source_url TEXT NOT NULL, storage_path TEXT NOT NULL,
 sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL, acquired_at TEXT NOT NULL,
 integrity_status TEXT NOT NULL, availability TEXT NOT NULL, etag TEXT,
 license_id TEXT NOT NULL REFERENCES licenses,
 UNIQUE(version_id, format, source_url, sha256));
CREATE TABLE IF NOT EXISTS candidates (
 candidate_id TEXT PRIMARY KEY, source TEXT NOT NULL, source_record TEXT NOT NULL,
 doi TEXT, pmid TEXT, pmcid TEXT, title TEXT NOT NULL, authors TEXT, year TEXT,
 first_pdate TEXT, pub_types TEXT, abstract TEXT, journal TEXT,
 license_declared TEXT, is_open_access INTEGER NOT NULL DEFAULT 0,
 is_retracted INTEGER NOT NULL DEFAULT 0, cited_by INTEGER,
 query_theme TEXT, discovered_at TEXT NOT NULL, raw_json TEXT,
 state TEXT NOT NULL DEFAULT 'discovered', relevance_score REAL NOT NULL DEFAULT 0,
 direction_tags TEXT NOT NULL DEFAULT '[]', filter_reason TEXT, needs_human_review INTEGER NOT NULL DEFAULT 0,
 UNIQUE(source, source_record));
CREATE INDEX IF NOT EXISTS idx_candidates_state ON candidates(state, relevance_score);
CREATE INDEX IF NOT EXISTS idx_candidates_ids ON candidates(doi, pmid, pmcid);
CREATE TABLE IF NOT EXISTS tasks (
 task_id TEXT PRIMARY KEY, kind TEXT NOT NULL, params_json TEXT NOT NULL,
 state TEXT NOT NULL, checkpoint_json TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 total INTEGER NOT NULL DEFAULT 0, processed INTEGER NOT NULL DEFAULT 0,
 succeeded INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0,
 error_summary TEXT);
CREATE TABLE IF NOT EXISTS task_items (
 task_id TEXT NOT NULL REFERENCES tasks, member TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
 reason TEXT, retryable INTEGER NOT NULL DEFAULT 1,
 work_id TEXT, version_id TEXT, artifact_id TEXT, sha256 TEXT,
 updated_at TEXT NOT NULL, PRIMARY KEY(task_id, member));
CREATE TABLE IF NOT EXISTS parse_products (
 parse_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, artifact_hash TEXT NOT NULL,
 parser_version TEXT NOT NULL, config TEXT NOT NULL, status TEXT NOT NULL,
 payload BLOB NOT NULL, payload_sha256 TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
 artifact_id TEXT NOT NULL, sha TEXT NOT NULL, license_id TEXT NOT NULL,
 principal TEXT NOT NULL, action TEXT NOT NULL, allowed INTEGER NOT NULL,
 basis TEXT NOT NULL, ts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS releases (
 gen TEXT PRIMARY KEY, manifest TEXT NOT NULL, digest TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS head (id INTEGER PRIMARY KEY CHECK(id=1), gen TEXT, digest TEXT);
CREATE TABLE IF NOT EXISTS chunks (
 gen TEXT NOT NULL, cid TEXT NOT NULL, artifact_id TEXT NOT NULL, work_id TEXT NOT NULL,
 layer TEXT NOT NULL, year TEXT, directions TEXT, license_type TEXT,
 payload TEXT NOT NULL, PRIMARY KEY(gen, cid));
CREATE TABLE IF NOT EXISTS events (ts TEXT NOT NULL, gen TEXT, state TEXT NOT NULL, reason TEXT);
CREATE TABLE IF NOT EXISTS release_replays (
 gen TEXT PRIMARY KEY, total INTEGER NOT NULL, ok INTEGER NOT NULL,
 failed INTEGER NOT NULL, checked_at TEXT NOT NULL, errors TEXT NOT NULL DEFAULT '[]');
"""


def default_root():
    return Path(__file__).resolve().parents[3] / "output" / "l-expansion"


class LStore:
    def __init__(self, root=None, *, access_check=verify_private_directory, storage_limit=8 * 1024 * 1024 * 1024):
        root = Path(root or default_root()).absolute()
        if is_redirected_root(root):
            raise ImportProblem("L-Expansion root cannot be a symbolic link or reparse point")
        self.root = root.resolve()
        repo = Path(__file__).resolve().parents[2]
        if self.root.is_relative_to(repo) or self.root in repo.parents:
            raise ImportProblem("L-Expansion root must be independent of the repository")
        if access_check:
            access_check(self.root)
        self.storage_limit = storage_limit
        for name in ("artifacts", "manifests", "logs", "cache", "index"):
            (self.root / name).mkdir(mode=0o700, exist_ok=True)
        self.db_path = self.root / "store.sqlite3"
        if self.db_path.exists() and sqlite3.connect(self.db_path).execute(
                "PRAGMA application_id").fetchone()[0] not in (0, APPLICATION_ID):
            raise ImportProblem("Existing database is not an L-Expansion store")
        self.db = sqlite3.connect(self.db_path, isolation_level=None, check_same_thread=False)
        self._lock = threading.RLock()
        self._release_cache = {}
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(f"BEGIN IMMEDIATE; PRAGMA application_id = {APPLICATION_ID};\n"
                              + SCHEMA + "\nCOMMIT;")
        self.log = JsonlLogger(self.root)

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self):
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def used_bytes(self):
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())

    # --- candidates -----------------------------------------------------------
    def upsert_candidate(self, record, *, score=0.0, directions=None, reason="", review=False, theme=""):
        ids = canonical_ids(record.get("ids"))
        key = (record.get("source") or "unknown", record.get("source_record") or "")
        if not key[1]:
            raise ImportProblem("Candidate has no source record identity")
        payload = {
            "source": key[0], "source_record": key[1],
            "doi": ids.get("doi"), "pmid": ids.get("pmid"), "pmcid": ids.get("pmcid"),
            "title": record.get("title") or "", "authors": record.get("authors") or "",
            "year": record.get("year") or "", "first_pdate": record.get("first_pdate") or "",
            "pub_types": json_text(record.get("pub_types") or []),
            "abstract": record.get("abstract") or "", "journal": record.get("journal") or "",
            "license_declared": record.get("license_declared") or "",
            "is_open_access": int(bool(record.get("is_open_access"))),
            "is_retracted": int(bool(record.get("is_retracted"))),
            "cited_by": record.get("cited_by"), "query_theme": theme,
            "discovered_at": now(), "raw_json": json_text(record.get("raw") or {}),
            "state": "discovered", "relevance_score": float(score),
            "direction_tags": json_text(directions or []), "filter_reason": reason,
            "needs_human_review": int(bool(review)),
        }
        cid = sha256(json_text([key[0], key[1]]).encode()).hexdigest()[:24]
        with self.transaction():
            prior = self.db.execute("SELECT candidate_id, relevance_score, direction_tags, "
                                    "query_theme, state FROM candidates WHERE candidate_id=?", (cid,)).fetchone()
            if prior:
                # Keep richer screening info from a later pass; never demote a promoted state.
                state = prior["state"]
                score = max(float(prior["relevance_score"] or 0), float(score))
                tags = json.loads(prior["direction_tags"] or "[]") if not directions else directions
                theme = prior["query_theme"] or theme
                self.db.execute("""UPDATE candidates SET relevance_score=?, direction_tags=?, query_theme=?,
                                   filter_reason=?, needs_human_review=?, state=?, abstract=CASE WHEN
                                   length(abstract)<length(?) THEN ? ELSE abstract END
                                   WHERE candidate_id=?""",
                                (score, json_text(tags), theme, reason, int(bool(review)), state,
                                 payload["abstract"], payload["abstract"], cid))
                return cid, False
            self.db.execute("""INSERT INTO candidates (""" + ", ".join(["candidate_id", *payload]) + ") VALUES ("
                            + ", ".join("?" for _ in range(len(payload) + 1)) + ")", [cid, *payload.values()])
            return cid, True

    def candidate_counts(self):
        return {r["state"]: r["n"] for r in self.db.execute(
            "SELECT state, count(*) AS n FROM candidates GROUP BY state")}

    def candidates_for_fulltext(self, limit=1000, offset=0, *, retry_failed=False):
        states = ("'abstract_only','fulltext_candidate','failed'" if retry_failed
                  else "'abstract_only','fulltext_candidate'")
        return [dict(r) for r in self.db.execute(
            f"SELECT * FROM candidates WHERE state IN ({states}) "
            "AND pmcid IS NOT NULL AND (license_declared LIKE '%cc by%' OR license_declared LIKE '%cc0%') "
            "AND relevance_score >= 0.45 AND is_retracted=0 "
            "ORDER BY relevance_score DESC, candidate_id LIMIT ? OFFSET ?", (limit, offset))]

    # --- works / versions / artifacts -----------------------------------------
    def find_work(self, ids, title=""):
        for ns, val in ids.items():
            row = self.db.execute("SELECT w.* FROM works w JOIN versions v USING(work_id) "
                                  "JOIN identifiers i USING(version_id) "
                                  "WHERE i.namespace=? AND i.identifier=? LIMIT 1", (ns, val)).fetchone()
            if row:
                return row
        tk = work_key({}, title)
        if tk.startswith("title:"):
            row = self.db.execute("SELECT * FROM works WHERE work_key=?", (tk,)).fetchone()
            if row:
                return row
        return None

    def register_fulltext(self, record, data, *, basis=OWNER_BASIS):
        """Verify license+identity+JATS integrity, then store original immutably."""
        article = None
        try:
            article = __import__("literature.europe_pmc", fromlist=["Article"]).Article.from_record(record["raw"])
            license_basis, license_info = verify_artifact(article, data)
        except ImportProblem as exc:
            return None, f"verify_failed:{exc}"
        if not license_info or not license_info[1]:
            return None, "license_unverified"
        ids = canonical_ids(record["ids"])
        sha = sha256(data).hexdigest()
        url = article.url
        try:
            with self.transaction():
                work = self.find_work(ids, record.get("title") or "")
                wkey = work["work_key"] if work else work_key(ids, record.get("title") or "")
                if work:
                    self.db.execute("UPDATE works SET title=CASE WHEN length(title)<length(?) THEN ? ELSE title END, "
                                    "updated_at=? WHERE work_id=?",
                                    (record.get("title") or "", record.get("title") or "", now(), work["work_id"]))
                    wid = work["work_id"]
                else:
                    wid = sha256(wkey.encode()).hexdigest()[:24]
                    self.db.execute("INSERT INTO works VALUES(?,?,?,?,?,?,?,?)",
                                    (wid, wkey, record.get("title") or "", record.get("authors") or "",
                                     record.get("year") or "", "europe-pmc", now(), now()))
                vkey = version_key({"source_record": article.source_record, "version": article.version_type,
                                    "first_pdate": article.date}, wid)
                prior = self.db.execute("SELECT version_id FROM versions WHERE version_key=?", (vkey,)).fetchone()
                if prior:
                    vid = prior["version_id"]
                else:
                    vid = sha256(vkey.encode()).hexdigest()[:24]
                    self.db.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                    (vid, wid, "europe-pmc", article.source_record, vkey,
                                     article.version_type, article.date, article.academic_status,
                                     article.title, article.authors, article.year))
                    for ns, val in ids.items():
                        self.db.execute("INSERT OR IGNORE INTO identifiers VALUES(?,?,?,?)",
                                        (ns, val, vid, "europe-pmc"))
                prior_art = self.db.execute("SELECT artifact_id, sha256 FROM artifacts WHERE version_id=? AND sha256=?",
                                            (vid, sha)).fetchone()
                if prior_art:
                    aid = prior_art["artifact_id"]
                    self.db.execute("UPDATE candidates SET state='verified' WHERE source_record=?",
                                    (article.source_record,))
                    return aid, "reused"
                path = self.root / "artifacts" / sha
                if not path.exists():
                    tmp = path.with_suffix(".part")
                    tmp.write_bytes(data)
                    tmp.replace(path)
                lic_id = sha256(json_text([vid, url, "xml", license_basis]).encode()).hexdigest()[:24]
                self.db.execute("INSERT OR IGNORE INTO licenses VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (lic_id, vid, url, "xml", OWNER, 1, basis, license_basis,
                                 license_info[0], "verified", json_text(("local_parse", "local_index",
                                                                        "local_read", "local_replay")),
                                 None, now()))
                aid = sha256(json_text([vid, url, sha]).encode()).hexdigest()[:24]
                self.db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                (aid, vid, "xml", url, f"artifacts/{sha}", sha, len(data), now(),
                                 "verified", "registered", None, lic_id))
                for action, allowed in (("local_parse", 1), ("local_index", 1), ("local_read", 1),
                                        ("local_replay", 1), ("external_embedding", 0), ("external_llm", 0),
                                        ("web_display", 1), ("qa_log", 0), ("file_download", 0), ("export", 0)):
                    self.db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?)",
                                    (aid, sha, lic_id, OWNER, action, allowed, basis, now()))
                self.db.execute("UPDATE candidates SET state='verified' WHERE source_record=?",
                                (article.source_record,))
                return aid, "registered"
        except (OSError, sqlite3.Error) as exc:
            return None, f"store_error:{type(exc).__name__}:{str(exc)[:100]}"

    def artifact(self, artifact_id):
        row = self.db.execute("SELECT a.*, v.work_id, w.title, l.license_type, l.state AS license_state, "
                              "l.license_id AS current_license FROM artifacts a "
                              "JOIN versions v USING(version_id) JOIN works w USING(work_id) "
                              "JOIN licenses l USING(license_id) WHERE a.artifact_id=?", (artifact_id,)).fetchone()
        return dict(row) if row else None

    def artifact_for_record(self, source_record):
        row = self.db.execute("SELECT a.artifact_id FROM artifacts a JOIN versions v USING(version_id) "
                              "WHERE v.source_record=? LIMIT 1", (source_record,)).fetchone()
        return row["artifact_id"] if row else None

    def original(self, artifact_id):
        row = self.artifact(artifact_id)
        if not row or row["license_state"] != "verified":
            raise ImportProblem("Artifact unavailable")
        path = self.root / row["storage_path"]
        if is_redirected_root(path) or path.name != row["sha256"] or not path.is_file():
            raise ImportProblem("Original path mismatch")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != row["sha256"] or len(raw) != row["size_bytes"]:
            raise ImportProblem("Original SHA-256 or size mismatch")
        return row, raw

    # --- parse products -------------------------------------------------------
    def save_parse(self, artifact_id, product, *, parser_version="7.2.2", config=None):
        pid = product["identity"]["parse_id"]
        payload = json_text(product).encode("utf-8")
        cfg = json_text(config or CONFIG)
        with self.transaction():
            self.db.execute("INSERT OR REPLACE INTO parse_products VALUES(?,?,?,?,?,?,?,?,?)",
                            (pid, artifact_id, product["identity"]["sha"], parser_version, cfg,
                             product["status"], payload, sha256(payload).hexdigest(), now()))
        return pid

    def load_parse(self, parse_id):
        row = self.db.execute("SELECT * FROM parse_products WHERE parse_id=?", (parse_id,)).fetchone()
        if not row:
            raise ImportProblem("Unknown parse product")
        if sha256(row["payload"]).hexdigest() != row["payload_sha256"]:
            raise ImportProblem("Parse product checksum mismatch")
        return dict(row), json.loads(row["payload"])

    def replay_anchor(self, parse_id, anchor_id, start=None, end=None, cache=None):
        cache = cache if cache is not None else {"artifacts": {}, "parses": {}}
        if parse_id in cache["parses"]:
            row, product = cache["parses"][parse_id]
        else:
            row, product = self.load_parse(parse_id)
            if len(cache["parses"]) < 256:
                cache["parses"][parse_id] = (row, product)
        anchor = product["anchors"].get(anchor_id)
        if not anchor:
            raise ImportProblem("Anchor does not belong to this parse")
        aid = row["artifact_id"]
        if aid in cache["artifacts"]:
            root = cache["artifacts"][aid]
        else:
            _, raw = self.original(aid)
            root = article_xml(raw)
            if len(cache["artifacts"]) < 256:
                cache["artifacts"][aid] = root
        node = find_node(root, anchor["location"]["path"])
        if xml_id(node) != anchor["location"]["xml_id"]:
            raise ImportProblem("JATS node ID does not match recorded evidence")
        return replay_text(anchor, projection(node), start, end)

    # --- releases / index -----------------------------------------------------
    def active(self):
        row = self.db.execute("SELECT gen, digest FROM head WHERE id=1").fetchone()
        return self.release(row["gen"], row["digest"]) if row else None

    def release(self, gen, expected=None):
        if gen in self._release_cache and (expected is None or self._release_cache[gen][0] == expected):
            return self._release_cache[gen][1]
        row = self.db.execute("SELECT manifest, digest FROM releases WHERE gen=?", (gen,)).fetchone()
        if not row or checksum(row["manifest"]) != row["digest"] or (expected and row["digest"] != expected):
            raise ImportProblem("Unverified release")
        m = json.loads(row["manifest"])
        if m["gen"] != gen or m["config"] != CONFIG:
            raise ImportProblem("Incompatible release")
        if len(self._release_cache) < 8:
            self._release_cache[gen] = (row["digest"], m)
        return m

    def publish(self, products_by_artifact, *, mode="hybrid", max_members=None):
        """Publish a new release generation from already parsed artifacts (incremental, never deletes)."""
        previous = self.active()
        members = {d["artifact_id"]: d for d in previous["members"]} if previous else {}
        for aid, product in products_by_artifact.items():
            row = self.artifact(aid)
            if not row or row["license_state"] != "verified" or not row["title"]:
                raise ImportProblem("Unverified artifact for publication")
            members[aid] = {"artifact_id": aid, "version_id": row["version_id"], "work_id": row["work_id"],
                            "title": row["title"], "sha": row["sha256"], "license_type": row["license_type"],
                            "parse_id": product["identity"]["parse_id"],
                            "year": row.get("year") or "", "directions": product.get("directions") or [],
                            "parser": "7.2.2"}
        if max_members:
            members = dict(list(members.items())[:max_members])
        from literature.passages import passages
        items = []
        meta = {}
        for aid, d in members.items():
            _, product = self.load_parse(d["parse_id"])
            parts = list(passages(product, d["title"]))
            if not any(p["layer"] == "L2" for p in parts):
                raise ImportProblem(f"No body passages for {aid}")
            for p in parts:
                meta[p["chunk_id"]] = (d["year"], d["directions"], d["license_type"])
            items.extend(parts)
            d["count"] = len(parts)
        gen = uuid4().hex
        m = {"gen": gen, "parent": previous["gen"] if previous else None, "mode": mode,
             "config": CONFIG, "created": now(), "members": list(members.values()),
             "ids": sorted(i["chunk_id"] for i in items)}
        manifest = json_text(m)
        dig = checksum(manifest)
        table = "fts_" + gen
        with self.transaction():
            self.db.execute(f"CREATE VIRTUAL TABLE {table} USING fts5("
                            "cid UNINDEXED, title, section, body, tokenize='porter unicode61')")
            self.db.executemany("INSERT INTO chunks VALUES(?,?,?,?,?,?,?,?,?)", [
                (gen, i["chunk_id"], i["artifact_id"], i["work_id"], i["layer"],
                 str(meta[i["chunk_id"]][0] or ""), json_text(meta[i["chunk_id"]][1] or []),
                 meta[i["chunk_id"]][2] or "", json_text(i)) for i in items])
            self.db.executemany(f"INSERT INTO {table} VALUES(?,?,?,?)", [
                (i["chunk_id"], i["title"], "\n".join(i["section"]), i["text"]) for i in items])
            self.db.execute("INSERT INTO releases VALUES(?,?,?,?)", (gen, manifest, dig, now()))
            self.db.execute("INSERT OR REPLACE INTO head VALUES(1,?,?)", (gen, dig))
            self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (now(), gen, "published", ""))
        return m, items

    def rollback(self, gen):
        m = self.release(gen)
        if self.active()["gen"] == gen:
            return m
        dig = checksum(json_text(m))
        with self.transaction():
            self.db.execute("INSERT OR REPLACE INTO head VALUES(1,?,?)", (gen, dig))
            self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (now(), gen, "rollback", ""))
        return m

    def replay(self, gen, cid, cache=None):
        m = self.release(gen)
        if cid not in m["ids"]:
            raise ImportProblem("Unknown reference")
        row = self.db.execute("SELECT payload FROM chunks WHERE gen=? AND cid=?", (gen, cid)).fetchone()
        item = json.loads(row["payload"])
        if passage_id(item) != cid:
            raise ImportProblem("Chunk identity mismatch")
        verified = []
        for r in item["ranges"]:
            actual = self.replay_anchor(item["parse_id"], r["anchor_id"], *r["range"], cache=cache)
            if actual["text_sha256"] != r["sha256"] or actual["anchor"]["location"] != r["location"]:
                raise ImportProblem("Original evidence mismatch")
            verified.append(actual["text"])
        if "\n".join(verified) != item["text"]:
            raise ImportProblem("Excerpt mismatch")
        return dict(item, generation=gen)

    def replay_all(self, gen):
        """Verify every published chunk against its original with per-artifact caching."""
        m = self.release(gen)
        cache = {"artifacts": {}, "parses": {}}
        ok = failed = 0
        errors = []
        for cid in m["ids"]:
            try:
                self.replay(gen, cid, cache=cache)
                ok += 1
            except ImportProblem as exc:
                failed += 1
                if len(errors) < 10:
                    errors.append(f"{cid}: {exc}")
        result = {"gen": gen, "total": len(m["ids"]), "ok": ok, "failed": failed, "errors": errors}
        with self.transaction():
            self.db.execute("INSERT OR REPLACE INTO release_replays VALUES(?,?,?,?,?,?)",
                            (gen, result["total"], ok, failed, now(), json_text(errors)))
        return result

    def latest_replay(self, gen):
        row = self.db.execute("SELECT total, ok, failed, checked_at, errors FROM release_replays WHERE gen=?",
                              (gen,)).fetchone()
        if not row:
            return None
        return {"gen": gen, "total": row["total"], "ok": row["ok"], "failed": row["failed"],
                "checked_at": row["checked_at"], "errors": json.loads(row["errors"] or "[]")}

    def search(self, query, *, k=10, artifact=None, layer=None, year_from=None, year_to=None,
               direction=None, license_type=None, use_vector=False, vector_rank=None, cache=None):
        m = self.active()
        if not m:
            return {"mode": "none", "hits": [], "reason": "no_release"}
        words = terms(query)
        if not words:
            return {"mode": "none", "hits": [], "reason": "no_terms"}
        table = "fts_" + m["gen"]
        expr = " OR ".join(f'{block} : "{w}"' for w in words for block in ("section", "body"))
        clauses = [f"{table} MATCH ?", "c.gen=?"]
        args = [expr, m["gen"]]
        if artifact:
            clauses.append("c.artifact_id=?")
            args.append(artifact)
        if layer:
            clauses.append("c.layer=?")
            args.append(layer)
        if year_from:
            clauses.append("CAST(c.year AS INTEGER)>=?")
            args.append(int(year_from))
        if year_to:
            clauses.append("CAST(c.year AS INTEGER)<=?")
            args.append(int(year_to))
        if direction:
            clauses.append("c.directions LIKE ?")
            args.append(f'%"{direction}"%')
        if license_type:
            clauses.append("c.license_type LIKE ?")
            args.append(f"%{license_type}%")
        sql = (f"SELECT c.cid FROM {table} f JOIN chunks c ON c.cid=f.cid WHERE "
               + " AND ".join(clauses)
               + f" ORDER BY bm25({table},0,0.15,3,1), c.cid LIMIT ?")
        ranked = [r[0] for r in self.db.execute(sql, [*args, max(k * 4, 40)])]
        mode = "bm25"
        if vector_rank:
            candidates = [cid for cid in vector_rank(query, set(ranked), k * 4) if cid in m["ids"]]
            if candidates:
                scores = {}
                for pos, ids in enumerate((ranked, candidates)):
                    for n, cid in enumerate(ids, 1):
                        scores[cid] = scores.get(cid, 0) + 1 / (60 + n)
                ranked = sorted(scores, key=lambda key: (-scores[key], key))
                mode = "hybrid_rrf"
        hits = []
        for cid in ranked:
            try:
                hits.append(self.replay(m["gen"], cid, cache=cache))
            except ImportProblem:
                continue
            if len(hits) >= k:
                break
        return {"generation": m["gen"], "mode": mode, "hits": hits}

    # --- tasks ----------------------------------------------------------------
    def create_task(self, kind, params, total=0):
        tid = uuid4().hex[:16]
        with self.transaction():
            self.db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (tid, kind, json_text(params), "running", "{}", now(), now(),
                             total, 0, 0, 0, ""))
        return tid

    def update_task(self, tid, *, state=None, checkpoint=None, processed=None, succeeded=None,
                    failed=None, error_summary=None):
        fields, values = ["updated_at=?"], [now()]
        for col, val in (("state", state), ("checkpoint_json", json_text(checkpoint) if checkpoint is not None else None),
                         ("processed", processed), ("succeeded", succeeded), ("failed", failed),
                         ("error_summary", error_summary)):
            if val is not None:
                fields.append(f"{col}=?")
                values.append(val)
        values.append(tid)
        with self.transaction():
            self.db.execute("UPDATE tasks SET " + ", ".join(fields) + " WHERE task_id=?", values)

    def task(self, tid):
        row = self.db.execute("SELECT * FROM tasks WHERE task_id=?", (tid,)).fetchone()
        return dict(row) if row else None

    def tasks(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT 100")]

    def set_task_item(self, tid, member, *, state, attempts=0, reason="", retryable=True,
                      work_id=None, version_id=None, artifact_id=None, sha256=None):
        with self.transaction():
            self.db.execute("""INSERT INTO task_items VALUES(?,?,?,?,?,?,?,?,?,?,?)
                               ON CONFLICT(task_id,member) DO UPDATE SET
                               state=excluded.state, attempts=excluded.attempts,
                               reason=excluded.reason, retryable=excluded.retryable,
                               work_id=COALESCE(excluded.work_id,task_items.work_id),
                               version_id=COALESCE(excluded.version_id,task_items.version_id),
                               artifact_id=COALESCE(excluded.artifact_id,task_items.artifact_id),
                               sha256=COALESCE(excluded.sha256,task_items.sha256),
                               updated_at=excluded.updated_at""",
                            (tid, member, state, attempts, reason, int(retryable),
                             work_id, version_id, artifact_id, sha256, now()))

    def task_items(self, tid, state=None):
        if state:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM task_items WHERE task_id=? AND state=?", (tid, state))]
        return [dict(r) for r in self.db.execute("SELECT * FROM task_items WHERE task_id=?", (tid,))]


@contextmanager
def open_store(root=None):
    with closing(LStore(root)) as store:
        yield store
