"""B5：独立数据质量控制、状态机、训练准入与泄漏分组。

明确区分三件事：
1. 自动校验通过（QC）≠ 人工审核通过；
2. 人工审核通过 ≠ 满足模型训练数据准入；
3. 训练准入还需检查必要字段、实验条件、来源与重复泄漏风险。
置信度使用可解释的质量等级与风险标签，不输出未经校准的“正确概率”。
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from nucleic import QC_RULES_VERSION

STATE_ORDER = [
    "candidate", "normalized", "pending_review", "approved", "published",
]
TERMINAL_STATES = {"rejected", "conflict", "insufficient_evidence", "revised"}
ALL_STATES = set(STATE_ORDER) | TERMINAL_STATES

# 训练数据准入必填字段
TRAINING_REQUIRED = (
    "sequence", "modification_annotation", "target_gene", "cell_line",
    "concentration", "time", "assay_definition", "metric_value",
    "evidence_id", "review_approval",
)


def can_transition(current: str, target: str) -> bool:
    """状态机：允许回退到修订/冲突等明确状态，但禁止未经审核直接发布。"""
    if current not in ALL_STATES or target not in ALL_STATES:
        return False
    if current == target:
        return True
    if target == "published":
        return current == "approved"
    if target == "approved":
        return current in ("pending_review", "revised")
    if target == "pending_review":
        # v0.7.3：已发布历史版本缺少内容哈希绑定时可退回待审，重新审核后再次发布（不篡改历史发布快照）
        return current in ("normalized", "revised", "conflict", "insufficient_evidence", "published")
    if target == "normalized":
        return current == "candidate"
    if target in TERMINAL_STATES:
        return True
    return False


def quality_grade(issues: list[dict[str, Any]]) -> str:
    blockers = [i for i in issues if i.get("severity") == "blocker"]
    warnings = [i for i in issues if i.get("severity") == "warning"]
    if blockers:
        return "D_blocked"
    if len(warnings) >= 3:
        return "C_high_risk"
    if warnings:
        return "B_review"
    return "A_clean"


def risk_tags(issues: list[dict[str, Any]]) -> list[str]:
    return sorted({str(i.get("rule_id") or i.get("code")) for i in issues})


def run_qc(record: dict[str, Any], *, context: dict[str, Any] | None = None,
           scope: str = "full") -> list[dict[str, Any]]:
    """对一条候选科研记录执行确定性质量控制。

    record 结构（均为可选，缺少时按各自规则判定）：
      raw_sequence, normalized_sequence, declared_length, direction, seq_id_no,
      raw_mod_notation, mod_annotations, unknown_modifiers,
      concentration_raw, concentration_value, concentration_unit,
      time_raw, cell_line_raw, metric_type, raw_value, numeric_value, raw_unit,
      evidence_id, evidence_text, relation_basis, relation_candidates,
      duplicate_of, family_duplicate, target_gene, table_row_shift_risk
    """
    context = context or {}
    issues: list[dict[str, Any]] = []

    def add(code: str, severity: str, message: str) -> None:
        issues.append({"rule_id": code, "severity": severity, "message": message,
                       "rule_version": QC_RULES_VERSION})

    seq = record.get("normalized_sequence") or record.get("raw_sequence") or ""
    length = record.get("declared_length")
    if seq:
        if re.search(r"[^AUGCTIRYSWKMBDHVNIXΨψ/]", seq, re.IGNORECASE):
            add("ILLEGAL_SEQUENCE_CHAR", "blocker", "序列含非法或无法辨认字符")
        if "X" in seq.upper() or "/" in seq:
            add("ABASIC_OR_UNKNOWN_SYMBOL", "warning", "存在无碱基或未知符号 X/，禁止解释为模型 padding")
        if length is not None and int(length) != len(seq):
            add("SEQUENCE_LENGTH_MISMATCH", "blocker", f"声称长度 {length} 与解析长度 {len(seq)} 不一致")
        canon_chars = [c for c in seq.upper() if c in "AUGCTI"]
        if len(canon_chars) >= 10 and len(set(canon_chars)) < 3:
            add("LOW_COMPLEXITY_SEQUENCE", "blocker", "碱基组成过少（如同聚物），疑似引物/接头或解析误匹配")
    if scope in ("full", "strand") and seq and record.get("direction") in (None, "", "unknown"):
        add("DIRECTION_UNCERTAIN", "warning", "序列方向不明确")
    if record.get("seq_id_conflict"):
        add("SEQ_ID_CONFLICT", "blocker", "同原件作用域内 SEQ ID NO 冲突")
    if record.get("mod_position_out_of_range"):
        add("MOD_POSITION_OUT_OF_RANGE", "blocker", "修饰位置超出序列长度")
    if record.get("mod_sequence_inconsistent"):
        add("MOD_SEQUENCE_INCONSISTENT", "blocker", "修饰记法还原碱基与序列不一致")
    if record.get("unknown_modifiers"):
        add("UNKNOWN_MODIFICATION", "warning",
            f"存在 {len(record['unknown_modifiers'])} 个未知修饰，保留原始表示并待审核")
    if record.get("annotation_coverage") == "mismatch":
        add("MOD_ANNOTATION_COVERAGE", "blocker", "修饰注释覆盖与原始序列不一致")
    numeric = record.get("numeric_value")
    raw_value = record.get("raw_value")
    unit = record.get("raw_unit") or record.get("concentration_unit")
    if raw_value is not None and numeric is None and re.search(r"\d", str(raw_value)):
        add("MEASUREMENT_PARSE_FAILED", "blocker", "实验读数含数字但未能确定性解析")
    if unit and re.search(r"(?i)(mcg|ug|mg|nm|um|mm)", str(unit)) and record.get("dimension_mismatch"):
        add("MEASUREMENT_UNIT_ABNORMAL", "blocker", "实验数值与单位量纲异常")
    if numeric is not None and (numeric < 0 or numeric > 1e9):
        add("MEASUREMENT_VALUE_OUT_OF_RANGE", "blocker", "实验数值超出合理范围")
    if scope in ("full", "measurement"):
        if not (record.get("cell_line_raw") or record.get("cell_line_norm")):
            add("MISSING_EXPERIMENT_CONDITION", "warning", "实验条件缺失：细胞系/生物系统未披露")
        if not (record.get("concentration_raw") or record.get("concentration_value")):
            add("MISSING_CONCENTRATION", "warning", "实验条件缺失：浓度/剂量未披露")
        if not (record.get("time_raw") or record.get("time_value")):
            add("MISSING_TIME", "warning", "实验条件缺失：作用时间未披露")
        if record.get("table_row_shift_risk"):
            add("TABLE_ROW_SHIFT_RISK", "blocker", "复杂表格存在错行风险，需核对合并单元格与表头")
    if record.get("family_duplicate"):
        add("FAMILY_DUPLICATE", "warning", "同族专利疑似重复记录，禁止按编号直接合并")
    if record.get("cross_source_duplicate"):
        add("CROSS_SOURCE_DUPLICATE", "warning", "跨来源疑似重复分子，需人工确认")
    if not record.get("evidence_id") and not record.get("evidence_text"):
        add("MISSING_EVIDENCE", "blocker", "原文证据缺失")
    if record.get("evidence_confidence") == "ocr_low_confidence":
        add("OCR_UNTRUSTED", "blocker", "低置信度 OCR 输出不得直接进入正式库")
    if record.get("relation_status") == "conflict":
        add("RELATION_CONFLICT", "blocker", "实体关联存在冲突")
    if scope in ("full", "measurement") and not record.get("relation_basis"):
        add("RELATION_UNCERTAIN", "warning", "实体关联依据不足，不得仅以同页或相邻表格推断")
    if record.get("metric_conversion_attempted"):
        add("INVALID_METRIC_CONVERSION", "blocker",
            "沉默效率/剩余表达量/相对表达量/抑制率缺少同一对照定义时禁止互相换算")
    return issues


def training_admission(record: dict[str, Any]) -> dict[str, Any]:
    """训练数据准入判定与泄漏分组键。"""
    missing: list[str] = []
    if not (record.get("normalized_sequence") or record.get("raw_sequence")):
        missing.append("sequence")
    if not record.get("mod_annotations") and not record.get("mod_notation_parsed"):
        missing.append("modification_annotation")
    if not record.get("target_gene"):
        missing.append("target_gene")
    if not (record.get("cell_line_norm") or record.get("cell_line_raw")):
        missing.append("cell_line")
    if not (record.get("concentration_value") or record.get("concentration_raw")):
        missing.append("concentration")
    if not (record.get("time_value") or record.get("time_raw")):
        missing.append("time")
    if not record.get("assay_definition"):
        missing.append("assay_definition")
    if record.get("numeric_value") is None:
        missing.append("metric_value")
    if not record.get("evidence_id"):
        missing.append("evidence_id")
    if record.get("review_status") != "approved":
        missing.append("review_approval")
    if record.get("qc_grade") in ("D_blocked", "C_high_risk"):
        missing.append("qc_grade")
    if record.get("duplicate_risk") and not record.get("duplicate_resolved"):
        missing.append("duplicate_leakage_unresolved")
    admitted = not missing
    return {
        "admitted": admitted,
        "missing": missing,
        "grouping_keys": {
            "sequence_similarity_group": record.get("sequence_fingerprint"),
            "target_gene_group": record.get("target_gene"),
            "transcript_group": record.get("transcript_accession"),
            "patent_family_group": record.get("patent_family_id"),
            "cross_source_duplicate_group": record.get("cross_source_group"),
        },
        "rule_version": QC_RULES_VERSION,
    }


def build_grouping_map(records: list[dict[str, Any]]) -> dict[str, dict[str, list[int]]]:
    """为未来训练/测试集划分预留等价记录同组映射。"""
    result: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for idx, rec in enumerate(records):
        keys = training_admission(rec)["grouping_keys"]
        for name, value in keys.items():
            if value:
                result[name][str(value)].append(idx)
    return dict(result)
