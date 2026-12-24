"""B6：个性化专利提取配置（Extraction Profile）。

负责人可在网页表单中选择预设/自定义字段、页码、表格、实施例、质控与审核策略，
无需修改代码。自然语言任务描述转换接口为确定性规则草案，本阶段不调用真实 LLM。
"""

from __future__ import annotations

import re
from typing import Any

from nucleic import PROFILE_VERSION
from nucleic.db import json_dump, sha256_text

AVAILABLE_FIELDS = (
    "patent_metadata", "sequence", "seq_id_no", "chemical_modification",
    "target_gene", "cell_line", "concentration", "time", "assay_method",
    "silencing_efficiency", "mrna_remaining", "ic50", "off_target",
    "tables", "evidence", "relations",
)
OUTPUT_FORMATS = ("helix_generic", "cm_sirnadb_tsv", "raw_extraction", "exceptions", "evidence_manifest")
REVIEW_POLICIES = ("review_all", "review_flagged_only", "block_all_low_confidence")

PRESETS: dict[str, dict[str, Any]] = {
    "siRNA_only": {
        "name": "仅提取 siRNA 序列",
        "target_fields": ["patent_metadata", "sequence", "seq_id_no", "evidence"],
        "review_policy": "review_flagged_only",
    },
    "sequence_and_modification": {
        "name": "序列与化学修饰",
        "target_fields": ["patent_metadata", "sequence", "seq_id_no", "chemical_modification", "evidence"],
        "review_policy": "review_all",
    },
    "sequence_and_efficiency": {
        "name": "序列及沉默效率",
        "target_fields": ["patent_metadata", "sequence", "seq_id_no", "chemical_modification",
                          "target_gene", "cell_line", "concentration", "time", "silencing_efficiency",
                          "evidence", "relations"],
        "review_policy": "review_all",
    },
    "off_target": {
        "name": "脱靶实验",
        "target_fields": ["patent_metadata", "sequence", "target_gene", "off_target",
                          "concentration", "cell_line", "evidence"],
        "review_policy": "review_all",
    },
    "full_experiment": {
        "name": "完整实验条件与结果",
        "target_fields": list(AVAILABLE_FIELDS),
        "review_policy": "review_all",
    },
}


def make_profile(key: str, *, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    if key not in PRESETS:
        raise ValueError(f"unknown profile: {key}")
    cfg = {
        "profile_key": key,
        "name": PRESETS[key]["name"],
        "version": PROFILE_VERSION,
        "patent_scope": [],
        "page_range": None,
        "table_ids": [],
        "example_ids": [],
        "target_fields": list(PRESETS[key]["target_fields"]),
        "output_format": "helix_generic",
        "qc_rules": ["ILLEGAL_SEQUENCE_CHAR", "SEQUENCE_LENGTH_MISMATCH", "MOD_POSITION_OUT_OF_RANGE",
                     "MISSING_EVIDENCE", "TABLE_ROW_SHIFT_RISK", "OCR_UNTRUSTED"],
        "review_policy": PRESETS[key]["review_policy"],
        "use_local_ocr": False,
        "ocr_pages": [],
        "publisher_html_fallback": True,
    }
    if overrides:
        cfg.update(overrides)
    validate_profile(cfg)
    cfg["config_sha256"] = sha256_text(json_dump(cfg))
    return cfg


def validate_profile(cfg: dict[str, Any]) -> None:
    if not cfg.get("profile_key") or not cfg.get("name"):
        raise ValueError("profile_key and name required")
    fields = cfg.get("target_fields", [])
    if not fields or any(f not in AVAILABLE_FIELDS for f in fields):
        raise ValueError("invalid target_fields")
    if cfg.get("output_format") not in OUTPUT_FORMATS:
        raise ValueError("invalid output_format")
    if cfg.get("review_policy") not in REVIEW_POLICIES:
        raise ValueError("invalid review_policy")
    pr = cfg.get("page_range")
    if pr is not None:
        if not (isinstance(pr, (list, tuple)) and len(pr) == 2 and 1 <= pr[0] <= pr[1]):
            raise ValueError("page_range must be [start, end] with start>=1")
    ocr_pages = cfg.get("ocr_pages", [])
    if ocr_pages not in (None, []) and (
            not isinstance(ocr_pages, (list, tuple))
            or any(not isinstance(x, int) or isinstance(x, bool) or x < 1 for x in ocr_pages)):
        raise ValueError("ocr_pages must be a list of positive page numbers")


def nl_to_profile(text: str) -> dict[str, Any]:
    """自然语言 → 结构化配置草案（确定性关键词映射；非 LLM，结果待负责人确认）。"""
    t = text.strip().lower()
    key = "full_experiment"
    if "脱靶" in t or "off-target" in t:
        key = "off_target"
    elif "完整" in t or "全部" in t or "full" in t:
        key = "full_experiment"
    elif "效率" in t or "抑制" in t or "silencing" in t or "knockdown" in t or "ic50" in t:
        key = "sequence_and_efficiency"
    elif "修饰" in t or "modification" in t:
        key = "sequence_and_modification"
    elif "仅" in t or "只要" in t or "only" in t:
        key = "siRNA_only"
    cfg = make_profile(key, overrides={"profile_key": "nl_draft_" + key})
    cfg["name"] = f"自然语言草案：{text[:40]}"
    m = re.search(r"(\d+)\s*[-~至到]\s*(\d+)\s*页", text)
    if m:
        cfg["page_range"] = [int(m.group(1)), int(m.group(2))]
    m = re.search(r"(WO\d{8,}[A-Z]\d?|CN\d{9,}[A-Z])", text, re.I)
    if m:
        cfg["patent_scope"] = [m.group(1).upper()]
    cfg["nl_source"] = text
    cfg["draft_status"] = "requires_owner_confirmation"
    return cfg
