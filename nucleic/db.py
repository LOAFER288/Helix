"""B1：独立、可迁移、带版本管理的小核酸科研 SQLite 数据库。

设计遵循 docs/DATA_SCHEMA.md。与现有业务 SQLite 分离；原始数据不可被标准化覆盖：
对原件、证据及原始字段设置数据库级不可变触发器，标准化与人工修订均以新行/新修订记录。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from nucleic import SCHEMA_VERSION

DEFAULT_DB_PATH = Path(os.environ.get(
    "HELIX_NUCLEIC_DB",
    str(Path(__file__).resolve().parent.parent.parent / "output" / "milestone-b-runtime" / "nucleic_db.sqlite3"),
))


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str | bytes) -> str:
    """支持字符串或原始字节的 SHA-256，供证据回放、文件摘要与导出登记共用。"""
    return sha256_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))


# 迁移按序号执行；每次迁移都在 schema_meta 记录版本与哈希。
MIGRATIONS: list[tuple[int, str]] = [
    (1, """
CREATE TABLE patent_family (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL DEFAULT 'public_patent',
    family_type TEXT,
    family_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(namespace, family_type, family_id)
);

CREATE TABLE patent_publication (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id INTEGER REFERENCES patent_family(id) ON DELETE SET NULL,
    authority TEXT NOT NULL,
    publication_number TEXT NOT NULL,
    original_number TEXT,
    title TEXT,
    title_zh TEXT,
    language TEXT,
    publication_date TEXT,
    assignee TEXT,
    is_family_representative INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT,
    UNIQUE(authority, publication_number)
);

CREATE TABLE source_version (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    publication_id INTEGER REFERENCES patent_publication(id) ON DELETE SET NULL,
    role TEXT NOT NULL,                 -- pdf_body / sequence_listing / erratum / curated_import / publisher_html
    source_namespace TEXT NOT NULL,     -- patent_office / google_patents / cm_sirnadb / group_excel
    original_uri TEXT,
    acquired_at TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    media_type TEXT NOT NULL,
    path_ref TEXT,
    license_status TEXT NOT NULL DEFAULT 'unverified',
    access_status TEXT NOT NULL DEFAULT 'local_restricted',
    extraction_source TEXT NOT NULL DEFAULT 'native',
    notes TEXT,
    UNIQUE(source_namespace, sha256, role)
);

CREATE TABLE evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_version_id INTEGER NOT NULL REFERENCES source_version(id),
    evidence_key TEXT NOT NULL UNIQUE,
    physical_page INTEGER,
    printed_page TEXT,
    table_id TEXT,
    table_row INTEGER,
    table_col INTEGER,
    bbox_json TEXT,
    xml_path TEXT,
    seq_listing_position TEXT,
    raw_text TEXT NOT NULL,
    raw_text_sha256 TEXT NOT NULL,
    extraction_method TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    confidence TEXT NOT NULL DEFAULT 'native',   -- native / auxiliary_text / ocr_low_confidence / missing
    created_at TEXT NOT NULL
);
CREATE INDEX idx_evidence_source ON evidence(source_version_id, physical_page);

CREATE TABLE gene (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    taxonomy_id INTEGER,
    source_gene_id TEXT,
    symbol TEXT NOT NULL,
    organism TEXT,
    UNIQUE(symbol, taxonomy_id)
);

CREATE TABLE transcript (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gene_id INTEGER REFERENCES gene(id) ON DELETE SET NULL,
    accession TEXT NOT NULL,
    version TEXT,
    namespace TEXT NOT NULL DEFAULT 'RefSeq',
    source TEXT,
    UNIQUE(accession, version, namespace)
);

CREATE TABLE compound (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    publication_id INTEGER NOT NULL REFERENCES patent_publication(id),
    source_compound_id TEXT,
    id_scope TEXT NOT NULL DEFAULT 'publication',
    source_role TEXT,                    -- example / table / claim
    status TEXT NOT NULL DEFAULT 'candidate',
    UNIQUE(publication_id, id_scope, source_compound_id)
);

CREATE TABLE compound_revision (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    compound_id INTEGER NOT NULL REFERENCES compound(id),
    revision_no INTEGER NOT NULL DEFAULT 1,
    parent_revision_id INTEGER REFERENCES compound_revision(id),
    status TEXT NOT NULL DEFAULT 'candidate',   -- candidate/normalized/pending_review/approved/published/rejected/conflict/insufficient_evidence/revised
    qc_grade TEXT,
    risk_tags_json TEXT,
    parse_version TEXT,
    rule_version TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(compound_id, revision_no)
);

CREATE TABLE strand (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    compound_revision_id INTEGER NOT NULL REFERENCES compound_revision(id),
    role TEXT NOT NULL,                   -- sense / antisense / single / unknown
    role_raw TEXT,
    seq_id_no INTEGER,
    seq_id_scope TEXT,                    -- 限定在单个 source_version 作用域，禁止跨专利按编号合并
    raw_sequence TEXT NOT NULL,
    raw_mod_notation TEXT,
    raw_direction TEXT,
    normalized_sequence TEXT,
    normalized_direction TEXT,
    polymer_type TEXT,                    -- RNA / DNA / DNA/RNA / modified / unknown
    parse_status TEXT NOT NULL DEFAULT 'pending',
    quality_grade TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_strand_seq ON strand(normalized_sequence);
CREATE INDEX idx_strand_revision ON strand(compound_revision_id);

CREATE TABLE mod_annotation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strand_id INTEGER NOT NULL REFERENCES strand(id),
    raw_token TEXT NOT NULL,
    token_start INTEGER NOT NULL,
    token_end INTEGER NOT NULL,
    base TEXT,
    standard_code TEXT,
    category TEXT NOT NULL,              -- sugar/base/backbone/terminal/conjugate/backbone_type/unknown
    coordinate_type TEXT,                -- position / inter_nucleotide / 5_prime / 3_prime / unknown
    position INTEGER,
    position_raw TEXT,
    dict_version TEXT NOT NULL,
    parse_status TEXT NOT NULL DEFAULT 'pending',
    evidence_id INTEGER REFERENCES evidence(id)
);

CREATE TABLE experiment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    compound_revision_id INTEGER NOT NULL REFERENCES compound_revision(id),
    gene_id INTEGER REFERENCES gene(id) ON DELETE SET NULL,
    transcript_id INTEGER REFERENCES transcript(id) ON DELETE SET NULL,
    source_experiment_id TEXT,
    context TEXT,
    cell_line_raw TEXT,
    cell_line_norm TEXT,
    organism TEXT,
    assay_method_raw TEXT,
    delivery_method_raw TEXT,
    concentration_raw TEXT,
    concentration_value REAL,
    concentration_unit TEXT,
    time_raw TEXT,
    time_value REAL,
    time_unit TEXT,
    control_basis TEXT,
    normalization_note TEXT,
    header_json TEXT,
    footnote TEXT,
    status TEXT NOT NULL DEFAULT 'candidate',
    created_at TEXT NOT NULL
);

CREATE TABLE measurement (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id INTEGER NOT NULL REFERENCES experiment(id),
    parent_measurement_id INTEGER REFERENCES measurement(id),
    revision_no INTEGER NOT NULL DEFAULT 1,
    source_location TEXT,
    raw_metric_name TEXT NOT NULL,
    raw_value TEXT NOT NULL,
    raw_unit TEXT,
    comparator TEXT,
    metric_type TEXT,                    -- silencing_percent / mrna_remaining_percent / ic50 / off_target / other
    numeric_value REAL,
    unit TEXT,
    sd REAL,
    sem REAL,
    n_replicates INTEGER,
    standard_metric TEXT,
    standard_value REAL,
    conversion_basis TEXT,
    conversion_rule_version TEXT,
    status TEXT NOT NULL DEFAULT 'candidate',
    created_at TEXT NOT NULL
);

CREATE TABLE relation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_type TEXT NOT NULL,
    from_id INTEGER NOT NULL,
    to_type TEXT NOT NULL,
    to_id INTEGER NOT NULL,
    relation_type TEXT NOT NULL,         -- compound_seqid / duplex_pair / compound_measurement / synonym_molecule
    match_basis TEXT NOT NULL,
    match_method TEXT NOT NULL,
    candidates_json TEXT,
    conflict TEXT,
    confidence TEXT NOT NULL DEFAULT 'native',
    status TEXT NOT NULL DEFAULT 'candidate',  -- candidate/confirmed/conflict/rejected
    evidence_id INTEGER REFERENCES evidence(id),
    created_at TEXT NOT NULL
);
CREATE INDEX idx_relation_from ON relation(from_type, from_id);

CREATE TABLE observation_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    evidence_id INTEGER NOT NULL REFERENCES evidence(id),
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    field_path TEXT,
    role TEXT NOT NULL DEFAULT 'supports',
    UNIQUE(evidence_id, entity_type, entity_id, field_path, role)
);

CREATE TABLE review_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    reviewer TEXT NOT NULL,
    reviewed_at TEXT NOT NULL,
    decision TEXT NOT NULL,              -- approve/reject/revise/conflict/insufficient_evidence
    reason TEXT,
    before_json TEXT,
    after_json TEXT,
    evidence_ids_json TEXT,
    training_admission TEXT              -- admitted / excluded / pending
);

CREATE TABLE revision_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    revision_no INTEGER NOT NULL,
    field_name TEXT NOT NULL,
    raw_value TEXT,
    normalized_value TEXT,
    revised_value TEXT,
    change_basis TEXT NOT NULL,
    evidence_id INTEGER REFERENCES evidence(id),
    created_at TEXT NOT NULL
);

CREATE TABLE qc_issue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    rule_id TEXT NOT NULL,
    severity TEXT NOT NULL,              -- blocker / warning / info
    message TEXT NOT NULL,
    evidence_id INTEGER REFERENCES evidence(id),
    status TEXT NOT NULL DEFAULT 'open', -- open / resolved / overridden
    created_at TEXT NOT NULL
);
CREATE INDEX idx_qc_entity ON qc_issue(entity_type, entity_id, status);

CREATE TABLE extraction_profile (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_key TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    config_json TEXT NOT NULL,
    config_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE extraction_task (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL UNIQUE,
    profile_key TEXT NOT NULL,
    profile_version TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,                -- queued/running/succeeded/failed/cancelled/interrupted
    stage TEXT,
    progress_json TEXT,
    checkpoint_json TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 2,
    limits_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE task_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES extraction_task(id),
    step TEXT NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE task_step (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES extraction_task(id),
    step_name TEXT NOT NULL,
    status TEXT NOT NULL,
    checkpoint_json TEXT,
    started_at TEXT,
    finished_at TEXT,
    UNIQUE(task_id, step_name)
);

CREATE TABLE release (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    release_tag TEXT NOT NULL UNIQUE,
    schema_version INTEGER NOT NULL,
    approved_by TEXT NOT NULL,
    basis TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE release_member (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id INTEGER NOT NULL REFERENCES release(id),
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    frozen_json TEXT NOT NULL,
    UNIQUE(release_id, entity_type, entity_id)
);

CREATE TABLE export_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id INTEGER REFERENCES release(id),
    export_kind TEXT NOT NULL,           -- raw/normalized/approved/training/exceptions/evidence
    file_format TEXT NOT NULL,
    filter_json TEXT,
    row_count INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    path_ref TEXT,
    created_at TEXT NOT NULL
);

-- 原始数据不可覆盖（数据库级守卫）
CREATE TRIGGER trg_source_version_immutable BEFORE UPDATE ON source_version
BEGIN SELECT RAISE(ABORT, 'source_version is immutable'); END;
CREATE TRIGGER trg_source_version_no_delete BEFORE DELETE ON source_version
BEGIN SELECT RAISE(ABORT, 'source_version cannot be deleted'); END;
CREATE TRIGGER trg_evidence_immutable BEFORE UPDATE ON evidence
BEGIN SELECT RAISE(ABORT, 'evidence is immutable'); END;
CREATE TRIGGER trg_evidence_no_delete BEFORE DELETE ON evidence
BEGIN SELECT RAISE(ABORT, 'evidence cannot be deleted'); END;
CREATE TRIGGER trg_strand_raw_immutable BEFORE UPDATE OF raw_sequence, raw_mod_notation, raw_direction ON strand
BEGIN SELECT RAISE(ABORT, 'raw strand fields are immutable; create a new revision'); END;
CREATE TRIGGER trg_measurement_raw_immutable BEFORE UPDATE OF raw_metric_name, raw_value, raw_unit, comparator ON measurement
BEGIN SELECT RAISE(ABORT, 'raw measurement fields are immutable; create a new revision'); END;
CREATE TRIGGER trg_review_event_immutable BEFORE UPDATE ON review_event
BEGIN SELECT RAISE(ABORT, 'review_event is immutable'); END;
"""),
    # 里程碑 B+：有效修订值字段、修订链与发布冻结摘要（仅增量列，不改写历史数据）
    (2, """
ALTER TABLE strand ADD COLUMN effective_mod_notation TEXT;
ALTER TABLE measurement ADD COLUMN effective_raw_value TEXT;
ALTER TABLE measurement ADD COLUMN effective_raw_unit TEXT;
ALTER TABLE compound_revision ADD COLUMN superseded_by_id INTEGER REFERENCES compound_revision(id);
ALTER TABLE revision_history ADD COLUMN previous_entity_id INTEGER;
ALTER TABLE release_member ADD COLUMN bundle_sha256 TEXT;
CREATE INDEX idx_revision_compound ON compound_revision(compound_id, revision_no);
"""),
    # 里程碑 B+：表格错行/缺格审查队列（不进入正式测量数据）
    (3, """
CREATE TABLE table_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_version_id INTEGER REFERENCES source_version(id),
    publication_id INTEGER REFERENCES patent_publication(id),
    table_id TEXT,
    physical_page INTEGER,
    reason TEXT NOT NULL,
    payload_json TEXT,
    status TEXT NOT NULL DEFAULT 'pending_review',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_table_audit_status ON table_audit(status, id);
"""),
    # 里程碑 B+：独立参考数据库（官方 CMsiRNAdb 参考数据与 Helix 候选/人工审核数据严格分区）
    (4, """
CREATE TABLE reference_record (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type TEXT NOT NULL,              -- official_reference / helix_candidate / web_spreadsheet_import
    source_path TEXT,
    source_sha256 TEXT,
    source_version TEXT,
    source_row_no INTEGER,
    record_key TEXT NOT NULL UNIQUE,
    patent_id TEXT,
    target_gene TEXT,
    gene_id TEXT,
    accession TEXT,
    compound_name TEXT,
    antisense_seq TEXT,
    sense_seq TEXT,
    antisense_mod TEXT,
    sense_mod TEXT,
    inhibition_raw TEXT,
    sd_raw TEXT,
    cell_type TEXT,
    concentration TEXT,
    administration_time TEXT,
    raw_json TEXT NOT NULL,
    review_status TEXT NOT NULL DEFAULT 'unreviewed',
    training_admitted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_reference_source ON reference_record(source_type, id);
CREATE INDEX idx_reference_gene ON reference_record(target_gene);
CREATE INDEX idx_reference_antiseq ON reference_record(antisense_seq);

CREATE TABLE reference_import_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    total_rows INTEGER NOT NULL DEFAULT 0,
    imported_rows INTEGER NOT NULL DEFAULT 0,
    skipped_duplicates INTEGER NOT NULL DEFAULT 0,
    failed_rows INTEGER NOT NULL DEFAULT 0,
    missing_fields INTEGER NOT NULL DEFAULT 0,
    last_row_no INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    stats_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(source_sha256, source_kind)
);
"""),
    # v0.7.3：科研内容哈希与审核/发布版本绑定、字段级证据适用范围、训练集版本清单
    # 仅增量列与新表；不修改、不伪造任何历史审核事件或历史发布记录。
    (5, """
ALTER TABLE review_event ADD COLUMN content_hash TEXT;
ALTER TABLE review_event ADD COLUMN content_manifest_version TEXT;
ALTER TABLE release ADD COLUMN content_hash TEXT;
ALTER TABLE release_member ADD COLUMN content_hash TEXT;
ALTER TABLE observation_evidence ADD COLUMN scope_json TEXT;
CREATE INDEX idx_review_event_content ON review_event(entity_type, entity_id, decision, id);

CREATE TABLE training_dataset (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_tag TEXT NOT NULL UNIQUE,
    release_tag TEXT,
    content_hash TEXT NOT NULL,
    export_rule_version TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    file_sha256 TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- 来源授权撤回审计表：source_version 不可变，撤回通过新增事件记录，不篡改历史原件登记
CREATE TABLE source_revocation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_version_id INTEGER NOT NULL REFERENCES source_version(id),
    reason TEXT NOT NULL,
    revoked_by TEXT NOT NULL,
    revoked_at TEXT NOT NULL,
    UNIQUE(source_version_id)
);
"""),
]


def db_path(path: str | Path | None = None) -> Path:
    return Path(path) if path is not None else DEFAULT_DB_PATH


@contextmanager
def connect(path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """打开数据库连接；每次强制开启外键约束与行字典访问。"""
    target = db_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(path: str | Path | None = None) -> dict[str, Any]:
    """建立或升级数据库，返回当前版本与执行过的迁移。"""
    applied: list[int] = []
    with connect(path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_meta (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL,
                migration_sha256 TEXT NOT NULL
            )
        """)
        current = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_meta").fetchone()["v"]
        for version, sql in MIGRATIONS:
            if version <= current:
                continue
            conn.executescript(sql)
            conn.execute(
                "INSERT INTO schema_meta(version, applied_at, migration_sha256) VALUES (?, ?, ?)",
                (version, utc_now(), sha256_text(sql)),
            )
            applied.append(version)
        final = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_meta").fetchone()["v"]
        tables = [r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )]
    return {"db_path": str(db_path(path)), "version": final, "applied": applied, "tables": tables}


def integrity_check(path: str | Path | None = None) -> dict[str, Any]:
    """数据库完整性与外键检查。"""
    with connect(path) as conn:
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_key_check").fetchall()
        version = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_meta").fetchone()["v"]
        counts = {
            row["name"]: conn.execute(f"SELECT COUNT(*) AS c FROM {row['name']}").fetchone()["c"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        }
    return {"integrity": ok, "foreign_key_violations": [dict(r) for r in fk],
            "schema_version": version, "counts": counts}


def insert_row(conn: sqlite3.Connection, table: str, data: dict[str, Any]) -> int:
    allowed = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    keys = [k for k in data if k in allowed]
    cols = ", ".join(keys)
    marks = ", ".join("?" for _ in keys)
    cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", [data[k] for k in keys])
    return int(cur.lastrowid)


def get_row(conn: sqlite3.Connection, table: str, row_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
    return dict(row) if row else None


def json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def json_load(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default
