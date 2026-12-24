"""正式审核、发布与训练准入的统一证据准入闸门。

不得仅凭库内 approved 标记或文本哈希一致即认定数据可信：
必须同时核验原件存在且哈希一致、原文证据可重放、关键字段有证据绑定、数据授权有效、
实体关系经确认、无未解决阻塞性 QC，且有明确审核主体与审核事件。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nucleic.db import connect, sha256_bytes, utc_now

# 允许用于 Helix 科研流程的来源授权状态（公开专利文献 / 获准学术用途）
ALLOWED_LICENSES = frozenset({
    "public_patent", "public_domain", "cc_by", "cc_by_sa",
    "non_commercial_academic", "owner_authorized",
})
ALLOWED_ACCESS = frozenset({"local_restricted", "public", "local_access", "local_only"})
CONFIRMED_RELATION_STATUSES = frozenset({"confirmed", "approved"})
UNCONFIRMED_RELATION_STATUSES = frozenset({"candidate", "pending_review", "conflict", "rejected", "insufficient_evidence"})


def source_authorization(src: dict[str, Any]) -> tuple[bool, str]:
    lic = str(src.get("license_status") or "").strip()
    access = str(src.get("access_status") or "").strip()
    if not lic or lic in ("revoked", "prohibited", "unknown", "pending"):
        return False, f"license_not_authorized:{lic or 'empty'}"
    if lic not in ALLOWED_LICENSES:
        return False, f"license_not_in_allowlist:{lic}"
    if access and access not in ALLOWED_ACCESS:
        return False, f"access_not_authorized:{access}"
    return True, "authorized"


def evaluate_evidence_gate(
    store,
    entity_type: str,
    entity_id: int,
    *,
    require_review: bool = True,
    require_relation_confirmation: bool = True,
    replay_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """对一条修订（或其下属实体）的所有正式准入条件做确定性核验。"""
    with connect(store.path) as conn:
        rev_id = store._bundle_root(conn, entity_type, entity_id)
        rev = conn.execute("SELECT * FROM compound_revision WHERE id=?", (rev_id,)).fetchone()
        if not rev:
            return {"ok": False, "rev_id": None, "failures": ["revision_missing"], "checks": {}}
        bundle = store._revision_bundle(conn, rev_id)
        # 实验级证据绑定：补足 bundle 中 experiment 的 observation_evidence
        exp_ids = [e["id"] for e in bundle["experiments"]]
        exp_occ: list[dict[str, Any]] = []
        if exp_ids:
            q = ",".join("?" for _ in exp_ids)
            exp_occ = [dict(r) for r in conn.execute(
                f"SELECT * FROM observation_evidence WHERE entity_type='experiment' AND entity_id IN ({q})", exp_ids)]
        occ = list(bundle["observation_evidence"]) + exp_occ
        ev_by_id = {e["id"]: dict(e) for e in bundle["evidence"]}
        src_by_id = {s["id"]: dict(s) for s in conn.execute("SELECT * FROM source_version")}
        review_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM review_event WHERE entity_type='compound_revision' AND entity_id=? ORDER BY id", (rev_id,))]
        approvals = [r for r in review_rows
                     if r.get("decision") == "approve" and str(r.get("reviewer") or "").strip()]
        rel_rows = [dict(r) for r in bundle["relations"]]

    failures: list[str] = []
    checks: dict[str, Any] = {}

    # 1) 关键字段证据绑定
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

    # 2) 原件存在、哈希一致、来源授权与证据重放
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
            ok, reason = source_authorization(src)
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
    checks["replay"] = all(s == "replayed_ok" for s in replay_statuses) and bool(replay_statuses)
    checks["replay_statuses"] = dict((s, replay_statuses.count(s)) for s in sorted(set(replay_statuses)))
    checks["source_results"] = source_results

    # 3) 关系审核状态：任何未确认关系或缺乏已确认的序列-实验关联均不得正式发布
    bad_rels = [r for r in rel_rows if str(r.get("status")) in UNCONFIRMED_RELATION_STATUSES]
    if bad_rels:
        failures.append(f"unconfirmed_relations:{len(bad_rels)}")
    confirmed_rels = [r for r in rel_rows if str(r.get("status")) in CONFIRMED_RELATION_STATUSES]
    if require_relation_confirmation and (bundle["experiments"] or bundle["strands"]):
        if not confirmed_rels:
            failures.append("relation_confirmation_missing")
    checks["relations"] = {
        "confirmed": len(confirmed_rels),
        "unconfirmed": len(bad_rels),
        "total": len(rel_rows),
    }

    # 4) 未解决的阻塞性 QC
    with connect(store.path) as conn:
        blockers = store._revision_blockers(conn, rev_id)
    if blockers:
        failures.append(f"open_blocker_qc:{blockers}")
    checks["blocker_qc"] = blockers

    # 5) 审核事件与审核主体
    if require_review and not approvals:
        failures.append("review_approval_missing_or_anonymous")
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


def gate_revisions_for_export(store, kind: str) -> tuple[set[int], dict[str, Any]]:
    """导出前批量计算通过证据闸门的 revision 集合，避免逐行重放。"""
    from nucleic.db import connect
    if kind not in ("approved", "training", "published"):
        return set(), {"skipped": 0, "gate": "not_applicable"}
    with connect(store.path) as conn:
        rev_ids = [int(r["id"]) for r in conn.execute(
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
    return passed, {
        "checked": len(rev_ids),
        "passed": len(passed),
        "excluded_by_gate": len(failures),
        "failures": {str(k): v[:4] for k, v in failures.items()},
        "replay_cache_entries": len(cache),
    }
