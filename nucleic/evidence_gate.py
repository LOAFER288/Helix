"""正式审核、发布与训练准入的统一证据准入闸门（v0.7.2 强化字段绑定与实体归属）。

不得仅凭库内 approved 标记、实体具有任意证据或证据可重放即认定数据可信：
必须同时核验原件存在且哈希一致、原文证据可重放、关键字段有明确 field_path 证据绑定且证据内容
支持对应字段值（测量精确到表格列单元格与列头化合物标识）、证据来源专利与化合物专利一致、
化合物/链/实验归属一致、必要关系（compound_seqid、duplex_pair、compound_measurement）已确认且
绑定同专利证据、数据授权有效、无未解决阻塞性 QC，且有明确审核主体与审核事件。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nucleic.association_guard import (verify_experiment_ownership_and_evidence,
                                       verify_strand_ownership_and_evidence)
from nucleic.db import connect, json_load, sha256_bytes, utc_now

# 允许用于 Helix 科研流程的来源授权状态（公开专利文献 / 获准学术用途）
ALLOWED_LICENSES = frozenset({
    "public_patent", "public_domain", "cc_by", "cc_by_sa",
    "non_commercial_academic", "owner_authorized",
})
ALLOWED_ACCESS = frozenset({"local_restricted", "public", "local_access", "local_only"})
CONFIRMED_RELATION_STATUSES = frozenset({"confirmed", "approved"})
UNCONFIRMED_RELATION_STATUSES = frozenset({"candidate", "pending_review", "conflict", "rejected", "insufficient_evidence"})


def _check_source_authorization(src: dict[str, Any], store) -> tuple[bool, str]:
    with connect(store.path) as auth_conn:
        return source_authorization(src, conn=auth_conn)


def source_revoked(conn, source_version_id: Any) -> bool:
    if source_version_id is None:
        return False
    return conn.execute("SELECT 1 FROM source_revocation WHERE source_version_id=?",
                        (int(source_version_id),)).fetchone() is not None


def revoke_source_authorization(store, *, source_version_id: int, reason: str,
                                revoked_by: str) -> int:
    """正式登记来源授权撤回（source_version 不可变，撤回以审计事件追加，不修改历史原件）。"""
    from nucleic.db import insert_row, utc_now
    if not str(reason or "").strip() or not str(revoked_by or "").strip():
        raise ValueError("revoke_source_authorization requires reason and revoked_by")
    with connect(store.path) as conn:
        return insert_row(conn, "source_revocation", {
            "source_version_id": int(source_version_id), "reason": reason,
            "revoked_by": revoked_by, "revoked_at": utc_now(),
        })


def source_authorization(src: dict[str, Any], *, conn=None) -> tuple[bool, str]:
    lic = str(src.get("license_status") or "").strip()
    access = str(src.get("access_status") or "").strip()
    if conn is not None and source_revoked(conn, src.get("id")):
        return False, "license_revoked_by_audit_event"
    if not lic or lic in ("revoked", "prohibited", "unknown", "pending"):
        return False, f"license_not_authorized:{lic or 'empty'}"
    if lic not in ALLOWED_LICENSES:
        return False, f"license_not_in_allowlist:{lic}"
    if access and access not in ALLOWED_ACCESS:
        return False, f"access_not_authorized:{access}"
    return True, "authorized"


def _rel_endpoints(rel: dict[str, Any]) -> tuple[tuple[str, int], tuple[str, int]]:
    return (str(rel.get("from_type")), int(rel.get("from_id"))), (str(rel.get("to_type")), int(rel.get("to_id")))


def _use_conn(existing, path):
    """允许调用方传入同一事务连接；否则按需打开只读连接。"""
    from contextlib import contextmanager
    @contextmanager
    def _ctx():
        if existing is not None:
            yield existing
        else:
            with connect(path) as c:
                yield c
    return _ctx()


def evaluate_evidence_gate(
    store,
    entity_type: str,
    entity_id: int,
    *,
    require_review: bool = True,
    require_relation_confirmation: bool = True,
    replay_cache: dict[str, dict[str, Any]] | None = None,
    conn=None,
) -> dict[str, Any]:
    """对一条修订（或其下属实体）的所有正式准入条件做确定性核验（含审核内容哈希绑定）。"""
    with _use_conn(conn, store.path) as active_conn:
        rev_id = store._bundle_root(active_conn, entity_type, entity_id)
        rev = active_conn.execute("SELECT * FROM compound_revision WHERE id=?", (rev_id,)).fetchone()
        if not rev:
            return {"ok": False, "rev_id": None, "failures": ["revision_missing"], "checks": {}}
        bundle = store._revision_bundle(active_conn, rev_id)
        comp = bundle.get("compound") or {}
        exp_ids = [int(e["id"]) for e in bundle["experiments"]]
        exp_occ: list[dict[str, Any]] = []
        if exp_ids:
            q = ",".join("?" for _ in exp_ids)
            exp_occ = [dict(r) for r in active_conn.execute(
                f"SELECT * FROM observation_evidence WHERE entity_type='experiment' AND entity_id IN ({q})", exp_ids)]
        occ = list(bundle["observation_evidence"]) + exp_occ
        # 关系与修饰注释引用的证据、以及所有 OE 证据全部纳入授权/原件/重放核验，避免关系证据成为盲区
        extra_ev_ids = {int(o["evidence_id"]) for o in occ if o.get("evidence_id") is not None}
        for r in bundle["relations"]:
            if r.get("evidence_id") is not None:
                extra_ev_ids.add(int(r["evidence_id"]))
        for m in bundle.get("mod_annotations") or []:
            if m.get("evidence_id") is not None:
                extra_ev_ids.add(int(m["evidence_id"]))
        ev_by_id: dict[int, dict[str, Any]] = {}
        if extra_ev_ids:
            qe = ",".join("?" for _ in extra_ev_ids)
            ev_by_id = {int(r["id"]): dict(r) for r in active_conn.execute(
                f"SELECT * FROM evidence WHERE id IN ({qe})", sorted(extra_ev_ids))}
        src_by_id = {int(s["id"]): dict(s) for s in active_conn.execute("SELECT * FROM source_version")}
        review_rows = [dict(r) for r in active_conn.execute(
            "SELECT * FROM review_event WHERE entity_type='compound_revision' AND entity_id=? ORDER BY id", (rev_id,))]
        approvals = [r for r in review_rows
                     if r.get("decision") == "approve" and str(r.get("reviewer") or "").strip()]
        # 只把端点落在本修订实体集合内的关系作为本修订关系；外部关系指向本修订实体时记录越界关联
        rel_rows = [dict(r) for r in bundle["relations"]]
        blockers = store._revision_blockers(active_conn, rev_id)
        # 预加载每个关系对应证据的来源专利
        rel_ev_rows = [dict(r) for r in active_conn.execute("""
            SELECT r.id AS rel_id, r.relation_type, r.status, e.id AS ev_id, s.publication_id AS src_pub_id
            FROM relation r LEFT JOIN evidence e ON e.id=r.evidence_id
            LEFT JOIN source_version s ON s.id=e.source_version_id
        """)]

    failures: list[str] = []
    checks: dict[str, Any] = {}
    rel_ev_pub = {int(r["rel_id"]): r["src_pub_id"] for r in rel_ev_rows}

    # 0) 实体归属、字段级证据绑定与证据内容支撑（防无关可重放证据顶替、跨化合物/跨专利串行）
    if not comp or not comp.get("id"):
        failures.append("compound_missing_for_revision")
        checks["entity_ownership_and_field_binding"] = False
    else:
        ownership_errors: list[str] = []
        with _use_conn(None, store.path) as ro_conn:
            for s in bundle["strands"]:
                _, err_s = verify_strand_ownership_and_evidence(
                    ro_conn, s, comp=comp, strict_field_paths=True)
                ownership_errors.extend(err_s)
            for e in bundle["experiments"]:
                _, err_e = verify_experiment_ownership_and_evidence(
                    ro_conn, e, comp=comp, strict_field_paths=True)
                ownership_errors.extend(err_e)
            # 实验/测量状态不得为 rejected/conflict
            bad_child = [f"experiment#{e['id']}:{e.get('status')}" for e in bundle["experiments"]
                         if str(e.get("status")) in ("rejected", "conflict", "insufficient_evidence")]
            bad_child += [f"measurement#{m['id']}:{m.get('status')}" for m in bundle["measurements"]
                          if str(m.get("status")) in ("rejected", "conflict", "insufficient_evidence")]
            if bad_child:
                ownership_errors.append("child_entity_rejected_or_conflict:" + ",".join(bad_child[:5]))
        if ownership_errors:
            failures.extend(ownership_errors)
            checks["entity_ownership_and_field_binding"] = False
            checks["entity_ownership_failures"] = ownership_errors
        else:
            checks["entity_ownership_and_field_binding"] = True

    # 1) 关键字段证据绑定（兼容原有字段统计，保留明确检查键）
    bound = {(o["entity_type"], o["entity_id"]) for o in occ}
    missing_links: list[str] = []
    for s in bundle["strands"]:
        if ("strand", s["id"]) not in bound:
            missing_links.append(f"strand#{s['id']}")
    for e in bundle["experiments"]:
        if ("experiment", e["id"]) not in bound:
            missing_links.append(f"experiment#{e['id']}")
    for m in bundle["measurements"]:
        if ("measurement", m["id"]) not in bound:
            missing_links.append(f"measurement#{m['id']}")
    if missing_links:
        failures.append("missing_field_evidence:" + ",".join(missing_links[:6]))
        checks["field_evidence"] = False
    else:
        checks["field_evidence"] = True

    # 2) 原件存在、哈希一致、来源授权、来源专利一致与证据重放
    source_results: list[dict[str, Any]] = []
    replay_statuses: list[str] = []
    seen_ev: set[str] = set()
    cache = replay_cache if replay_cache is not None else {}
    for o in occ:
        ev = ev_by_id.get(o["evidence_id"])
        if not ev:
            failures.append(f"evidence_row_missing:{o['evidence_id']}")
            checks["replay"] = False
            continue
        key = ev["evidence_key"]
        src = src_by_id.get(ev["source_version_id"])
        if src:
            if src.get("publication_id") is not None and comp.get("publication_id") is not None \
                    and int(src["publication_id"]) != int(comp["publication_id"]):
                failures.append(f"cross_patent_evidence_source:{key}:src_pub={src['publication_id']},comp_pub={comp['publication_id']}")
            ok, reason = _check_source_authorization(src, store)
            if not ok:
                failures.append(f"source_authorization:{key}:{reason}")
                checks["authorization"] = False
            else:
                checks.setdefault("authorization", True)
            path = Path(src.get("path_ref") or "") if src.get("path_ref") else None
            if path is None or not path.exists():
                failures.append(f"original_missing:{key}")
                checks["original_integrity"] = False
            elif sha256_bytes(path.read_bytes()) != src.get("sha256"):
                failures.append(f"original_hash_mismatch:{key}")
                checks["original_integrity"] = False
            else:
                checks.setdefault("original_integrity", True)
        else:
            failures.append(f"source_version_missing:{key}")
            checks["authorization"] = False
            checks["original_integrity"] = False
        if key in seen_ev:
            continue
        seen_ev.add(key)
        if key not in cache:
            cache[key] = store.replay_evidence(key, verify_original=True)
        rep = cache[key]
        status = str(rep.get("status"))
        replay_statuses.append(status)
        if status != "replayed_ok":
            failures.append(f"evidence_replay:{key}:{status}")

    # 2b) 所有 relation / mod_annotation 证据也须存在、同专利、授权且可重放
    occ_ev_ids = {int(o["evidence_id"]) for o in occ if o.get("evidence_id") is not None}
    extra_checked_keys: set[str] = set()
    for eid, ev in sorted(ev_by_id.items()):
        if eid in occ_ev_ids or not ev:
            continue
        key = ev["evidence_key"]
        if key in extra_checked_keys:
            continue
        extra_checked_keys.add(key)
        src = src_by_id.get(ev["source_version_id"])
        if src:
            if src.get("publication_id") is not None and comp.get("publication_id") is not None \
                    and int(src["publication_id"]) != int(comp["publication_id"]):
                failures.append(f"cross_patent_relation_evidence:{key}:src_pub={src['publication_id']},comp_pub={comp['publication_id']}")
            ok, reason = _check_source_authorization(src, store)
            if not ok:
                failures.append(f"source_authorization:{key}:{reason}")
        if key not in cache:
            cache[key] = store.replay_evidence(key, verify_original=True)
        rep = cache[key]
        if str(rep.get("status")) != "replayed_ok":
            failures.append(f"relation_evidence_replay:{key}:{rep.get('status')}")

    checks["replay"] = all(s == "replayed_ok" for s in replay_statuses) and (
        bool(replay_statuses) or (not occ and not extra_checked_keys and not bundle["strands"] and not bundle["measurements"]))
    if not checks["replay"] and not replay_statuses and (bundle["strands"] or bundle["measurements"]):
        failures.append("no_replayable_observation_evidence")
    checks["replay_statuses"] = dict((s, replay_statuses.count(s)) for s in sorted(set(replay_statuses)))
    checks["source_results"] = source_results

    # 3) 必要关系齐全、端点属于本修订、已确认且绑定同专利证据
    entities = {("compound_revision", rev_id)}
    entities |= {("strand", int(s["id"])) for s in bundle["strands"]}
    entities |= {("experiment", int(e["id"])) for e in bundle["experiments"]}
    entities |= {("measurement", int(m["id"])) for m in bundle["measurements"]}

    bundle_rel_rows = []
    external_touching: list[dict[str, Any]] = []
    for r in rel_rows:
        a, b = _rel_endpoints(r)
        if a in entities and b in entities:
            bundle_rel_rows.append(r)
        elif a in entities or b in entities:
            # 端点一端在本修订、另一端在外部其他修订实体：可能是跨修订串线，记入未确认/外部关系审查
            if str(r.get("status")) in CONFIRMED_RELATION_STATUSES and r.get("relation_type") in (
                    "duplex_pair", "compound_measurement", "compound_seqid"):
                external_touching.append(r)

    bad_rels = [r for r in bundle_rel_rows if str(r.get("status")) in UNCONFIRMED_RELATION_STATUSES]
    if bad_rels:
        failures.append(f"unconfirmed_relations:{len(bad_rels)}")
    confirmed_rels = [r for r in bundle_rel_rows if str(r.get("status")) in CONFIRMED_RELATION_STATUSES]
    if external_touching:
        failures.append(f"cross_revision_relation_endpoints:{len(external_touching)}")

    rel_missing: list[str] = []
    anti_ids = {int(s["id"]) for s in bundle["strands"] if str(s.get("role")) == "antisense"}
    sense_ids = {int(s["id"]) for s in bundle["strands"] if str(s.get("role")) == "sense"}

    def _has_conf_rel(rtype: str, pairs: set[tuple[tuple[str, int], tuple[str, int]]]) -> bool:
        for r in confirmed_rels:
            if r.get("relation_type") != rtype or r.get("evidence_id") is None:
                continue
            a, b = _rel_endpoints(r)
            if (a, b) in pairs:
                return True
        return False

    for s in bundle["strands"]:
        sid = int(s["id"])
        pairs = {(("compound_revision", rev_id), ("strand", sid)), (("strand", sid), ("compound_revision", rev_id))}
        if not _has_conf_rel("compound_seqid", pairs):
            rel_missing.append(f"compound_seqid:strand#{sid}")

    if anti_ids and sense_ids and not _has_conf_rel("duplex_pair", {
            (("strand", a), ("strand", b)) for a in anti_ids for b in sense_ids}):
        rel_missing.append("duplex_pair:sense_antisense_pair_missing")

    if bundle["experiments"]:
        for e in bundle["experiments"]:
            eid = int(e["id"])
            strand_ids = anti_ids or {int(s["id"]) for s in bundle["strands"]}
            pairs = {(("strand", sid), ("experiment", eid)) for sid in strand_ids} | {
                (("experiment", eid), ("strand", sid)) for sid in strand_ids}
            if not _has_conf_rel("compound_measurement", pairs):
                rel_missing.append(f"compound_measurement:experiment#{eid}")

    # 必需关系 evidence_id 非空且证据来源专利一致
    for r in confirmed_rels:
        if r.get("relation_type") in ("compound_seqid", "duplex_pair", "compound_measurement"):
            if r.get("evidence_id") is None:
                failures.append(f"confirmed_relation_without_evidence:{r.get('relation_type')}#{r['id']}")
            else:
                r_pub = rel_ev_pub.get(int(r["id"]))
                if r_pub is not None and comp.get("publication_id") is not None and int(r_pub) != int(comp["publication_id"]):
                    failures.append(f"cross_patent_relation_linkage:relation#{r['id']},src_pub={r_pub}")

    if rel_missing:
        failures.append("required_relation_missing:" + ",".join(rel_missing[:8]))

    if require_relation_confirmation and (bundle["experiments"] or bundle["strands"]):
        if not confirmed_rels:
            failures.append("relation_confirmation_missing")
    checks["relations"] = {
        "confirmed": len(confirmed_rels),
        "unconfirmed": len(bad_rels),
        "total_bundle_endpoints": len(bundle_rel_rows),
        "missing_required": rel_missing,
        "cross_revision_endpoints": len(external_touching),
    }

    # 4) 未解决的阻塞性 QC
    if blockers:
        failures.append(f"open_blocker_qc:{blockers}")
    checks["blocker_qc"] = blockers

    # 5) 审核事件与审核主体 + 审核确定的科研内容版本哈希绑定
    if require_review:
        from nucleic.content_hash import (bundle_content_hash,
                                          verify_approval_content_binding)
        with _use_conn(None, store.path) as c5:
            current_hash = bundle_content_hash(store._revision_bundle(c5, rev_id))
            ok_bind, bind_failures = verify_approval_content_binding(c5, rev_id, current_hash)
        failures.extend(bind_failures)
        checks["content_hash"] = current_hash
        checks["review_content_binding"] = ok_bind
    else:
        checks["review_content_binding"] = None
    checks["approval_events"] = len(approvals)
    checks["reviewers"] = sorted({str(r["reviewer"]) for r in approvals})

    return {
        "ok": not failures,
        "rev_id": rev_id,
        "status": str(rev["status"]),
        "failures": sorted(set(failures)),
        "checks": checks,
        "evaluated_at": utc_now(),
    }


def gate_revisions_for_export(store, kind: str, *, conn=None) -> tuple[set[int], dict[str, Any]]:
    """导出前批量计算通过证据闸门的 revision 集合，避免逐行重放；返回排除明细供导出报告与网页展示。

    审核绑定校验在 require_review=True 下强制执行：未重新审核的科研内容变化不得进入 approved/training。
    """
    if kind not in ("approved", "training", "published"):
        return set(), {"skipped": 0, "gate": "not_applicable", "checked": 0, "passed": 0, "excluded_by_gate": 0, "failures": {}}
    with _use_conn(conn, store.path) as c:
        rev_ids = [int(r["id"]) for r in c.execute(
            "SELECT id FROM compound_revision WHERE status IN ('approved','published')")]
    cache: dict[str, dict[str, Any]] = {}
    passed: set[int] = set()
    failures: dict[int, list[str]] = {}
    for rid in rev_ids:
        res = evaluate_evidence_gate(store, "compound_revision", rid, replay_cache=cache)
        if res["ok"]:
            passed.add(rid)
        else:
            failures[rid] = res["failures"]
    from nucleic.content_hash import bundle_content_hash
    content_hashes = []
    with _use_conn(None, store.path) as c:
        for rid in sorted(passed):
            content_hashes.append({"rev_id": rid,
                                   "content_hash": bundle_content_hash(store._revision_bundle(c, rid))})
    return passed, {
        "checked": len(rev_ids),
        "passed": len(passed),
        "passed_revision_ids": sorted(passed),
        "content_hashes": content_hashes,
        "excluded_by_gate": len(failures),
        "failures": {str(k): v for k, v in failures.items()},
        "replay_cache_entries": len(cache),
    }
