"""BR-5 模型辅助提取接口（默认离线 Mock，零付费调用；候选与正式数据严格隔离）。

设计原则：
1. 复用 v0.7.3 `semantic_extract_interface` 的预算、外发授权、持久化缓存与证据绑定校验；
2. 默认使用确定性离线 Mock 适配器，`model_verified=False`、`network_requests=0`；
3. 真实模型适配器必须显式给出 `egress_authorized=True` 与 `cost_cap_cny>0` 才会发起请求；
4. 模型输出只标记为 L2 辅助候选，禁止写入 confirmed 关系、禁止绕过内容哈希与审核闸门；
5. 任何字段无法在对应原文证据窗口中逐字定位即拒绝（L3）。
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

from nucleic.documents import (SEMANTIC_SCHEMA, OpenAICompatibleSemanticAdapter,
                               semantic_extract_interface, validate_semantic_output)

BR_MODEL_ASSIST_VERSION = "br-model-assist-v0.8.0"

UNCERTAINTY_GRADES = {
    "L0_deterministic_confirmed": "经 v0.7.3 证据闸门与审核发布确认的正式记录",
    "L1_auxiliary_ocr_or_html": "出版方描述文本层或整页 OCR 恢复的辅助候选，需人工核对原件",
    "L2_model_assisted_candidate": "模型辅助候选，逐字证据绑定通过但未获人工确认，禁止进入正式数据",
    "L3_rejected": "证据绑定失败或语义不可靠，丢弃并留存拒绝原因",
}

_AUX_METHODS = frozenset({"publisher_html_table", "pdf_ocr_table", "pdf_raster_table_ocr"})
_NUM_RE = re.compile(r"(?<![A-Za-z0-9])\d+(?:\.\d+)?(?![A-Za-z0-9])")
_CID_RE = re.compile(r"(?<![A-Za-z0-9])(?:AD[-_]\d+(?:\.\d+)?|[A-Z]{1,3}\d{3,}|D\d+|siRNA[-_]?\d+)(?![A-Za-z0-9])")


def build_br_evidence_windows(bundle: dict[str, Any], *,
                              max_windows: int = 60, max_chars: int = 1500) -> list[dict[str, Any]]:
    """从 BR 候选包与已登记证据中收集局部原文窗口（绝不发送整篇专利）。"""
    windows: list[dict[str, Any]] = []
    br = bundle.get("br_pipeline") or {}
    for entry in br.get("description_sequence_entries") or []:
        row_text = str(entry.get("row_text") or "")
        if row_text:
            key = f"br_desc:{entry.get('table_id')}:{entry.get('row_text')[:40]}"
            windows.append({"evidence_key": key, "raw_text": row_text[:max_chars],
                            "origin": "publisher_html_description",
                            "table_id": entry.get("table_id")})
    # 去重（保留顺序）
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for w in windows:
        if w["evidence_key"] in seen:
            continue
        seen.add(w["evidence_key"])
        out.append(w)
        if len(out) >= max_windows:
            break
    return out


def evidence_from_store(store: Any, *, source_version_id: int | None = None,
                        max_windows: int = 60, max_chars: int = 1500) -> list[dict[str, Any]]:
    """从 SQLite evidence 表收集 BR 辅助来源的局部原文窗口，保留真实 evidence_id 供回溯。"""
    if store is None:
        return []
    raw_conn = getattr(store, "conn", None)
    if raw_conn is None:
        return []
    import sqlite3
    owned = isinstance(raw_conn, sqlite3.Connection) is False and callable(raw_conn)
    conn = raw_conn() if owned else raw_conn
    sql = ("SELECT id, raw_text, extraction_method, physical_page, table_id, table_row, table_col "
           "FROM evidence WHERE extraction_method IN (?,?,?)")
    params: list[Any] = sorted(_AUX_METHODS)
    if source_version_id is not None:
        sql += " AND source_version_id=?"
        params.append(int(source_version_id))
    sql += " ORDER BY id LIMIT ?"
    params.append(int(max_windows) * 3)
    windows: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        for row in conn.execute(sql, params):
            method = str(row["extraction_method"] or "")
            if method not in _AUX_METHODS:
                continue
            text = str(row["raw_text"] or "")
            if not text or text in seen:
                continue
            seen.add(text)
            windows.append({
                "evidence_key": f"br_ev:{row['id']}",
                "evidence_id": int(row["id"]),
                "raw_text": text[:max_chars],
                "extraction_method": method,
                "physical_page": row["physical_page"],
                "table_id": row["table_id"],
                "table_row": row["table_row"],
                "table_col": row["table_col"],
                "origin": method,
            })
            if len(windows) >= max_windows:
                break
    finally:
        if owned:
            conn.close()
    return windows


class BrMockModelAdapter:
    """离线确定性 Mock：仅逐字抽取证据中已出现的化合物标识与数值，绝不补全或推断。"""

    def __init__(self, evidence: list[dict[str, Any]]):
        self.evidence = list(evidence)
        self.version = "br_mock_offline_v0.8.0"

    def __call__(self, prompt: str, schema: dict[str, Any] | None = None) -> str:
        records: list[dict[str, Any]] = []
        for item in self.evidence:
            text = str(item.get("raw_text") or "")
            cid = _CID_RE.search(text)
            nums = _NUM_RE.findall(text)
            if not cid or not nums:
                continue
            val = nums[0]
            quote = val
            records.append({
                "kind": "measurement",
                "fields": {"raw_value": val, "compound_id_hint": cid.group(0)},
                "evidence_key": item["evidence_key"],
                "evidence_quote": quote,
            })
            if len(records) >= 20:
                break
        return json.dumps({"records": records}, ensure_ascii=False)


def grade_br_candidate(candidate: dict[str, Any]) -> str:
    """按来源与证据状态给候选分级（不提升任何辅助候选为 confirmed）。"""
    if candidate.get("model_assisted"):
        return "L2_model_assisted_candidate"
    method = str(candidate.get("extraction_method") or "")
    if method in _AUX_METHODS or str(candidate.get("br_origin") or "") in (
            "publisher_html_description", "fullpage_scan_ocr"):
        return "L1_auxiliary_ocr_or_html"
    if candidate.get("confirmed") and candidate.get("content_hash_bound"):
        return "L0_deterministic_confirmed"
    return "L1_auxiliary_ocr_or_html"


def run_br_model_assist(
    evidence: list[dict[str, Any]],
    model_adapter: Callable | None = None,
    *,
    egress_authorized: bool = False,
    source_licenses: list[str] | None = None,
    budget: dict[str, Any] | None = None,
    cost_cap_cny: float | None = None,
    cache: dict[str, dict[str, Any]] | None = None,
    persistent_cache: Any = None,
    model_name: str | None = None,
    cancel_check: Callable | None = None,
    extra_instructions: str = "",
) -> dict[str, Any]:
    """运行 BR 语义辅助提取；默认离线 Mock，0 元、0 网络请求。"""
    is_mock = model_adapter is None
    if is_mock:
        model_adapter = BrMockModelAdapter(evidence)
        model_name = model_name or "br_mock_offline_v0.8.0"
        budget = {"max_calls": 1, **(budget or {})}
    else:
        model_name = model_name or getattr(model_adapter, "model", "external_adapter")
    res = semantic_extract_interface(
        evidence, model_adapter,
        budget=budget, cost_cap_cny=cost_cap_cny,
        egress_authorized=egress_authorized,
        source_licenses=source_licenses,
        cache={} if cache is None else cache, persistent_cache=persistent_cache,
        model_name=model_name, cancel_check=cancel_check,
        extra_instructions=(
            extra_instructions + "\n" if extra_instructions else ""
        ) + "只输出 evidence_key 与 evidence_quote 均逐字来自片段的记录；不得补 0、不得推断实验条件或修饰。",
    )
    by_key = {str(e.get("evidence_key")): e for e in evidence}
    accepted: list[dict[str, Any]] = []
    for rec in res.get("records") or []:
        ev = by_key.get(str(rec.get("evidence_key")) or "", {})
        accepted.append({
            **rec,
            "uncertainty_grade": "L2_model_assisted_candidate",
            "evidence_id": ev.get("evidence_id"),
            "extraction_method": ev.get("extraction_method"),
            "physical_page": ev.get("physical_page"),
            "table_id": ev.get("table_id"),
            "model_verified": bool(res.get("model_verified")),
            "confirmed": False,
            "model_assisted": True,
        })
    rejected = [{**r, "uncertainty_grade": "L3_rejected"} for r in (res.get("rejected") or [])]
    return {
        "assist_version": BR_MODEL_ASSIST_VERSION,
        "schema": SEMANTIC_SCHEMA,
        "uncertainty_grades": UNCERTAINTY_GRADES,
        "status": res.get("status"),
        "model_name": model_name,
        "model_verified": bool(res.get("model_verified")),
        "is_mock": is_mock,
        "network_requests": 0 if is_mock else res.get("network_requests", 0),
        "adapter_calls": res.get("network_requests", 0),
        "estimated_cost_cny": 0.0 if is_mock else res.get("estimated_cost_cny", 0.0),
        "budget_estimate_cny": res.get("estimated_cost_cny", 0.0),
        "cache_hit": res.get("cache_hit", False),
        "input_tokens": res.get("input_tokens", 0),
        "output_tokens": res.get("output_tokens", 0),
        "records": accepted,
        "rejected": rejected,
        "admission_policy": "L2_candidates_require_human_review_and_content_hash_binding; "
                            "never_write_confirmed_or_publish_directly",
        "note": res.get("note"),
    }


__all__ = ["BR_MODEL_ASSIST_VERSION", "UNCERTAINTY_GRADES", "SEMANTIC_SCHEMA",
           "BrMockModelAdapter", "build_br_evidence_windows", "evidence_from_store",
           "grade_br_candidate", "run_br_model_assist", "validate_semantic_output",
           "OpenAICompatibleSemanticAdapter"]
