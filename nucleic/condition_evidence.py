"""实验条件字段级证据与适用范围核验（v0.7.3）。

解决「实验条件证据只绑表 4 行文本、无法支撑 HeLa/100nM/48h」的问题：
- 条件、靶基因与测量值分开绑定具体字段级证据；
- 证据须落在同一实施例/实验组适用范围（scope_json），不采用整页宽松关键词匹配；
- 同篇专利其他实验（如实施例 4 的 100nM 成套 siRNA 或 [0140] 的 SOD1/MYC 实验）不得被复用；
- 原文提供但未能可靠定位的条件保持缺失并提示人工审核，不编造值。
"""

from __future__ import annotations

import re
from typing import Any

from nucleic.content_hash import parse_scope_json
from nucleic.db import json_dump, utc_now

CONDITION_EVIDENCE_POLICY_VERSION = "cond-evidence-v0.7.3"
CONDITION_FIELDS = ("cell_line_raw", "concentration_raw", "time_raw", "target_gene")
EMBODIMENT_RE = re.compile(r"实施例\s*([0-9一二三四五六七八九十]+)")
PARAGRAPH_RE = re.compile(r"\[(\d{4})\]")


def paragraph_markers(text: str | None) -> list[str]:
    return [f"[{m}]" for m in PARAGRAPH_RE.findall(str(text or ""))]


def embodiment_labels(text: str | None) -> list[str]:
    return [f"实施例{m}" for m in EMBODIMENT_RE.findall(str(text or ""))]


def build_scope(evidence_rows: list[dict[str, Any]], *, applies_to: str,
                inheritance_basis: str) -> dict[str, Any]:
    """由同组段落证据生成确定性适用范围清单（只保留段落标记与实施例编号，不含页面噪声）。"""
    paragraphs: list[str] = []
    embodiments: list[str] = []
    for e in evidence_rows:
        for p in paragraph_markers(e.get("raw_text")):
            if p not in paragraphs:
                paragraphs.append(p)
        for b in embodiment_labels(e.get("raw_text")):
            if b not in embodiments:
                embodiments.append(b)
    return {
        "policy_version": CONDITION_EVIDENCE_POLICY_VERSION,
        "scope_type": "embodiment_paragraph_group",
        "embodiments": sorted(embodiments),
        "paragraphs": sorted(paragraphs),
        "applies_to": applies_to,
        "inheritance_basis": inheritance_basis,
    }


def _compact(s: Any) -> str:
    return re.sub(r"\s+", "", str(s or "")).lower()


def field_value_supported(field: str, value: Any, raw_text: str | None) -> bool:
    """字段级原文支撑核对：区分原文与标准化值，不把整页宽松关键词当成字段证据。"""
    val = str(value or "").strip()
    if not val or not raw_text:
        return False
    raw = str(raw_text)
    compact_raw = _compact(raw)
    compact_val = _compact(val)
    if compact_val and compact_val in compact_raw:
        return True
    if field == "concentration_raw":
        m = re.match(r"^(\d+(?:\.\d+)?)\s*(nM|uM|μM|mM|ng/μL|mg/mL|%)$", val, re.I)
        if m:
            num, unit = m.group(1), m.group(2)
            unit_alt = {"μM": "uM", "uM": "μM"}.get(unit, unit)
            return bool(re.search(rf"{re.escape(num)}\s*(?:{re.escape(unit)}|{re.escape(unit_alt)})",
                                  raw, re.I))
    if field == "time_raw":
        m = re.match(r"^(\d+(?:\.\d+)?)\s*(h|hr|hour|min|d|day)$", val, re.I)
        if m:
            return re.search(rf"{re.escape(m.group(1))}\s*(?:h|hr|hours?|min|d|days?)",
                             raw, re.I) is not None
    if field == "cell_line_raw":
        return val.upper() in raw.upper()
    if field == "target_gene":
        return val.upper() in raw.upper()
    return False


def _field_candidates(conn, exp: dict[str, Any], field: str, value: Any) -> list[dict[str, Any]]:
    if not str(value or "").strip():
        return []
    rows = [dict(r) for r in conn.execute("""
        SELECT oe.id AS oe_id, oe.field_path, oe.scope_json, e.*
        FROM observation_evidence oe JOIN evidence e ON e.id=oe.evidence_id
        WHERE oe.entity_type='experiment' AND oe.entity_id=?
        ORDER BY oe.id""", (int(exp["id"]),))]
    return [r for r in rows
            if r.get("field_path") in (field, "experiment_conditions", "context", "target_gene")
            and field_value_supported(field, value, r.get("raw_text"))]


def verify_condition_field_bindings(conn, exp: dict[str, Any], *, comp: dict[str, Any],
                                    strict: bool = False) -> list[str]:
    """核验实验条件/靶基因字段级证据与适用范围；拒绝跨实验条件复用。"""
    errors: list[str] = []
    if not strict:
        return errors
    # 测量证据适用范围（若显式登记 scope_json），作为同组条件继承的锚点
    meas_scopes: list[dict[str, Any]] = []
    meas_rows = [dict(r) for r in conn.execute(
        "SELECT * FROM measurement WHERE experiment_id=?", (int(exp["id"]),))]
    for m in meas_rows:
        oes = [dict(r) for r in conn.execute(
            "SELECT scope_json FROM observation_evidence "
            "WHERE entity_type='measurement' AND entity_id=?", (int(m["id"]),))]
        for o in oes:
            sc = parse_scope_json(o.get("scope_json"))
            if sc:
                meas_scopes.append(sc)
    for field in CONDITION_FIELDS:
        value = exp.get(field)
        if not str(value or "").strip():
            continue  # 条件缺失保持缺失，由人工审核补齐，不在此造假
        cands = _field_candidates(conn, exp, field, value)
        if not cands:
            errors.append(f"condition_field_evidence_missing:{field}:{value}")
            continue
        # 若已登记范围，条件证据必须与测量证据同属一个实施例/实验组或指向同一表格
        for c in cands:
            sc = parse_scope_json(c.get("scope_json"))
            if not sc or not meas_scopes:
                continue
            c_emb = set(sc.get("embodiments") or [])
            c_paras = set(sc.get("paragraphs") or [])
            c_applies = str(sc.get("applies_to") or "")
            ok = False
            for ms in meas_scopes:
                m_emb = set(ms.get("embodiments") or [])
                m_paras = set(ms.get("paragraphs") or [])
                m_applies = str(ms.get("applies_to") or "")
                if (c_emb and m_emb and (c_emb & m_emb)) or (c_paras and m_paras and (c_paras & m_paras)):
                    ok = True
                if c_applies and m_applies and c_applies == m_applies:
                    ok = True
            if not ok:
                errors.append(f"condition_evidence_from_other_experiment_scope:{field}:{sc.get('embodiments')}")
    return sorted(set(errors))


def bind_condition_evidence(store, *, experiment_id: int,
                            condition_evidence_keys: dict[str, str],
                            scope: dict[str, Any] | None = None,
                            measurement_scope: dict[str, Any] | None = None) -> dict[str, Any]:
    """把段落级原文证据按字段绑定到实验条件，并写入适用范围（不改写原始科研值）。"""
    from nucleic.db import connect, insert_row
    bound: dict[str, str] = {}
    with connect(store.path) as conn:
        exp = conn.execute("SELECT * FROM experiment WHERE id=?", (int(experiment_id),)).fetchone()
        if not exp:
            raise KeyError(f"experiment#{experiment_id} not found")
        exp = dict(exp)
        for field, key in condition_evidence_keys.items():
            if field not in CONDITION_FIELDS:
                raise ValueError(f"unsupported condition field: {field}")
            ev = conn.execute("SELECT * FROM evidence WHERE evidence_key=?", (key,)).fetchone()
            if not ev:
                raise KeyError(f"evidence_key not found: {key}")
            ev = dict(ev)
            value = exp.get(field)
            if not field_value_supported(field, value, ev.get("raw_text")):
                raise ValueError(f"evidence {key} does not support {field}={value!r}")
            row_scope = scope or build_scope([ev], applies_to=str(exp.get("source_experiment_id") or ""),
                                             inheritance_basis="same_embodiment_group_paragraph")
            existing = conn.execute(
                "SELECT id FROM observation_evidence WHERE evidence_id=? AND entity_type='experiment' "
                "AND entity_id=? AND field_path=? AND role='supports'",
                (ev["id"], int(experiment_id), field)).fetchone()
            if existing:
                conn.execute("UPDATE observation_evidence SET scope_json=? WHERE id=?",
                             (json_dump(row_scope), int(existing["id"])))
            else:
                insert_row(conn, "observation_evidence", {
                    "evidence_id": ev["id"], "entity_type": "experiment", "entity_id": int(experiment_id),
                    "field_path": field, "role": "supports", "scope_json": json_dump(row_scope),
                })
            bound[field] = key
        if measurement_scope:
            for m in conn.execute("SELECT id FROM measurement WHERE experiment_id=?", (int(experiment_id),)):
                conn.execute(
                    "UPDATE observation_evidence SET scope_json=? WHERE entity_type='measurement' "
                    "AND entity_id=? AND (scope_json IS NULL OR scope_json='')",
                    (json_dump(measurement_scope), int(m["id"])))
    return {"experiment_id": int(experiment_id), "bound": bound,
            "scope": scope, "measurement_scope": measurement_scope,
            "policy_version": CONDITION_EVIDENCE_POLICY_VERSION, "bound_at": utc_now()}
