"""科研内容清单与确定性哈希（v0.7.3）：审核绑定的是「审核确定的科研数据版本」，而非审核记录 ID。

设计原则：
1. 清单只覆盖科研内容（身份、序列、修饰、靶基因、实验条件、测量、关系、字段证据、来源原件哈希、
   科学解析规则/字典版本），显式排除状态、审核人、QC、日志、创建时间、导出次数与界面状态，
   避免审核状态自身改变造成循环哈希，也避免无关运行字段使有效审核失效。
2. 所有集合按确定性序列化排序；相同内容无论 JSON 键顺序、查询行顺序、证据绑定顺序如何变化，
   哈希完全一致；重复测量作为独立元素保留，不因去重而丢失。
3. 关系端点使用内容派生的稳定实体键，而非数据库自增 ID，便于独立库复现与迁移核对。
4. 历史审核事件缺少 content_hash 时不伪造、不自动提升为可信，保守判为需要重新审核。
"""

from __future__ import annotations

import json
from typing import Any

from nucleic import DICT_VERSION, PARSER_VERSION, QC_RULES_VERSION
from nucleic.association_guard import DIRECTION_RELIABILITY_POLICY_VERSION
from nucleic.db import json_load, sha256_text

CONTENT_MANIFEST_VERSION = "sci-manifest-v1"
CONTENT_HASH_ALGORITHM = "sha256"
EXPORT_RULE_VERSION = "export-rules-v0.7.3"

# 只读科研字段白名单：状态、审核、QC、时间戳、QC 等级、风险标签等运行字段一律不进入清单
_FIELDS: dict[str, tuple[str, ...]] = {
    "patent_publication": (
        "authority", "publication_number", "original_number", "title", "title_zh",
        "language", "publication_date", "assignee", "is_family_representative", "metadata_json",
    ),
    "compound": ("publication_id", "source_compound_id", "id_scope", "source_role"),
    "compound_revision": ("compound_id", "revision_no", "parent_revision_id", "parse_version", "rule_version"),
    "gene": ("taxonomy_id", "source_gene_id", "symbol", "organism"),
    "transcript": ("gene_id", "accession", "version", "namespace", "source"),
    "strand": (
        "role", "role_raw", "seq_id_no", "seq_id_scope", "raw_sequence", "raw_mod_notation",
        "raw_direction", "normalized_sequence", "normalized_direction", "effective_mod_notation",
        "polymer_type",
    ),
    "mod_annotation": (
        "raw_token", "token_start", "token_end", "base", "standard_code", "category",
        "coordinate_type", "position", "position_raw", "dict_version",
    ),
    "experiment": (
        "gene_id", "transcript_id", "source_experiment_id", "context", "cell_line_raw",
        "cell_line_norm", "organism", "assay_method_raw", "delivery_method_raw",
        "concentration_raw", "concentration_value", "concentration_unit", "time_raw",
        "time_value", "time_unit", "control_basis", "normalization_note", "header_json", "footnote",
    ),
    "measurement": (
        "parent_measurement_id", "revision_no", "source_location", "raw_metric_name", "raw_value",
        "raw_unit", "comparator", "metric_type", "numeric_value", "unit", "sd", "sem",
        "n_replicates", "standard_metric", "standard_value", "conversion_basis",
        "conversion_rule_version", "effective_raw_value", "effective_raw_unit",
    ),
    "relation": (
        "from_type", "from_id", "to_type", "to_id", "relation_type", "match_basis",
        "match_method", "candidates_json", "conflict", "confidence",
    ),
    "observation_evidence": ("evidence_id", "entity_type", "entity_id", "field_path", "role", "scope_json"),
    "evidence": (
        "evidence_key", "source_version_id", "physical_page", "printed_page", "table_id",
        "table_row", "table_col", "bbox_json", "xml_path", "seq_listing_position",
        "raw_text_sha256", "extraction_method", "parser_version", "confidence",
    ),
    "source_version": (
        "publication_id", "role", "source_namespace", "original_uri", "sha256", "byte_size",
        "media_type", "extraction_source",
    ),
}


def canonical_json(value: Any) -> str:
    """确定性 JSON 序列化：键排序、紧凑分隔符；不依赖插入顺序。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _canonical_list(items: list[Any], *, dedup: bool = False) -> list[Any]:
    encoded = [canonical_json(x) for x in items]
    pairs = sorted(set(zip(encoded, items)) if dedup else zip(encoded, items), key=lambda p: p[0])
    return [p[1] for p in pairs]


def _pick(row: dict[str, Any], table: str) -> dict[str, Any]:
    return {k: row.get(k) for k in _FIELDS[table] if k in row}


def _content_entity_key(etype: str, eid: Any, by_table: dict[str, dict[int, dict[str, Any]]]) -> str:
    """用内容派生的稳定键替代自增 ID，避免行顺序/ID 变化影响哈希。"""
    try:
        eid_i = int(eid)
    except (TypeError, ValueError):
        return f"{etype}:{eid}"
    row = by_table.get(etype, {}).get(eid_i)
    if not row:
        return f"{etype}:{eid}"
    if etype == "compound_revision":
        comp = by_table.get("compound", {}).get(int(row.get("compound_id") or 0), {})
        return f"rev:{comp.get('source_compound_id')}:v{row.get('revision_no')}"
    if etype == "compound":
        return f"compound:{row.get('publication_id')}:{row.get('source_compound_id')}"
    if etype == "strand":
        return (f"strand:{row.get('role')}:{row.get('raw_sequence') or ''}:"
                f"{row.get('raw_mod_notation') or ''}:{row.get('seq_id_no')}")
    if etype == "experiment":
        return (f"exp:{row.get('source_experiment_id')}:{row.get('cell_line_raw')}:"
                f"{row.get('concentration_raw')}:{row.get('time_raw')}:{row.get('context')}")
    if etype == "measurement":
        return (f"meas:{row.get('source_location')}:{row.get('raw_metric_name')}:"
                f"{row.get('raw_value')}:{row.get('raw_unit')}")
    return f"{etype}:{eid}"


_BUNDLE_PLURAL_KEYS = {
    "strand": "strands", "mod_annotation": "mod_annotations",
    "experiment": "experiments", "measurement": "measurements", "relation": "relations",
}


def bundle_content_manifest(bundle: dict[str, Any]) -> dict[str, Any]:
    """由一条修订的完整科研记录包生成版本化内容清单（不依赖实时连接）。"""
    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    for table in _FIELDS:
        val = bundle.get(table)
        if val is None and table in _BUNDLE_PLURAL_KEYS:
            val = bundle.get(_BUNDLE_PLURAL_KEYS[table])
        if isinstance(val, dict):
            val = [val]
        rows_by_table[table] = [dict(r) for r in (val or []) if isinstance(r, dict)]
    by_id: dict[str, dict[int, dict[str, Any]]] = {}
    for table, rows in rows_by_table.items():
        by_id[table] = {int(r["id"]): r for r in rows if r.get("id") is not None}

    evidence_keys = sorted({str(r.get("evidence_key") or "") for r in rows_by_table["evidence"] if r.get("evidence_key")})
    source_sha = sorted({str(r.get("sha256") or "") for r in rows_by_table["source_version"] if r.get("sha256")})
    rule_versions = sorted({
        str(v) for v in (
            CONTENT_MANIFEST_VERSION, PARSER_VERSION, DICT_VERSION, QC_RULES_VERSION,
            DIRECTION_RELIABILITY_POLICY_VERSION,
        ) if v
    } | {
        str(r.get("parser_version")) for r in rows_by_table["evidence"] if r.get("parser_version")
    } | {
        str(r.get("dict_version")) for r in rows_by_table["mod_annotation"] if r.get("dict_version")
    } | {
        str(r.get("parse_version")) for r in rows_by_table["compound_revision"] if r.get("parse_version")
    } | {
        str(r.get("rule_version")) for r in rows_by_table["compound_revision"] if r.get("rule_version")
    } | {
        str(r.get("conversion_rule_version")) for r in rows_by_table["measurement"] if r.get("conversion_rule_version")
    })

    def _canon_row(table: str, row: dict[str, Any]) -> dict[str, Any]:
        d = _pick(row, table)
        if table == "relation":
            d["from_key"] = _content_entity_key(str(row.get("from_type")), row.get("from_id"), by_id)
            d["to_key"] = _content_entity_key(str(row.get("to_type")), row.get("to_id"), by_id)
            ev = by_id["evidence"].get(int(row["evidence_id"])) if row.get("evidence_id") is not None else None
            d["evidence_key"] = ev.get("evidence_key") if ev else None
        elif table == "observation_evidence":
            d["entity_key"] = _content_entity_key(str(row.get("entity_type")), row.get("entity_id"), by_id)
            ev = by_id["evidence"].get(int(row["evidence_id"])) if row.get("evidence_id") is not None else None
            d["evidence_key"] = ev.get("evidence_key") if ev else None
        elif table == "evidence":
            src = by_id["source_version"].get(int(row["source_version_id"])) if row.get("source_version_id") is not None else None
            d["source_sha256"] = src.get("sha256") if src else None
        elif table == "mod_annotation":
            st = by_id["strand"].get(int(row["strand_id"])) if row.get("strand_id") is not None else None
            d["strand_key"] = _content_entity_key("strand", row.get("strand_id"), by_id)
            ev = by_id["evidence"].get(int(row["evidence_id"])) if row.get("evidence_id") is not None else None
            d["evidence_key"] = ev.get("evidence_key") if ev else None
            if st:
                d["strand_role"] = st.get("role")
        elif table == "measurement":
            d["experiment_key"] = _content_entity_key("experiment", row.get("experiment_id"), by_id)
        elif table == "experiment":
            d["revision_key"] = _content_entity_key("compound_revision", row.get("compound_revision_id"), by_id)
            gene = by_id["gene"].get(int(row["gene_id"])) if row.get("gene_id") is not None else None
            trans = by_id["transcript"].get(int(row["transcript_id"])) if row.get("transcript_id") is not None else None
            d["gene_symbol"] = gene.get("symbol") if gene else None
            d["transcript_accession"] = trans.get("accession") if trans else None
        elif table == "strand":
            d["revision_key"] = _content_entity_key("compound_revision", row.get("compound_revision_id"), by_id)
        return d

    manifest: dict[str, Any] = {
        "manifest_version": CONTENT_MANIFEST_VERSION,
        "hash_algorithm": CONTENT_HASH_ALGORITHM,
        "rule_versions": rule_versions,
        "source_original_sha256": source_sha,
        "evidence_keys": evidence_keys,
    }
    for table in ("patent_publication", "compound", "compound_revision", "gene", "transcript",
                  "strand", "mod_annotation", "experiment", "measurement", "relation",
                  "observation_evidence", "evidence", "source_version"):
        manifest[table] = _canonical_list([_canon_row(table, r) for r in rows_by_table[table]])
    return manifest


def bundle_content_hash(bundle: dict[str, Any]) -> str:
    """计算一条修订科研内容的确定性哈希。"""
    return sha256_text(canonical_json(bundle_content_manifest(bundle)))


def revision_bundle_from_conn(conn, root_rev_id: int) -> dict[str, Any]:
    """读取一条修订的完整科研记录包（含专利身份、靶基因与转录本）；Store._revision_bundle 复用此实现。"""
    from nucleic.db import get_row
    rev = get_row(conn, "compound_revision", root_rev_id)
    if not rev:
        raise KeyError(f"compound_revision#{root_rev_id} not found")
    comp = get_row(conn, "compound", rev["compound_id"])
    pub = get_row(conn, "patent_publication", comp["publication_id"]) if comp and comp.get("publication_id") else None
    strands = [dict(r) for r in conn.execute(
        "SELECT * FROM strand WHERE compound_revision_id=? ORDER BY id", (root_rev_id,))]
    strand_ids = [s["id"] for s in strands]
    mods, occ = [], []
    if strand_ids:
        q = ",".join("?" for _ in strand_ids)
        mods = [dict(r) for r in conn.execute(
            f"SELECT * FROM mod_annotation WHERE strand_id IN ({q}) ORDER BY id", strand_ids)]
        occ += [dict(r) for r in conn.execute(
            f"SELECT * FROM observation_evidence WHERE entity_type='strand' AND entity_id IN ({q}) ORDER BY id",
            strand_ids)]
    exps = [dict(r) for r in conn.execute(
        "SELECT * FROM experiment WHERE compound_revision_id=? ORDER BY id", (root_rev_id,))]
    exp_ids = [e["id"] for e in exps]
    meas, meas_ids = [], []
    if exp_ids:
        q = ",".join("?" for _ in exp_ids)
        meas = [dict(r) for r in conn.execute(
            f"SELECT * FROM measurement WHERE experiment_id IN ({q}) ORDER BY id", exp_ids)]
        meas_ids = [m["id"] for m in meas]
        if meas_ids:
            qm = ",".join("?" for _ in meas_ids)
            occ += [dict(r) for r in conn.execute(
                f"SELECT * FROM observation_evidence WHERE entity_type='measurement' AND entity_id IN ({qm}) ORDER BY id",
                meas_ids)]
        qe = ",".join("?" for _ in exp_ids)
        occ += [dict(r) for r in conn.execute(
            f"SELECT * FROM observation_evidence WHERE entity_type='experiment' AND entity_id IN ({qe}) ORDER BY id",
            exp_ids)]
    gene_ids = sorted({int(e["gene_id"]) for e in exps if e.get("gene_id") is not None})
    trans_ids = sorted({int(e["transcript_id"]) for e in exps if e.get("transcript_id") is not None})
    genes = [dict(r) for r in conn.execute(
        f"SELECT * FROM gene WHERE id IN ({','.join('?' for _ in gene_ids)}) ORDER BY id", gene_ids)] if gene_ids else []
    transcripts = [dict(r) for r in conn.execute(
        f"SELECT * FROM transcript WHERE id IN ({','.join('?' for _ in trans_ids)}) ORDER BY id", trans_ids)] if trans_ids else []
    entities = {("compound_revision", root_rev_id), ("compound", rev["compound_id"])}
    entities |= {("strand", i) for i in strand_ids}
    entities |= {("experiment", i) for i in exp_ids}
    entities |= {("measurement", i) for i in meas_ids}
    rels = [dict(r) for r in conn.execute("SELECT * FROM relation ORDER BY id")
            if (r["from_type"], r["from_id"]) in entities or (r["to_type"], r["to_id"]) in entities]
    ev_ids: set[int] = set()
    for o in occ:
        if o.get("evidence_id") is not None:
            ev_ids.add(int(o["evidence_id"]))
    for m in mods:
        if m.get("evidence_id"):
            ev_ids.add(int(m["evidence_id"]))
    for r in rels:
        if r.get("evidence_id"):
            ev_ids.add(int(r["evidence_id"]))
    evid = [dict(r) for r in conn.execute(
        f"SELECT * FROM evidence WHERE id IN ({','.join('?' for _ in sorted(ev_ids))}) ORDER BY id",
        sorted(ev_ids))] if ev_ids else []
    src_ids = sorted({int(r["source_version_id"]) for r in evid})
    sources = [dict(r) for r in conn.execute(
        f"SELECT * FROM source_version WHERE id IN ({','.join('?' for _ in src_ids)}) ORDER BY id",
        src_ids)] if src_ids else []
    return {
        "patent_publication": [pub] if pub else [], "compound": comp, "compound_revision": rev,
        "strands": strands, "mod_annotations": mods, "experiments": exps, "measurements": meas,
        "gene": genes, "transcript": transcripts, "relations": rels,
        "observation_evidence": occ, "evidence": evid, "source_version": sources,
    }


def compute_revision_content_hash(store, rev_id: int, *, conn=None) -> str:
    """从当前数据库状态计算修订科研内容哈希；供审核绑定、发布比对与导出校验共用。"""
    from nucleic.db import connect
    if conn is not None:
        bundle = revision_bundle_from_conn(conn, int(rev_id))
    else:
        with connect(store.path) as c:
            bundle = revision_bundle_from_conn(c, int(rev_id))
    return bundle_content_hash(bundle)


def aggregate_content_hash(hashes: list[str]) -> str:
    """多修订发布/训练集的确定性聚合哈希（排序去重前后语义明确：保留重复修订条目）。"""
    return sha256_text(canonical_json({
        "manifest_version": CONTENT_MANIFEST_VERSION,
        "members": sorted(str(h) for h in hashes),
    }))


def latest_approval_event(conn, rev_id: int) -> dict[str, Any] | None:
    """返回该修订最近一条有效审核通过事件（含内容哈希绑定）。"""
    row = conn.execute(
        "SELECT * FROM review_event WHERE entity_type='compound_revision' AND entity_id=? "
        "AND decision='approve' AND TRIM(COALESCE(reviewer,'')) <> '' ORDER BY id DESC LIMIT 1",
        (int(rev_id),)).fetchone()
    return dict(row) if row else None


def verify_approval_content_binding(conn, rev_id: int, current_hash: str) -> tuple[bool, list[str]]:
    """核验最新审核通过事件是否精确绑定当前科研内容版本。"""
    failures: list[str] = []
    ev = latest_approval_event(conn, rev_id)
    if not ev:
        failures.append("review_approval_missing_or_anonymous")
        return False, failures
    bound = str(ev.get("content_hash") or "").strip()
    if not bound:
        failures.append("review_content_binding_missing:legacy_approval_requires_rereview")
    elif bound != current_hash:
        failures.append(f"review_content_hash_mismatch:approved={bound[:16]},current={current_hash[:16]}")
    version = str(ev.get("content_manifest_version") or "").strip()
    if version and version != CONTENT_MANIFEST_VERSION:
        failures.append(f"review_content_manifest_version_mismatch:{version}!={CONTENT_MANIFEST_VERSION}")
    return (not failures), failures


def insert_bound_approval(conn, rev_id: int, *, reviewer: str, reason: str = "",
                          training_admission: str = "pending") -> int:
    """内部一致性入口：在调用方事务内写入绑定当前科研内容哈希的审核通过事件（不绕过证据闸门）。

    仅用于 Store.review() 与测试夹具的显式审核绑定；正式审核路径必须先通过 evaluate_evidence_gate。
    """
    from nucleic.db import insert_row, utc_now
    current_hash = bundle_content_hash(revision_bundle_from_conn(conn, int(rev_id)))
    return insert_row(conn, "review_event", {
        "entity_type": "compound_revision", "entity_id": int(rev_id), "reviewer": reviewer,
        "reviewed_at": utc_now(), "decision": "approve", "reason": reason,
        "content_hash": current_hash, "content_manifest_version": CONTENT_MANIFEST_VERSION,
        "training_admission": training_admission,
    })


def parse_scope_json(value: Any) -> dict[str, Any]:
    parsed = json_load(value, {}) if isinstance(value, str) else value
    return parsed if isinstance(parsed, dict) else {}
