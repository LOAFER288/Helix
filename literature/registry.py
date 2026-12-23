"""Isolated, append-only ingestion for the Phase 7.1 literature pilot."""

from contextlib import closing, contextmanager
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
from time import monotonic
from uuid import uuid4

from literature.europe_pmc import (
    ImportProblem, MAX_ARTIFACT, digest, normalize_id, normalize_license, verify_artifact,
)


REPO = Path(__file__).resolve().parents[1]
PILOT = REPO.parent / "output" / "phase7.1-pilot"
STORAGE_LIMIT = 300 * 1024 * 1024
ADMIN_RESERVE = 4 * 1024 * 1024
APPLICATION_ID = 0x484C5837
OWNER = "project-owner"
PHASE_OPERATIONS = ("acquire", "store", "integrity_check", "register")
FUTURE_OPERATIONS = ("local_parse", "local_index", "external_embedding", "external_llm",
                     "web_display", "qa_log", "file_download", "export")

SCHEMA = """
CREATE TABLE IF NOT EXISTS works (
    work_id TEXT PRIMARY KEY, work_key TEXT UNIQUE, title TEXT NOT NULL,
    authors TEXT NOT NULL, publication_year TEXT, source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
    version_id TEXT PRIMARY KEY, work_id TEXT NOT NULL REFERENCES works,
    source TEXT NOT NULL, source_record TEXT NOT NULL, version_key TEXT NOT NULL,
    version_type TEXT NOT NULL, publication_date TEXT, academic_status TEXT NOT NULL,
    UNIQUE (source, version_key)
);
CREATE TABLE IF NOT EXISTS external_identifiers (
    namespace TEXT NOT NULL, identifier TEXT NOT NULL, version_id TEXT NOT NULL REFERENCES versions,
    source TEXT NOT NULL, PRIMARY KEY (namespace, identifier, version_id)
);
CREATE INDEX IF NOT EXISTS identifier_lookup ON external_identifiers (namespace, identifier);
CREATE TABLE IF NOT EXISTS licenses (
    license_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions,
    source_url TEXT NOT NULL, format TEXT NOT NULL, principal TEXT NOT NULL,
    revision INTEGER NOT NULL, basis TEXT, evidence_source TEXT NOT NULL, license_type TEXT,
    state TEXT NOT NULL, operations TEXT NOT NULL, reason TEXT, checked_at TEXT NOT NULL,
    UNIQUE (version_id, source_url, format, revision)
);
CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions,
    format TEXT NOT NULL, source_url TEXT NOT NULL, storage_path TEXT NOT NULL,
    sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL, acquired_at TEXT NOT NULL,
    integrity_status TEXT NOT NULL, availability TEXT NOT NULL, etag TEXT,
    license_id TEXT NOT NULL REFERENCES licenses,
    UNIQUE (version_id, format, source_url, sha256)
);
CREATE TABLE IF NOT EXISTS batches (
    batch_id TEXT PRIMARY KEY, source_scope TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode = 'incremental'), expected_members TEXT NOT NULL,
    state TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS batch_items (
    batch_id TEXT NOT NULL REFERENCES batches, member TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, outcome TEXT NOT NULL DEFAULT 'pending',
    reason TEXT, retryable INTEGER NOT NULL DEFAULT 1,
    version_id TEXT REFERENCES versions, artifact_id TEXT REFERENCES artifacts, sha256 TEXT,
    cache_hits INTEGER NOT NULL DEFAULT 0, requests INTEGER NOT NULL DEFAULT 0,
    fulltext_requests INTEGER NOT NULL DEFAULT 0, downloads INTEGER NOT NULL DEFAULT 0,
    bytes_received INTEGER NOT NULL DEFAULT 0, elapsed_seconds REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (batch_id, member)
);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def storage_bytes(root):
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def is_redirected_root(path):
    """Inspect the directory entry itself before resolving the pilot path."""
    try:
        if os.name == "nt":
            # lstat may follow non-name-surrogate reparse points on Windows.
            attributes = ctypes.WinDLL("kernel32", use_last_error=True).GetFileAttributesW
            attributes.argtypes = (wintypes.LPCWSTR,)
            attributes.restype = wintypes.DWORD
            flags = attributes(str(path))
            if flags == 0xFFFFFFFF:
                raise ctypes.WinError(ctypes.get_last_error())
            return bool(flags & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return stat.S_ISLNK(path.lstat().st_mode)
    except FileNotFoundError:
        # Let the normal directory check report an unprepared pilot root.
        return False


def verify_private_directory(root):
    """Check actual access rights before reading or creating pilot data."""
    if not root.is_dir():
        raise ImportProblem("Prepare the private pilot directory first")
    if os.name == "nt":
        command = r"""
        $ErrorActionPreference = 'Stop'
        $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $allowed = @($identity, 'S-1-5-18', 'S-1-5-32-544')
        $root = Get-Item -LiteralPath $env:HELIX_PILOT_ACL_ROOT -Force
        if ($root.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Reparse point rejected' }
        $acl = [System.IO.Directory]::GetAccessControl($root.FullName)
        $sid = [System.Security.Principal.SecurityIdentifier]
        if ($acl.GetOwner($sid).Value -ne $identity -or -not $acl.AreAccessRulesProtected) {
            throw 'Owner and protected ACL required'
        }
        foreach ($item in @($root) + @(Get-ChildItem -LiteralPath $root.FullName -Recurse -Force)) {
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Reparse point rejected' }
            $acl = if ($item.PSIsContainer) {
                [System.IO.Directory]::GetAccessControl($item.FullName)
            } else {
                [System.IO.File]::GetAccessControl($item.FullName)
            }
            if ($acl.GetOwner($sid).Value -notin $allowed) { throw 'Unexpected file owner' }
            foreach ($rule in $acl.GetAccessRules($true, $true, $sid)) {
                if ($rule.AccessControlType -eq 'Allow' -and
                    $rule.IdentityReference.Value -notin ($allowed + 'S-1-3-4')) {
                    throw 'ACL grants access to another account or group'
                }
            }
        }
        """
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            env={**os.environ, "HELIX_PILOT_ACL_ROOT": str(root)},
            capture_output=True, timeout=20, check=False,
        )
        if result.returncode != 0:
            raise ImportProblem("Pilot ACL must be protected and limited to its owner, SYSTEM and Administrators")
    else:
        for item in (root, *root.rglob("*")):
            info = item.lstat()
            if item.is_symlink() or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise ImportProblem("Pilot files must be owner-only and may not be symbolic links")


class Registry:
    def __init__(self, root, *, artifact_limit=MAX_ARTIFACT, storage_limit=STORAGE_LIMIT,
                 access_check=verify_private_directory):
        root = Path(root).absolute()
        if is_redirected_root(root):
            raise ImportProblem("Pilot directory cannot be a symbolic link or reparse point")
        self.root = root.resolve()
        if self.root.is_relative_to(REPO):
            raise ImportProblem("Pilot directory must be independent of the repository")
        if self.root in REPO.parents:
            raise ImportProblem("Pilot directory cannot contain the repository")
        access_check(self.root)
        self.artifact_limit = min(artifact_limit, MAX_ARTIFACT)
        self.storage_limit = min(storage_limit, STORAGE_LIMIT)
        self.artifacts = self.root / "artifacts"
        self.manifests = self.root / "manifests"
        self.temp = self.root / "temp"
        for directory in (self.artifacts, self.manifests, self.temp):
            directory.mkdir(mode=0o700, exist_ok=True)
        db = self.root / "registry.sqlite3"
        if db.exists():
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as existing:
                if existing.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
                    raise ImportProblem("Existing database is not a Phase 7.1 registry")
        else:
            self._space()
        self.db = sqlite3.connect(db, isolation_level=None)
        try:
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys = ON")
            # Keep rollback journal, registry growth and report writes within the reserved space.
            page_size = self.db.execute("PRAGMA page_size").fetchone()[0]
            self.db.execute(f"PRAGMA max_page_count = {ADMIN_RESERVE // (4 * page_size)}")
            self.db.executescript(f"BEGIN IMMEDIATE; PRAGMA application_id = {APPLICATION_ID};\n"
                                  + SCHEMA + "\nCOMMIT;")
        except BaseException:
            self.db.close()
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

    def _space(self):
        available = self.storage_limit - ADMIN_RESERVE - storage_bytes(self.root)
        if available <= 0:
            raise ImportProblem("Pilot storage limit reached (including registry reserve)",
                                retryable=True, stop=True)
        return available

    def _register_version(self, article, source):
        version = self.db.execute("SELECT * FROM versions WHERE source=? AND version_key=?",
                                  (source, article.version_key)).fetchone()
        work_ids = {version["work_id"]} if version else set()
        work_key = f"{source}:{article.work_key}" if article.work_key else None
        if work_key:
            row = self.db.execute("SELECT work_id FROM works WHERE work_key=?", (work_key,)).fetchone()
            if row:
                work_ids.add(row[0])
        for ns, value in article.identifiers.items():
            rows = self.db.execute(
                "SELECT DISTINCT work_id FROM external_identifiers JOIN versions USING (version_id) "
                "WHERE namespace=? AND identifier=?", (ns, value),
            )
            work_ids.update(row[0] for row in rows)
        if len(work_ids) > 1:
            raise ImportProblem("Identifiers point to different works", status="review")
        work_id = next(iter(work_ids)) if work_ids else uuid4().hex
        if not work_ids:
            self.db.execute("INSERT INTO works VALUES (?, ?, ?, ?, ?, ?)",
                            (work_id, work_key, article.title, article.authors, article.year, source))
        if work_key:
            stored = self.db.execute("SELECT work_key FROM works WHERE work_id=?", (work_id,)).fetchone()[0]
            if stored and stored != work_key:
                raise ImportProblem("Source work relation conflicts with known identity", status="review")
            self.db.execute("UPDATE works SET work_key=? WHERE work_id=?", (work_key, work_id))
        version_id = version["version_id"] if version else uuid4().hex
        if version:
            if version["version_type"] != article.version_type:
                raise ImportProblem("Source version identity changed", status="review")
            self.db.execute("UPDATE versions SET academic_status=? WHERE version_id=?",
                            (article.academic_status, version_id))
        else:
            self.db.execute("INSERT INTO versions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (version_id, work_id, source, article.source_record, article.version_key,
                             article.version_type, article.date, article.academic_status))
        for ns, value in article.identifiers.items():
            self.db.execute("INSERT OR IGNORE INTO external_identifiers VALUES (?, ?, ?, ?)",
                            (ns, value, version_id, source))
        return version_id

    def _license(self, version_id, article, basis, kind, state, reason=None):
        evid = json_text({"record": article.source_record, "declared": article.license_basis,
                          "artifact_url": article.url})
        actions = {op: state == "verified" for op in PHASE_OPERATIONS}
        actions.update(dict.fromkeys(FUTURE_OPERATIONS, False))
        scope = (version_id, article.url, article.format)
        previous = self.db.execute(
            "SELECT * FROM licenses WHERE version_id=? AND source_url=? AND format=? "
            "ORDER BY revision DESC LIMIT 1", scope,
        ).fetchone()
        if previous and tuple(previous[k] for k in ("basis", "license_type", "state", "reason",
                                                   "evidence_source")) == (basis, kind, state, reason, evid):
            self.db.execute("UPDATE licenses SET checked_at=? WHERE license_id=?", (now(), previous[0]))
            return previous[0]
        identifier = uuid4().hex
        self.db.execute("INSERT INTO licenses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (identifier, *scope, OWNER, previous["revision"] + 1 if previous else 1,
                         basis, evid, kind, state, json_text(actions), reason, now()))
        return identifier

    def _prior_artifact(self, version_id, article):
        return self.db.execute(
            "SELECT * FROM artifacts WHERE version_id=? AND source_url=? AND format=? "
            "ORDER BY rowid DESC LIMIT 1", (version_id, article.url, article.format),
        ).fetchone()

    def _hash_matches(self, row):
        path = self.root / row["storage_path"]
        return (path.is_file() and path.stat().st_size == row["size_bytes"]
                and row["size_bytes"] < self.artifact_limit and digest(path.read_bytes()) == row["sha256"])

    def _store_blob(self, data, checksum):
        target = self.artifacts / checksum
        if target.is_file() and target.stat().st_size == len(data) and digest(target.read_bytes()) == checksum:
            return target
        if len(data) >= self._space():
            raise ImportProblem("Pilot storage limit reached", retryable=True, stop=True)
        stage = self.temp / "artifact.part"
        try:
            with stage.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            stage.replace(target)
        finally:
            stage.unlink(missing_ok=True)
        return target

    def _ingest(self, version_id, article, client):
        declared = normalize_license(article.license_basis)
        if not article.url:
            reason = "Only metadata or abstract is available from the source"
            self._license(version_id, article, article.license_basis, None, "unverified", reason)
            return "skipped", reason, None, 0
        if not article.open_access or declared is None:
            reason = "Source lacks supported CC BY or CC0 evidence for acquisition"
            self._license(version_id, article, article.license_basis, None, "denied", reason)
            return "license_denied", reason, None, 0
        previous = self._prior_artifact(version_id, article)
        etag = previous["etag"] if previous and self._hash_matches(previous) else None
        # No artifact file is created until validity and license evidence agree.
        available = self._space()
        data, validator = client.download(article, min(self.artifact_limit, available), etag)
        cache_hit = data is None
        if cache_hit:
            if not etag:
                raise ImportProblem("Received cache validation without a verified original")
            data = (self.root / previous["storage_path"]).read_bytes()
        elif len(data) >= self.artifact_limit:
            raise ImportProblem("Artifact size limit reached", stop=True)
        elif len(data) >= available:
            raise ImportProblem("Pilot storage limit reached", retryable=True, stop=True)
        try:
            basis, (kind, number) = verify_artifact(article, data)
        except ImportProblem as exc:
            self._license(version_id, article, article.license_basis, declared[0], "unverified", str(exc))
            return exc.status, str(exc), None, 0
        license_id = self._license(version_id, article, basis, f"{kind} {number}".strip(), "verified")
        checksum = digest(data)
        known = self.db.execute(
            "SELECT * FROM artifacts WHERE version_id=? AND format=? AND source_url=? AND sha256=?",
            (version_id, article.format, article.url, checksum),
        ).fetchone()
        target = self._store_blob(data, checksum)
        if known:
            self.db.execute("UPDATE artifacts SET etag=? WHERE artifact_id=?", (validator, known[0]))
            return "exists", None, known[0], int(cache_hit)
        artifact_id = uuid4().hex
        self.db.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (artifact_id, version_id, article.format, article.url,
                         target.relative_to(self.root).as_posix(), checksum, len(data), now(),
                         "verified", "registered", validator, license_id))
        return "updated" if previous else "added", None, artifact_id, 0

    def import_batch(self, batch_id, members, client, *, mode="incremental", skip_members=None):
        if mode != "incremental":
            raise ImportProblem("Only incremental import is implemented")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", batch_id):
            raise ImportProblem("Invalid batch ID")
        expected = list(dict.fromkeys(f"{ns}:{normalize_id(ns, value)}" for ns, value in members))
        skip = set(skip_members or ())
        if not 1 <= len(expected) <= 10:
            raise ImportProblem("An import batch needs 1–10 unique identifiers")
        scope = json_text({"source": client.source, "selection": "explicit-identifiers"})
        with self.transaction():
            batch = self.db.execute("SELECT * FROM batches WHERE batch_id=?", (batch_id,)).fetchone()
            if batch and (batch["source_scope"], batch["expected_members"]) != (scope, json_text(expected)):
                raise ImportProblem("Existing batch ID has different scope or members")
            if batch and batch["state"].startswith("complete") and (
                    self.manifests / f"{batch_id}.json").is_file():
                return self.batch_report(batch_id)
            if not batch:
                self._space()
                self.db.execute("INSERT INTO batches VALUES (?, ?, ?, ?, 'running', ?, NULL)",
                                (batch_id, scope, mode, json_text(expected), now()))
                self.db.executemany("INSERT INTO batch_items(batch_id, member) VALUES (?, ?)",
                                    [(batch_id, member) for member in expected])
        stopped = False
        for member in expected:
            if member in skip:
                continue
            with self.transaction():
                row = self.db.execute("SELECT * FROM batch_items WHERE batch_id=? AND member=?",
                                      (batch_id, member)).fetchone()
                if not row["retryable"]:
                    continue
                # This name is owned by the registry and the write transaction serializes its use.
                (self.temp / "artifact.part").unlink(missing_ok=True)
                start = monotonic()
                counters = ("requests", "fulltext_requests", "downloads", "bytes_read")
                before = tuple(getattr(client, key, 0) for key in counters)
                version_id = artifact_id = checksum = None
                cache = retryable = stop = 0
                self.db.execute("SAVEPOINT article")
                try:
                    self._space()
                    article = client.lookup(*member.split(":", 1))
                    version_id = self._register_version(article, client.source)
                    outcome, reason, artifact_id, cache = self._ingest(version_id, article, client)
                    if artifact_id:
                        checksum = self.db.execute("SELECT sha256 FROM artifacts WHERE artifact_id=?",
                                                   (artifact_id,)).fetchone()[0]
                except ImportProblem as exc:
                    self.db.execute("ROLLBACK TO article")
                    version_id = artifact_id = None
                    outcome, reason, retryable, stop = exc.status, str(exc), exc.retryable, exc.stop
                self.db.execute("RELEASE article")
                counts = tuple(getattr(client, key, 0) - prior for key, prior in zip(counters, before))
                self.db.execute(
                    "UPDATE batch_items SET attempts=attempts+1,outcome=?,reason=?,retryable=?,"
                    "version_id=?,artifact_id=?,sha256=?,cache_hits=cache_hits+?,requests=requests+?,"
                    "fulltext_requests=fulltext_requests+?,downloads=downloads+?,"
                    "bytes_received=bytes_received+?,elapsed_seconds=elapsed_seconds+? "
                    "WHERE batch_id=? AND member=?",
                    (outcome, reason, retryable, version_id, artifact_id, checksum, cache, *counts,
                     monotonic() - start, batch_id, member),
                )
            if stop:
                stopped = True
                break
        return self._finish_batch(batch_id, stopped)

    def _finish_batch(self, batch_id, stopped):
        with self.transaction():
            report = self.batch_report(batch_id)
            outcomes = {item["outcome"] for item in report["items"]}
            if stopped:
                state = "paused"
            elif any(item["retryable"] for item in report["items"]):
                state = "partial" if "pending" not in outcomes else "paused"
            elif outcomes & {"failed", "review", "skipped", "license_denied"}:
                state = "complete_with_exclusions"
            else:
                state = "complete"
            if report["state"] != state:
                self.db.execute("UPDATE batches SET state=?, finished_at=? WHERE batch_id=?",
                                (state, now() if state.startswith("complete") else None, batch_id))
            report = self.batch_report(batch_id)
            report["storage_bytes_before_manifest"] = storage_bytes(self.root)
            rendered = (json_text(report) + "\n").encode("utf-8")
            if len(rendered) + storage_bytes(self.root) < self.storage_limit - ADMIN_RESERVE // 2:
                path = self.manifests / f"{batch_id}.json"
                temp = self.temp / "manifest.part"
                temp.write_bytes(rendered)
                temp.replace(path)
        return report

    def batch_report(self, batch_id):
        row = self.db.execute("SELECT * FROM batches WHERE batch_id=?", (batch_id,)).fetchone()
        if not row:
            raise ImportProblem("Unknown batch ID")
        report = dict(row)
        report["source_scope"] = json.loads(report["source_scope"])
        report["expected_members"] = json.loads(report["expected_members"])
        report["items"] = [dict(item) for item in self.db.execute(
            "SELECT * FROM batch_items WHERE batch_id=? ORDER BY rowid", (batch_id,),
        )]
        report["actual_members"] = [item["member"] for item in report["items"] if item["attempts"]]
        return report
