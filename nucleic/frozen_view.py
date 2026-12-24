"""冻结发布快照只读视图（v0.7.3）：正式发布导出只能从经校验的 release_member 冻结包读取。

不另起一套发布系统：复用 Store.create_release() 冻结的 frozen_json 与 bundle_sha256，
在内存中按同一张表结构重建只读连接，使 published 导出与实时库完全隔离；
同时执行当前来源授权与原件哈希复核，防止「历史快照存在即忽略授权撤回」。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from nucleic.content_hash import CONTENT_MANIFEST_VERSION, EXPORT_RULE_VERSION, canonical_json
from nucleic.db import MIGRATIONS, insert_row, sha256_bytes, sha256_text, utc_now
from nucleic.evidence_gate import source_authorization

FROZEN_VIEW_POLICY_VERSION = "frozen-release-v0.7.3"
# (bundle 字段名, SQLite 表名)
_TABLES_IN_BUNDLE = (
    ("patent_publication", "patent_publication"),
    ("source_version", "source_version"),
    ("evidence", "evidence"),
    ("gene", "gene"),
    ("transcript", "transcript"),
    ("compound", "compound"),
    ("compound_revision", "compound_revision"),
    ("strands", "strand"),
    ("mod_annotations", "mod_annotation"),
    ("experiments", "experiment"),
    ("measurements", "measurement"),
    ("relations", "relation"),
    ("observation_evidence", "observation_evidence"),
)


def _create_memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # 冻结视图是只读分析副本：父修订等外部引用不在本发布快照内，关闭外键避免假阳性，
    # 完整性由冻结包哈希与内容哈希独立保证。
    conn.execute("PRAGMA foreign_keys = OFF")
    for _, sql in MIGRATIONS:
        conn.executescript(sql)
    return conn


def _insert_frozen_rows(conn: sqlite3.Connection, bundle: dict[str, Any],
                        seen_ids: dict[str, set[int]] | None = None) -> None:
    """按主键去重装配多个冻结成员（同专利/同原件的共享行只插入一次）。"""
    seen = seen_ids if seen_ids is not None else {}
    for bundle_key, table in _TABLES_IN_BUNDLE:
        rows = bundle.get(bundle_key) or []
        if isinstance(rows, dict):
            rows = [rows]
        seen.setdefault(table, set())
        for row in rows:
            if not isinstance(row, dict):
                continue
            rid = row.get("id")
            if rid is not None:
                if int(rid) in seen[table]:
                    continue
                seen[table].add(int(rid))
            insert_row(conn, table, row)


def verify_release_for_export(store, release_tag: str, *, require_content_hash: bool = True) -> dict[str, Any]:
    """校验指定发布版本的冻结快照、科研内容哈希、审核绑定、当前授权与原件完整性。"""
    replay = store.replay_release(release_tag)
    rel = replay["release"]
    members = replay["members"]
    anomalies: list[dict[str, Any]] = []
    if not members:
        raise ValueError(f"publish_export_rejected: release {release_tag!r} has no frozen members")
    if not replay["all_checksums_ok"]:
        raise ValueError(f"publish_export_rejected: frozen snapshot checksum corrupted for {release_tag!r}")
    if not replay["all_content_hashes_ok"]:
        raise ValueError(f"publish_export_rejected: frozen scientific content hash mismatch for {release_tag!r}")
    if not rel.get("content_hash"):
        raise ValueError(
            f"publish_export_rejected: legacy release {release_tag!r} lacks content_hash; "
            "re-review and create a new release (historical data preserved)")
    if str(rel.get("content_hash")) != __import__("nucleic.content_hash", fromlist=["aggregate_content_hash"]).aggregate_content_hash(
            [m["content_hash"] or "" for m in members]):
        raise ValueError(f"publish_export_rejected: release aggregate content hash mismatch for {release_tag!r}")

    from nucleic.content_hash import latest_approval_event
    with __import__("nucleic.db", fromlist=["connect"]).connect(store.path) as live:
        for m in members:
            frozen = m["frozen"]
            fhash = str(frozen.get("content_hash") or "")
            if require_content_hash and not fhash:
                raise ValueError(
                    f"publish_export_rejected: member {m['entity_type']}#{m['entity_id']} of {release_tag!r} "
                    "lacks content_hash; legacy release requires re-review")
            if str(frozen.get("content_manifest_version") or "") not in ("", CONTENT_MANIFEST_VERSION):
                raise ValueError(f"publish_export_rejected: unsupported content manifest version in {release_tag!r}")
            bundle = frozen.get("bundle") or {}
            # 当前授权撤回与原件哈希/存在性复核：历史快照不豁免当前授权
            for src in bundle.get("source_version") or []:
                ok, reason = source_authorization(src, conn=live)
                if not ok:
                    raise ValueError(
                        f"publish_export_rejected: authorization revoked for {release_tag!r}: {reason}")
                path = Path(src.get("path_ref") or "") if src.get("path_ref") else None
                if path is None or not path.exists():
                    raise ValueError(f"publish_export_rejected: original missing for {release_tag!r}: {src.get('path_ref')}")
                if sha256_bytes(path.read_bytes()) != src.get("sha256"):
                    raise ValueError(f"publish_export_rejected: original hash mismatch for {release_tag!r}")
            rev_id = int(frozen.get("root_revision_id") or m["entity_id"])
            latest = latest_approval_event(live, rev_id)
            if latest:
                if str(latest.get("content_hash") or "") != fhash:
                    anomalies.append({
                        "type": "approval_binding_diverged_from_frozen_release",
                        "rev_id": rev_id, "release_tag": release_tag,
                        "frozen_content_hash": fhash,
                        "current_approved_content_hash": latest.get("content_hash"),
                    })
                else:
                    live_rev = live.execute("SELECT status FROM compound_revision WHERE id=?", (rev_id,)).fetchone()
                    if live_rev and live_rev["status"] not in ("approved", "published"):
                        anomalies.append({
                            "type": "live_revision_status_changed_after_release",
                            "rev_id": rev_id, "release_tag": release_tag,
                            "live_status": live_rev["status"],
                        })
            # 检测实时库科研内容是否相对冻结快照发生漂移（只读报告，不污染冻结导出）
            from nucleic.content_hash import bundle_content_hash, revision_bundle_from_conn
            live_row = live.execute("SELECT 1 FROM compound_revision WHERE id=?", (rev_id,)).fetchone()
            if live_row:
                live_hash = bundle_content_hash(revision_bundle_from_conn(live, rev_id))
                if live_hash != fhash:
                    anomalies.append({
                        "type": "live_scientific_content_diverged_from_frozen_release",
                        "rev_id": rev_id, "release_tag": release_tag,
                        "frozen_content_hash": fhash, "live_content_hash": live_hash,
                        "action": "按冻结快照导出原发布数据；实时漂移已记录，需重新审核后发布新版本",
                    })
    return {
        "release_tag": release_tag,
        "release_id": int(rel["id"]),
        "release_content_hash": str(rel["content_hash"]),
        "member_content_hashes": [m["content_hash"] for m in members],
        "anomalies": anomalies,
        "policy_version": FROZEN_VIEW_POLICY_VERSION,
        "export_rule_version": EXPORT_RULE_VERSION,
    }


def open_frozen_connection(store, release_tag: str, *, require_content_hash: bool = True):
    """返回 (只读内存连接, 校验元数据)；调用方负责在使用后 close()。"""
    meta = verify_release_for_export(store, release_tag, require_content_hash=require_content_hash)
    replay = store.replay_release(release_tag)
    conn = _create_memory_db()
    try:
        seen_ids: dict[str, set[int]] = {}
        for m in replay["members"]:
            _insert_frozen_rows(conn, m["frozen"].get("bundle") or {}, seen_ids)
        # 在内存快照中重算内容哈希，确保装配过程未改变科研内容
        from nucleic.content_hash import bundle_content_hash, revision_bundle_from_conn
        for m in replay["members"]:
            rev_id = int(m["frozen"].get("root_revision_id") or m["entity_id"])
            if conn.execute("SELECT 1 FROM compound_revision WHERE id=?", (rev_id,)).fetchone():
                rebuilt = bundle_content_hash(revision_bundle_from_conn(conn, rev_id))
                if rebuilt != m["content_hash"]:
                    raise ValueError(f"publish_export_rejected: frozen rebuild hash mismatch for {release_tag!r} rev#{rev_id}")
    except Exception:
        conn.close()
        raise
    return conn, meta


def register_training_dataset(store, *, dataset_tag: str, release_tag: str | None,
                              member_hashes: list[str], export_rule_version: str,
                              row_count: int, file_sha256: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """登记训练集版本清单：绑定来源发布版本、内容哈希、导出规则版本、记录数与行级摘要。"""
    from nucleic.content_hash import aggregate_content_hash, canonical_json
    from nucleic.db import connect
    content_hash = aggregate_content_hash(member_hashes)
    row_digests = [sha256_text(canonical_json(r)) for r in rows]
    manifest = {
        "dataset_tag": dataset_tag,
        "release_tag": release_tag,
        "content_hash": content_hash,
        "export_rule_version": export_rule_version,
        "row_count": row_count,
        "row_sha256_list": row_digests,
        "rows_sha256": sha256_text(canonical_json(row_digests)),
    }
    with connect(store.path) as conn:
        existing = conn.execute("SELECT * FROM training_dataset WHERE dataset_tag=?",
                                (dataset_tag,)).fetchone()
        if existing:
            if (existing["content_hash"] != content_hash or existing["file_sha256"] != file_sha256
                    or existing["row_count"] != row_count or existing["release_tag"] != release_tag):
                raise ValueError(f"training_dataset_tag_collision:{dataset_tag}: different content for same tag")
            return json.loads(existing["manifest_json"])
        insert_row(conn, "training_dataset", {
            "dataset_tag": dataset_tag, "release_tag": release_tag,
            "content_hash": content_hash, "export_rule_version": export_rule_version,
            "row_count": row_count, "file_sha256": file_sha256,
            "manifest_json": json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            "created_at": utc_now(),
        })
    return manifest
