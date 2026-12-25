"""BR-R1.5.1/4.2：参考等级细分与独立 AI 盲法隔离协议（Helix 内部科研质量管理协议）。

正交建模：reference_grade（A1/A2/B/C1/C2/D）、annotation_source、
human_confirmation_status、field_verification_status、scope_completeness 分别记录；
禁止用单一等级字段承载全部语义，禁止静默把 C1 提升为 A2，禁止静默混合等级聚合。
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from nucleic.brr_gold_pipeline import (ANNOTATION_SOURCES, FIELD_VERIFICATION_STATES,
                                       GRADE_TO_LEVEL, REFERENCE_GRADES)

GRADE_PROTOCOL = "brr-reference-grade-v0.8.2"
BLIND_PROTOCOL = "brr-blind-isolation-v0.8.2"

GRADE_DEFINITIONS = {
    "A1": "独立人工完整标注并复核；须有逐条人工确认与复核记录",
    "A2": "AI 辅助标注，人工逐条确认并满足复核要求；不得由 C1 自动提升",
    "B": "CMsiRNAdb 等公开数据库参考；仅验证其实际覆盖字段",
    "C1": "独立 AI 标注，具有原件证据及独立交叉验证；不得冒充人工金标准",
    "C2": "AI 标注或候选推断，尚未充分验证",
    "D": "ST.25/ST.26 等官方序列表专项参考；不能证明修饰、条件或测量关系",
}
LEGACY_GRADE_MAP = {"A": "A1", "B": "B", "C": "C2", "D": "D"}
HUMAN_CONFIRMATION_STATES = ("none", "partial", "per_record_complete")
ALLOWED_GRADE_TRANSITIONS = {
    "C2": ("C1",), "C1": ("C2",),
    "A2": ("A1", "C1", "C2"), "A1": ("A2", "C1", "C2"),
    "B": (), "D": (),
}


def build_grade_card(grade: str, *, source: str, human_confirmation: str = "none",
                     field_verification: str = "unverified",
                     scope_complete: bool = False, coverage: str = "") -> dict[str, Any]:
    if grade not in REFERENCE_GRADES:
        raise ValueError(f"invalid grade: {grade}")
    if source not in ANNOTATION_SOURCES:
        raise ValueError(f"invalid annotation source: {source}")
    if human_confirmation not in HUMAN_CONFIRMATION_STATES:
        raise ValueError(f"invalid human confirmation state: {human_confirmation}")
    if field_verification not in FIELD_VERIFICATION_STATES:
        raise ValueError(f"invalid field verification state: {field_verification}")
    flags = []
    if grade in ("A1", "A2") and human_confirmation != "per_record_complete":
        flags.append("A_grade_requires_per_record_human_confirmation")
    if grade == "A1" and source != "independent_human":
        flags.append("A1_requires_independent_human_source")
    if grade == "A2" and source != "ai_assisted_human_confirmed":
        flags.append("A2_requires_ai_assisted_human_confirmed")
    if grade == "C1" and field_verification not in ("independently_verified", "source_supported",
                                                     "structurally_valid"):
        flags.append("C1_requires_independent_field_verification")
    if grade in ("A1", "A2") and source == "synthetic_test":
        flags.append("synthetic_test_never_A")
    return {
        "protocol": GRADE_PROTOCOL, "reference_grade": grade,
        "legacy_level_equivalent": GRADE_TO_LEVEL[grade],
        "definition": GRADE_DEFINITIONS[grade],
        "annotation_source": source,
        "human_confirmation_status": human_confirmation,
        "field_verification_status": field_verification,
        "scope_complete": bool(scope_complete),
        "coverage": coverage,
        "counted_as_real_A_level": grade in ("A1", "A2") and not flags,
        "admission_flags": flags,
        "note": "内部科研质量管理协议，不是行业统一标准；程序只能检查声明与流程，不能证明标注者确为真人",
    }


def assert_no_grade_escalation(old_grade: str, new_grade: str) -> None:
    if old_grade == new_grade:
        return
    if new_grade not in ALLOWED_GRADE_TRANSITIONS.get(old_grade, ()):
        raise ValueError(f"禁止未经人工确认的等级提升: {old_grade} -> {new_grade}")


def strict_aggregate_by_grade(evaluations: list[dict[str, Any]]) -> dict[str, Any]:
    """按 (reference_grade, reference_scope, protocol_version) 严格隔离聚合。"""
    from nucleic.br_eval import aggregate
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for ev in evaluations:
        key = (str(ev.get("reference_grade") or "C2"),
               str(ev.get("reference_scope") or "none"),
               str(ev.get("protocol_version") or "br-eval-v0.8.1"))
        groups.setdefault(key, []).append(ev)
    if len(groups) > 1:
        raise ValueError("refusing to mix reference grades / scopes / protocols: " + "; ".join(
            f"grade={k[0]} scope={k[1]} protocol={k[2]} (n={len(v)})" for k, v in sorted(groups.items())))
    item = next(iter(groups.items())) if groups else (("", "", ""), [])
    return {"protocol": GRADE_PROTOCOL, "strict_isolation": True,
            "grade": item[0][0], "scope": item[0][1], "protocol_version": item[0][2],
            "counts": dict(Counter(e.get("publication", "unknown") for e in item[1])),
            "aggregate": aggregate(item[1], strict=True) if item[1] else None}


def build_blind_package_check(task_manifest: dict[str, Any], *,
                              annotation_workbook: str = "",
                              task_prompt: str = "") -> dict[str, Any]:
    """核验独立标注任务包是否避免提前接触 Helix 预测答案。"""
    forbidden = ("helix_prediction", "helix_answer", "predicted_sequence", "prediction_confidence",
                 "候选置信度", "系统预测答案", "helix_extraction_result")
    blob = repr(task_manifest) + "\n" + annotation_workbook + "\n" + task_prompt
    hits = sorted({k for k in forbidden if k.lower() in blob.lower()})
    materials = task_manifest.get("materials_provided_to_annotator") or []
    declared = task_manifest.get("blind_annotation")
    ok = (declared is True and not hits and task_manifest.get("generative_reconstruction_used") is False
          and bool(task_manifest.get("source_manifest_sha256")))
    return {
        "protocol": BLIND_PROTOCOL, "blind_isolation_ok": ok,
        "forbidden_content_hits": hits,
        "declared_materials": materials,
        "model_or_tool_declaration_required": True,
        "caveat": "不同 AI 模型或独立会话仍可能存在共同错误；盲法与多来源验证不能证明 AI 标注绝对正确",
    }
