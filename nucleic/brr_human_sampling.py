"""BR-R1.5.5：人工抽查策略与记录工具（仅制定与记录方案，不虚构抽查结果）。

- 随机抽查：用于估计特定样本总体的错误情况（必须记录抽样方法/范围/样本量/随机种子）；
- 分层抽查：覆盖不同专利类型、表格类型与字段类型；
- 风险导向抽查：优先发现严重科研错误，不得直接用于无偏总体准确率估计；
- 疑难仲裁：处理程序与独立 AI 无法确认的记录；人工确认只作用于实际被确认的记录/字段。
"""

from __future__ import annotations

import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

SAMPLING_PROTOCOL = "brr-human-sampling-v0.8.2"
SAMPLING_METHODS = ("random", "stratified", "risk_oriented", "arbitration")
RISK_KEYWORDS = ("ambiguous", "unknown", "scan", "ocr", "conflict", "high", "low_confidence")


def design_sampling_plan(records: list[dict[str, Any]], *, method: str,
                         sample_size: int, seed: int = 20261225,
                         reference_version: str = "",
                         strata_field: str = "table_type") -> dict[str, Any]:
    if method not in SAMPLING_METHODS:
        raise ValueError(f"invalid sampling method: {method}")
    if sample_size < 0:
        raise ValueError("sample_size must be >= 0")
    rng = random.Random(seed)
    n = min(sample_size, len(records))
    if method == "random":
        chosen = rng.sample(records, n) if n else []
    elif method == "stratified":
        buckets: dict[str, list[dict[str, Any]]] = {}
        for r in records:
            buckets.setdefault(str(r.get(strata_field) or "unknown"), []).append(r)
        chosen = []
        keys = sorted(buckets)
        while len(chosen) < n and any(buckets.values()):
            for k in keys:
                if buckets[k] and len(chosen) < n:
                    chosen.append(buckets[k].pop(rng.randrange(len(buckets[k]))))
    elif method == "risk_oriented":
        def score(r: dict[str, Any]) -> int:
            blob = repr(r).lower()
            return sum(1 for k in RISK_KEYWORDS if k in blob)
        chosen = sorted(records, key=lambda r: (-score(r), str(r.get("record_id") or "")))[:n]
    else:
        chosen = [r for r in records if str(r.get("risk_level") or "high") == "high"][:n]
    ids = [str(r.get("record_id") or r.get("annotation_id") or i)
           for i, r in enumerate(chosen)]
    return {
        "protocol": SAMPLING_PROTOCOL, "method": method,
        "sampling_frame_size": len(records), "sample_size": len(ids),
        "random_seed": seed if method in ("random", "stratified") else None,
        "reference_data_version": reference_version,
        "sample_record_ids": ids,
        "unbiased_population_estimate_allowed": method in ("random", "stratified"),
        "policy": "风险导向与疑难仲裁样本不得直接用于无偏总体准确率估计；人工确认只作用于实际确认记录/字段",
        "small_sample_warning": ("样本量不足（<30），不支持总体统计推断" if len(ids) < 30 else None),
        "human_results": {"status": "not_collected", "confirmed_records": 0,
                          "confirmed_fields": 0, "error_rate": "不可估计"},
    }


def record_human_check(plan: dict[str, Any], record_id: str, *, field: str,
                       decision: str, reviewer: str, date: str,
                       basis: str) -> dict[str, Any]:
    """记录单条/单字段人工确认；不自动扩展到未抽查记录。"""
    if record_id not in plan["sample_record_ids"]:
        raise ValueError(f"记录 {record_id} 不在本次抽查样本内，禁止扩展确认范围")
    if not reviewer.strip() or not date.strip() or not basis.strip():
        raise ValueError("人工确认必须提供复核人、日期与依据")
    if decision not in ("confirmed_correct", "confirmed_error", "ambiguous", "arbitration_required"):
        raise ValueError(f"非法人工确认结论: {decision}")
    return {"protocol": SAMPLING_PROTOCOL, "record_id": record_id, "field": field,
            "decision": decision, "reviewer": reviewer, "date": date, "basis": basis,
            "scope": "record_or_field_only", "auto_extended_to_unsampled_records": False}


def summarize_high_risk_categories(items: list[dict[str, Any]]) -> dict[str, Any]:
    """按差异类别统计高风险数量，建议扩大复核范围（不虚构真实抽查结果）。"""
    high = [i for i in items if i.get("risk_level") == "high"]
    by_type = Counter(i.get("diff_type", "unknown") for i in high)
    return {"protocol": SAMPLING_PROTOCOL, "high_risk_count": len(high),
            "by_type": dict(by_type),
            "expansion_advice": ("建议扩大复核范围" if high else "无高风险差异"),
            "real_human_review_results": "不可估计"}


def export_sampling_plan(plan: dict[str, Any], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return p
