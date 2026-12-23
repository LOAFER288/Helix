"""Private Phase 7.2 permissions, immutable products and audit records."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import json
import sqlite3
from time import monotonic

from literature.europe_pmc import ImportProblem
from literature.evidence import article_xml, find_node, identity_hash, projection, replay_jats, replay_text
from literature.jats import JatsParser
from literature.pdf_text import build_pdf, extract_pages, pdf_settings, replay_pdf_pages
from literature.registry import OWNER, is_redirected_root, json_text, now


PARSER_VERSION = "7.2.2"
APPLICATION_ID = 0x484C5832
JATS_CONFIG = {"text": "unicode-itertext-v1", "tables": "jats-html-grid-v1"}
OPERATIONS = ("local_parse", "local_verify", "local_store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS authorizations (
    artifact_id TEXT NOT NULL, license_id TEXT NOT NULL, sha256 TEXT NOT NULL,
    principal TEXT NOT NULL, operations TEXT NOT NULL, basis TEXT NOT NULL,
    approved_at TEXT NOT NULL, PRIMARY KEY (artifact_id, license_id)
);
CREATE TABLE IF NOT EXISTS products (
    parse_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, artifact_hash TEXT NOT NULL,
    parser_version TEXT NOT NULL, config TEXT NOT NULL, status TEXT NOT NULL,
    payload BLOB NOT NULL, payload_sha256 TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
    attempt_id INTEGER PRIMARY KEY, artifact_id TEXT NOT NULL, parse_id TEXT,
    status TEXT NOT NULL, reason TEXT, elapsed_seconds REAL NOT NULL, recorded_at TEXT NOT NULL
);
"""


class ParseStore:
    def __init__(self, registry, *, parser_version=PARSER_VERSION):
        self.registry = registry
        self.parser_version = parser_version
        self.root = registry.root / "parsed"
        path = self.root / "evidence.sqlite3"
        if any(is_redirected_root(p) for p in (self.root, path)):
            raise ImportProblem("Redirected parse store refused")
        if not path.exists():
            registry._space()
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        try:
            self.db.row_factory = sqlite3.Row
            app_id = self.db.execute("PRAGMA application_id").fetchone()[0]
            if app_id != APPLICATION_ID:
                if app_id != 0 or self.db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    raise ImportProblem("Existing file is not a Phase 7.2 evidence store")
                self.db.executescript(f"BEGIN IMMEDIATE; PRAGMA application_id={APPLICATION_ID};\n"
                                      + SCHEMA + "\nCOMMIT;")
        except BaseException:
            self.close()
            raise

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def source(self, artifact_id):
        row = self.registry.db.execute(
            """SELECT a.*, v.work_id, w.title, l.state AS license_state, l.principal,
                      l.license_type, l.license_id AS current_license
               FROM artifacts a JOIN versions v USING(version_id) JOIN works w USING(work_id)
               JOIN licenses l ON l.license_id = (
                   SELECT license_id FROM licenses
                   WHERE version_id=a.version_id AND source_url=a.source_url AND format=a.format
                   ORDER BY revision DESC LIMIT 1)
               WHERE a.artifact_id=?""", (artifact_id,),
        ).fetchone()
        if (not row or row["integrity_status"] != "verified" or row["availability"] != "registered"
                or row["license_state"] != "verified" or row["principal"] != OWNER
                or row["format"] not in {"xml", "pdf"}):
            raise ImportProblem("Artifact unavailable or current license is not verified", status="denied")
        return row

    def authorize(self, artifact_id, expected_sha, basis):
        """Record an owner decision for one verified original and license revision."""
        row = self.source(artifact_id)
        if expected_sha != row["sha256"] or not basis.strip() or len(basis) > 500:
            raise ImportProblem("Explicit approval basis and exact artifact SHA-256 required")
        self.original(row)
        with self.transaction():
            self.registry._space()
            self.db.execute("INSERT OR IGNORE INTO authorizations VALUES (?,?,?,?,?,?,?)",
                            (artifact_id, row["current_license"], expected_sha, OWNER,
                             json_text(OPERATIONS), basis, now()))
        return dict(self.authorization(row))

    def authorization(self, row):
        grant = self.db.execute(
            "SELECT * FROM authorizations WHERE artifact_id=? AND license_id=?",
            (row["artifact_id"], row["current_license"]),
        ).fetchone()
        if (not grant or grant["sha256"] != row["sha256"] or grant["principal"] != OWNER
                or tuple(json.loads(grant["operations"])) != OPERATIONS):
            raise ImportProblem("Current original lacks explicit Phase 7.2 authorization", status="denied")
        return grant

    def list_allowed(self):
        allowed = []
        for (artifact_id,) in self.db.execute("SELECT DISTINCT artifact_id FROM authorizations ORDER BY artifact_id"):
            try:
                row = self.source(artifact_id)
                grant = self.authorization(row)
            except ImportProblem:
                continue
            allowed.append({"artifact_id": artifact_id, "version_id": row["version_id"],
                            "title": row["title"], "format": row["format"], "license": row["license_type"],
                            "sha256": row["sha256"], "approval_basis": grant["basis"]})
        return allowed

    def original(self, row):
        path = self.registry.root / row["storage_path"]
        if (is_redirected_root(path) or path.resolve().parent != self.registry.artifacts.resolve()
                or path.name != row["sha256"] or not path.is_file()
                or path.stat().st_size != row["size_bytes"]
                or row["size_bytes"] >= self.registry.artifact_limit):
            raise ImportProblem("Original path or size does not match registry")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != row["sha256"]:
            raise ImportProblem("Original SHA-256 does not match registry")
        return raw

    def _attempt(self, artifact_id, parse_id, status, reason, elapsed):
        self.db.execute("INSERT INTO attempts(artifact_id,parse_id,status,reason,elapsed_seconds,recorded_at) "
                        "VALUES (?,?,?,?,?,?)", (artifact_id, parse_id, status, reason, elapsed, now()))

    def parse(self, artifact_id):
        parse_id = None
        started = monotonic()
        try:
            with self.transaction():
                row = self.source(artifact_id)
                self.authorization(row)
                data = self.original(row)
                config = JATS_CONFIG if row["format"] == "xml" else pdf_settings()
                parse_id = identity_hash([artifact_id, row["sha256"], self.parser_version, config])
                stored = self.db.execute("SELECT * FROM products WHERE parse_id=?", (parse_id,)).fetchone()
                if stored:
                    payload = self._decode(stored)
                    if (stored["artifact_hash"] != row["sha256"] or stored["parser_version"] != self.parser_version
                            or json.loads(stored["config"]) != config):
                        raise ImportProblem("Cached product identity mismatch")
                    return self._summary(stored, payload, "cached", monotonic() - started)
                identity = {k: row[k] for k in ("work_id", "version_id", "artifact_id")}
                identity["parse_id"] = parse_id
                if row["format"] == "xml":
                    product = JatsParser(data, identity).parse()
                    root = article_xml(data)
                    for anchor in product["anchors"].values():
                        replay_text(anchor, projection(find_node(root, anchor["location"]["path"])))
                else:
                    pages = extract_pages(data, config)
                    product = build_pdf(pages, identity)
                    for anchor in product["anchors"].values():
                        replay_pdf_pages(pages, anchor)
                product.update(identity=identity, parser_version=self.parser_version, config=config)
                payload = json_text(product).encode("utf-8")
                if len(payload) * 2 >= self.registry._space():
                    raise ImportProblem("Insufficient pilot space for parse and transaction")
                self.authorization(self.source(artifact_id))
                self.db.execute("INSERT INTO products VALUES (?,?,?,?,?,?,?,?,?)",
                                (parse_id, artifact_id, row["sha256"], self.parser_version, json_text(config),
                                 product["status"], payload, sha256(payload).hexdigest(), now()))
                elapsed = monotonic() - started
                self._attempt(artifact_id, parse_id, product["status"], None, elapsed)
                return {"artifact_id": artifact_id, "parse_id": parse_id, "status": product["status"],
                        "stats": product["stats"], "elapsed_seconds": elapsed}
        except (ImportProblem, OSError, sqlite3.Error, RecursionError, KeyboardInterrupt) as exc:
            status = ("interrupted" if isinstance(exc, KeyboardInterrupt) else
                      "denied" if getattr(exc, "status", "") == "denied" else "parse_failed")
            reason = str(exc) or status
            with self.transaction():
                self.registry._space()
                self._attempt(artifact_id, parse_id, status, reason, monotonic() - started)
            if isinstance(exc, KeyboardInterrupt):
                raise
            return {"artifact_id": artifact_id, "parse_id": parse_id, "status": status, "reason": reason}

    @staticmethod
    def _decode(stored):
        if sha256(stored["payload"]).hexdigest() != stored["payload_sha256"]:
            raise ImportProblem("Stored parse checksum does not match")
        payload = json.loads(stored["payload"])
        if payload["identity"]["parse_id"] != stored["parse_id"] or (
                payload["identity"]["artifact_id"] != stored["artifact_id"]):
            raise ImportProblem("Stored parse identifiers do not match")
        return payload

    @staticmethod
    def _summary(stored, payload, status=None, elapsed=None):
        return {"artifact_id": stored["artifact_id"], "parse_id": stored["parse_id"],
                "status": status or stored["status"], "parsed_status": stored["status"],
                "parser_version": stored["parser_version"], "stats": payload["stats"],
                **({"elapsed_seconds": elapsed} if elapsed is not None else {})}

    def status(self, artifact_id):
        row = self.source(artifact_id)
        self.authorization(row)
        return {"products": [self._summary(item, self._decode(item)) for item in self.db.execute(
            "SELECT * FROM products WHERE artifact_id=? ORDER BY rowid", (artifact_id,))],
                "attempts": [dict(item) for item in self.db.execute(
                    "SELECT * FROM attempts WHERE artifact_id=? ORDER BY attempt_id", (artifact_id,))]}

    def load(self, parse_id):
        stored = self.db.execute("SELECT * FROM products WHERE parse_id=?", (parse_id,)).fetchone()
        if not stored:
            raise ImportProblem("Unknown parse ID")
        row = self.source(stored["artifact_id"])
        self.authorization(row)
        if stored["artifact_hash"] != row["sha256"]:
            raise ImportProblem("Recorded artifact no longer matches this parse")
        return row, self._decode(stored)

    def replay(self, parse_id, anchor_id, start=None, end=None):
        row, product = self.load(parse_id)
        anchor = product["anchors"].get(anchor_id)
        if not anchor:
            raise ImportProblem("Anchor does not belong to this parse")
        data = self.original(row)
        if row["format"] == "xml":
            return replay_jats(data, anchor, start, end)
        return replay_pdf_pages(extract_pages(data, product["config"]), anchor, start, end)
