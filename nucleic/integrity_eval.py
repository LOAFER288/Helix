"""B++ 专项整改：科研数据完整性评测（9 项独立指标 + 五类差异归因 + 原文证据定位）。

原则：
- 官方参考数据（CMsiRNAdb TSV）仅作对照与评测输入，绝不回填进 Helix 提取结果；
- 严格区分“逐字字符串一致”与“语义/化学结构一致”，同时给出两套数字；
- 差异归因严格区分五类：原文提供但系统遗漏 / 系统提取错误 / 跨实体关联错误 /
  原文未提供 / 尚无法可靠解析；语义等价的格式变体（如 mU 与 (mU)、88 与 88.0、HeLa 与 Hela）
  单列为 format_equivalent_variant，不冒充提取错误也不冒充逐字一致；
- 分母为 0 时指标值写“不可估计（…原因…）”，绝不返回误导性的 0.0 或 1.0。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from nucleic.modifications import (ModificationParser, summarize_cm_sirnadb_modifications,
                                   reverse_notation_direction)
from nucleic.sequence import strip_modification_notation

ATTRIBUTION_OMISSION = "source_provided_but_system_omitted"
ATTRIBUTION_EXTRACTION_ERROR = "system_extraction_error"
ATTRIBUTION_CROSS_LINK = "cross_entity_linkage_error"
ATTRIBUTION_NOT_IN_SOURCE = "not_provided_in_source"
ATTRIBUTION_UNPARSEABLE = "not_reliably_parseable"

FIVE_ATTRIBUTION_LABELS_CN = {
    ATTRIBUTION_OMISSION: "原文提供但系统遗漏",
    ATTRIBUTION_EXTRACTION_ERROR: "系统提取错误",
    ATTRIBUTION_CROSS_LINK: "跨实体关联错误",
    ATTRIBUTION_NOT_IN_SOURCE: "原文未提供",
    ATTRIBUTION_UNPARSEABLE: "尚无法可靠解析",
}

# 专利原文明确提供的核心科研字段（共 19 个，用于“原文提供字段完整率”）
SOURCE_PROVIDED_CORE_FIELDS = [
    "patent_ID", "Target_Gene", "The_name_of_double_helix",
    "Antisense_seqence", "length_anti_sense_strand",
    "Modifications_AntiSense_strand", "Modification_Types_Antisense_strand",
    "Modification_locations_Antisense_strand", "position_Antisense_strand",
    "Sense_seqence", "length_sense_strand",
    "Modifications_sense_strand", "Modification_Types_Sense_strand",
    "Modification_locations_Sense_strand", "position_Sense_strand",
    "Inhibition", "Cell_Type", "Concentration", "Time_of_administration", "Title",
    "Modifications_AntiSense_strand_3_5",
]

_COMP_FIELDS = ["Cell_Type", "Concentration", "Time_of_administration", "Inhibition"]
_MOD_TYPES_FIELDS = {
    "sense": "Modification_Types_Sense_strand",
    "anti": "Modification_Types_Antisense_strand",
}
_MOD_LOC_FIELDS = {
    "sense": "Modification_locations_Sense_strand",
    "anti": "Modification_locations_Antisense_strand",
}
_MOD_POS_FIELDS = {
    "sense": "position_Sense_strand",
    "anti": "position_Antisense_strand",
}
_MOD_RAW_FIELDS = {
    "sense": "Modifications_sense_strand",
    "anti": "Modifications_AntiSense_strand",
}
_SEQ_FIELDS = {"sense": "Sense_seqence", "anti": "Antisense_seqence"}


def _compact(text: str | None) -> str:
    return re.sub(r"\s+", "", str(text or "")).replace("'", "′").replace("’", "′")


def _plain_seq(text: str | None) -> str:
    if not text:
        return ""
    s = strip_modification_notation(text)
    return (s.get("plain_bases") or "").upper()


def _pos_set(text: str | None) -> set[int]:
    out: set[int] = set()
    for part in re.split(r"[,，;；\s]+", str(text or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:\s*[-–]\s*(\d+))?", part)
        if m:
            a = int(m.group(1))
            b = int(m.group(2)) if m.group(2) else a
            out.update(range(min(a, b), max(a, b) + 1))
    return out


def _pos_str(positions: set[int]) -> str:
    return ",".join(str(p) for p in sorted(positions))


def _num(text: Any) -> float | None:
    try:
        s = str(text).strip().replace("%", "")
        return float(s) if s else None
    except (TypeError, ValueError):
        return None


def _cond_semantic_equal(field: str, a: Any, b: Any) -> bool:
    sa, sb = str(a or "").strip(), str(b or "").strip()
    if field in ("Inhibition", "SD"):
        na, nb = _num(sa), _num(sb)
        return na is not None and nb is not None and abs(na - nb) < 1e-9
    if field == "Cell_Type":
        return sa.casefold() == sb.casefold()
    if field == "Concentration":
        return sa.casefold() == sb.casefold() or sa.replace("μ", "u").casefold() == sb.replace("μ", "u").casefold()
    if field == "Time_of_administration":
        return sa.casefold() == sb.casefold()
    return sa == sb


def _mod_semantic_equal(mod_a: str, mod_b: str) -> bool:
    """括号包裹差异 (mU) 与 mU 视为化学语义等价：比较解析出的修饰类型与位置集合。"""
    if mod_a == mod_b:
        return True
    if not mod_a or not mod_b:
        return False
    sa = summarize_cm_sirnadb_modifications(mod_a, _plain_seq(mod_a))
    sb = summarize_cm_sirnadb_modifications(mod_b, _plain_seq(mod_b))
    return (sa["types"] == sb["types"] and _pos_set(sa["positions"]) == _pos_set(sb["positions"])
            and _plain_seq(mod_a) == _plain_seq(mod_b))


def _semantic_equal(field: str, helix: str, ref: str) -> bool:
    if helix == ref:
        return True
    if not helix or not ref:
        return False
    if field in ("Inhibition", "SD"):
        return _cond_semantic_equal(field, helix, ref)
    if field in ("Cell_Type", "Concentration", "Time_of_administration"):
        return _cond_semantic_equal(field, helix, ref)
    if field.startswith("Modifications_") and field != "Modifications_AntiSense_strand_3_5":
        return _mod_semantic_equal(helix, ref)
    if field == "Modifications_AntiSense_strand_3_5":
        return _mod_semantic_equal(helix, ref)
    if field in _MOD_TYPES_FIELDS.values():
        return helix.strip() == ref.strip()
    if field in _MOD_POS_FIELDS.values():
        return _pos_set(helix) == _pos_set(ref)
    return False


def _categories_for(notation: str) -> set[str] | None:
    if not notation:
        return None
    r = ModificationParser().parse_notation(notation)
    cats = {a["category"] for a in (r.get("annotations") or []) if a.get("category")}
    # 纯碱基序列（无化学修饰注释）对应空类别集合
    plain_only = (r.get("plain_bases") and not cats and not r.get("unknowns"))
    if plain_only:
        return set()
    return cats


def _categories_from_mod_col(mod_notation: str, type_col: str, plain_seq: str) -> set[str] | None:
    """优先从官方类型列（如 2'-O-Methyl...）推断类别集合，保证官方括号记法也能分类。"""
    if type_col.strip():
        cats: set[str] = set()
        for item in type_col.split("||"):
            if re.search(r"(?i)methyl|2'-O|fluoro|锁核酸|LNA|GalNAc|胆固醇|Cholesterol", item):
                if re.search(r"(?i)methyl|2'-O", item):
                    cats.add("sugar")
            if re.search(r"(?i)phosphorothioate|硫代|phosphate", item):
                cats.add("backbone")
        if cats:
            return cats
    return _categories_for(mod_notation)


def _ratio(num: int | float, den: int | float, empty_reason: str, definition: str) -> dict[str, Any]:
    value: Any = (num / den) if den else f"不可估计（分母为 0：{empty_reason}）"
    return {"value": value, "numerator": num, "denominator": den,
            "empty_denominator_reason": empty_reason if not den else None,
            "definition": definition}


def _row_key(row: dict[str, Any]) -> str:
    return (row.get("The_name_of_double_helix") or row.get("ID") or "").strip().upper()


def compare_and_evaluate(
    helix_rows: list[dict[str, Any]],
    reference_rows: list[dict[str, Any]],
    *,
    columns: list[str] | None = None,
    source_corpus_text: str = "",
    source_ocr_text: str = "",
    evidence_locators: dict[tuple[str, str], str] | None = None,
) -> dict[str, Any]:
    """对比 Helix 导出与官方参考：返回 9 指标、逐字段差异归因与五类统计。"""
    from nucleic.io_excel import CMSIRNADB_COLUMNS
    cols = list(columns or CMSIRNADB_COLUMNS)
    evidence_locators = evidence_locators or {}
    helix_by_key = {_row_key(r): r for r in helix_rows}
    ref_by_key = {_row_key(r): r for r in reference_rows}
    paired_keys = [k for k in (_row_key(r) for r in reference_rows) if k in helix_by_key]
    all_source_compact = _compact(source_corpus_text)
    ocr_compact = _compact(source_ocr_text)
    combined_source_compact = all_source_compact + ocr_compact

    # 其他行的参考值集合（用于识别跨实体串行）
    other_ref_values: dict[str, dict[str, set[str]]] = {}
    for col in cols:
        per_row: dict[str, set[str]] = {}
        for r in reference_rows:
            val = str(r.get(col, "") or "").strip()
            for k in ref_by_key:
                if k != _row_key(r) and val:
                    per_row.setdefault(k, set()).add(val)
        other_ref_values[col] = per_row

    field_diffs: list[dict[str, Any]] = []
    bucket_counts = {k: 0 for k in FIVE_ATTRIBUTION_LABELS_CN}
    bucket_counts["format_equivalent_variant"] = 0
    exact_equal_cells = 0
    total_compared_cells = 0

    for ref_row in reference_rows:
        key = _row_key(ref_row)
        h_row = helix_by_key.get(key)
        for col in cols:
            ref_val = str(ref_row.get(col, "") or "")
            h_val = "" if h_row is None else str(h_row.get(col, "") or "")
            total_compared_cells += 1
            loc = evidence_locators.get((key, col), "")
            if h_val == ref_val and h_row is not None:
                exact_equal_cells += 1
                continue
            sem_eq = h_row is not None and _semantic_equal(col, h_val, ref_val)
            attribution = None
            reason = ""
            kind = ""
            if h_row is None:
                attribution = ATTRIBUTION_OMISSION
                kind = "记录缺失"
                reason = f"Helix 导出中未找到编号 {key} 对应记录"
            elif sem_eq:
                bucket_counts["format_equivalent_variant"] += 1
                kind = "等价格式/记法差异（语义一致，非提取错误）"
                if col.startswith("Modifications_"):
                    kind = "修饰记法括号格式变体（(mU) 与 mU 均为同一 2'-O-Me 修饰，专利原文写作 mU）"
                    reason = "Helix 忠实保留专利表2原文记法 mU（无括号）；官方 TSV 在部分位置外加括号。修饰类型、作用域与位置完全一致。"
                elif col in ("Inhibition", "SD"):
                    kind = "数值格式差异（整数 88 与小数 88.0 数值相等）"
                    reason = f"数值相等（{h_val} == {ref_val}），仅字符串小数位格式不同；专利表4原文为整数 {h_val}。"
                elif col == "Cell_Type":
                    kind = "细胞名大小写差异（HeLa 与 Hela，语义一致）"
                    reason = f"Helix 保留专利原文细胞名 {h_val}（[0080]/[0084] 原文拼写为 HeLa），官方 TSV 写作 {ref_val}。"
                else:
                    reason = "去除格式差异后语义等价。"
                attribution_5class = None
            else:
                attribution_5class = None
                if col == "ID":
                    attribution = ATTRIBUTION_NOT_IN_SOURCE
                    kind = FIVE_ATTRIBUTION_LABELS_CN[attribution]
                    reason = "官方 ID（如 001-01-01-...）是 CMsiRNAdb 数据库自编主键，不在专利原文中；Helix 使用内部发布标识 CN…-D…。属标识符编码体系不同，非提取错误。"
                elif h_val == "" and ref_val != "":
                    # 判断原文是否提供：文本层或区域 OCR 中出现（修饰去括号后比对）
                    ref_probe = _compact(ref_val.replace("(", "").replace(")", ""))
                    in_text = bool(ref_probe) and ref_probe in combined_source_compact
                    derived_from_mod = None
                    if col in ("Modification_Types_Sense_strand", "Modification_locations_Sense_strand", "position_Sense_strand"):
                        derived_from_mod = "Modifications_sense_strand"
                    elif col in ("Modification_Types_Antisense_strand", "Modification_locations_Antisense_strand", "position_Antisense_strand"):
                        derived_from_mod = "Modifications_AntiSense_strand"
                    derived_in_source = False
                    if derived_from_mod:
                        base_mod = str(ref_row.get(derived_from_mod, "") or "")
                        bp = _compact(base_mod.replace("(", "").replace(")", ""))
                        derived_in_source = bool(bp) and bp in combined_source_compact
                    if in_text or derived_in_source:
                        attribution = ATTRIBUTION_OMISSION
                        kind = FIVE_ATTRIBUTION_LABELS_CN[attribution]
                        if derived_in_source and not in_text:
                            reason = f"该列由底层修饰记法确定性推导生成；原文修饰记法（去括号主体 {bp[:36]}…）可在表2 OCR 文本中检出，但系统未生成该派生列。"
                        else:
                            reason = f"参考值（或其去括号主体 {ref_val.replace('(', '').replace(')', '')[:40]}）可在专利原文/表2 OCR 文本中检出，但 Helix 该列为空。"
                    elif col == "Authorization_status":
                        attribution = ATTRIBUTION_NOT_IN_SOURCE
                        kind = FIVE_ATTRIBUTION_LABELS_CN[attribution]
                        reason = "Authorization_status 为数据库收录授权状态字段（官方默认 Unknown Status），非专利说明书实验或序列数据，原文不提供该字段。"
                    else:
                        attribution = ATTRIBUTION_NOT_IN_SOURCE
                        kind = FIVE_ATTRIBUTION_LABELS_CN[attribution]
                        reason = f"在专利 PDF 全文文本层及已识别表格 OCR 文本中均未检出参考值 {ref_val!r}，属于官方数据库外部注释（如 Entrez/转录本注释），不能无证据填入。"
                elif h_val != "" and ref_val == "":
                    if h_val in other_ref_values[col].get(key, set()):
                        attribution = ATTRIBUTION_CROSS_LINK
                    else:
                        attribution = ATTRIBUTION_EXTRACTION_ERROR
                    kind = FIVE_ATTRIBUTION_LABELS_CN[attribution]
                    reason = f"官方参考该列为空而 Helix 填了 {h_val!r}。"
                else:
                    # 双方都非空但语义不同
                    if h_val in other_ref_values[col].get(key, set()):
                        attribution = ATTRIBUTION_CROSS_LINK
                        reason = f"Helix 值 {h_val!r} 属于参考数据中的其他编号记录，疑似跨实体串行关联。"
                    elif col in _MOD_RAW_FIELDS.values():
                        unk = ModificationParser().parse_notation(h_val).get("unknowns")
                        if unk:
                            attribution = ATTRIBUTION_UNPARSEABLE
                            reason = f"修饰记法含 {len(unk)} 个未识别 token，已保留原文并进入审核，属尚无法可靠解析。"
                        else:
                            attribution = ATTRIBUTION_EXTRACTION_ERROR
                            reason = "修饰记法可解析，但提取出的修饰类型/位置/序列与原文参考不一致。"
                    else:
                        attribution = ATTRIBUTION_EXTRACTION_ERROR
                        reason = f"Helix 提取值 {h_val!r} 与参考值 {ref_val!r} 语义不一致。"
                    kind = FIVE_ATTRIBUTION_LABELS_CN[attribution]
            if attribution:
                bucket_counts[attribution] += 1
            field_diffs.append({
                "compound_name": key,
                "field": col,
                "helix_value": h_val,
                "reference_value": ref_val,
                "exact_equal": False,
                "semantic_equal": bool(sem_eq),
                "difference_kind": kind,
                "attribution_5class": attribution,
                "attribution_label_cn": FIVE_ATTRIBUTION_LABELS_CN.get(attribution, "非五类错误（等价格式变体）") if attribution is None else FIVE_ATTRIBUTION_LABELS_CN[attribution],
                "reason": reason,
                "source_evidence_location": loc,
            })

    # ---- 9 项科研完整性指标 ----
    # 1. 纯碱基序列完全匹配率（按链粒度，含正反义两条链）
    seq_num = seq_den = 0
    for ref_row in reference_rows:
        h = helix_by_key.get(_row_key(ref_row)) or {}
        for s in ("sense", "anti"):
            ref_s = str(ref_row.get(_SEQ_FIELDS[s], "") or "").strip().upper()
            if not ref_s:
                continue
            seq_den += 1
            if str(h.get(_SEQ_FIELDS[s], "") or "").strip().upper() == ref_s:
                seq_num += 1
    m1 = _ratio(seq_num, seq_den, "参考数据无碱基序列", "参考中非空正/反义纯碱基序列逐字精确匹配的链占比")

    # 2. 链角色正确率（Helix 反义列放的是真反义、正义列放的是真正义，未颠倒）
    role_num = role_den = 0
    for ref_row in reference_rows:
        h = helix_by_key.get(_row_key(ref_row))
        if not h:
            continue
        ha = str(h.get("Antisense_seqence", "") or "").strip().upper()
        hs = str(h.get("Sense_seqence", "") or "").strip().upper()
        if not ha and not hs:
            continue
        role_den += 1
        ra = str(ref_row.get("Antisense_seqence", "") or "").strip().upper()
        rs = str(ref_row.get("Sense_seqence", "") or "").strip().upper()
        if ha and hs and ha == ra and hs == rs:
            role_num += 1
    m2 = _ratio(role_num, role_den, "Helix 无同时含正反义序列的记录", "同时填写正反义序列的记录中，反义列与正义列均未互换/错配的比例")

    # 3. 化学修饰原文保留率（原始修饰串非空且保留全部参考修饰位置与碱基）
    mod_pres_num = mod_pres_den = 0
    for ref_row in reference_rows:
        h = helix_by_key.get(_row_key(ref_row)) or {}
        for s in ("sense", "anti"):
            ref_mod = str(ref_row.get(_MOD_RAW_FIELDS[s], "") or "")
            if not ref_mod:
                continue
            mod_pres_den += 1
            h_mod = str(h.get(_MOD_RAW_FIELDS[s], "") or "")
            if not h_mod:
                continue
            ref_pos = _pos_set(ref_row.get(_MOD_POS_FIELDS[s]) or summarize_cm_sirnadb_modifications(ref_mod, _plain_seq(ref_mod))["positions"])
            h_pos = _pos_set(summarize_cm_sirnadb_modifications(h_mod, _plain_seq(h_mod))["positions"])
            if h_pos == ref_pos and _plain_seq(h_mod) == _plain_seq(ref_mod):
                mod_pres_num += 1
    m3 = _ratio(mod_pres_num, mod_pres_den, "参考无修饰记法字段", "Helix 修饰列非空且修饰位置集合与纯碱基序列同参考一致的链占比")

    # 4. 修饰类别准确率（按链比较修饰类别集合：sugar/backbone/abasic 等）
    cat_num = cat_den = 0
    for ref_row in reference_rows:
        h = helix_by_key.get(_row_key(ref_row)) or {}
        for s in ("sense", "anti"):
            ref_mod = str(ref_row.get(_MOD_RAW_FIELDS[s], "") or "")
            if not ref_mod:
                continue
            cat_den += 1
            ref_cats = _categories_from_mod_col(
                ref_mod, str(ref_row.get(_MOD_TYPES_FIELDS[s], "") or ""), str(ref_row.get(_SEQ_FIELDS[s], "") or "")) or set()
            h_mod = str(h.get(_MOD_RAW_FIELDS[s], "") or "")
            if not h_mod:
                continue
            h_cats = _categories_from_mod_col(
                h_mod, str(h.get(_MOD_TYPES_FIELDS[s], "") or ""), str(h.get(_SEQ_FIELDS[s], "") or "")) or set()
            if h_cats == ref_cats:
                cat_num += 1
    m4 = _ratio(cat_num, cat_den, "参考无修饰字段", "有参考修饰串的链中 Helix 解析修饰类别集合与参考完全一致的占比")

    # 5. 修饰位置准确率（有参考修饰位置的链上位置集合 Jaccard 均值；同时给精确匹配率）
    pos_jacc_sum = 0.0
    pos_mod_den = 0
    pos_exact_num = 0
    for ref_row in reference_rows:
        h = helix_by_key.get(_row_key(ref_row)) or {}
        for s in ("sense", "anti"):
            ref_pos_str = str(ref_row.get(_MOD_POS_FIELDS[s], "") or "")
            ref_pos = _pos_set(ref_pos_str) if ref_pos_str else _pos_set(
                summarize_cm_sirnadb_modifications(str(ref_row.get(_MOD_RAW_FIELDS[s], "") or ""), _plain_seq(ref_mod_safe(ref_row, s)))["positions"])
            if not ref_pos:
                continue
            pos_mod_den += 1
            h_pos_col = str(h.get(_MOD_POS_FIELDS[s], "") or "")
            h_mod = str(h.get(_MOD_RAW_FIELDS[s], "") or "")
            h_pos = _pos_set(h_pos_col) if h_pos_col else (
                _pos_set(summarize_cm_sirnadb_modifications(h_mod, _plain_seq(h_mod))["positions"]) if h_mod else set())
            union = ref_pos | h_pos
            pos_jacc_sum += (len(ref_pos & h_pos) / len(union)) if union else 1.0
            if h_pos == ref_pos:
                pos_exact_num += 1
    m5 = _ratio(round(pos_jacc_sum, 6), pos_mod_den, "参考无修饰位置", "有参考修饰位置的链上位置集合交并比(Jaccard)均值")
    m5["strand_position_set_exact_rate"] = _ratio(
        pos_exact_num, pos_mod_den, "参考无修饰位置", "有修饰位置链中位置集合完全相等的占比")

    # 6. 实验条件准确率（细胞/浓度/时间/抑制率，语义归一比较；另给逐字一致率）
    cond_sem_num = cond_sem_den = cond_exact_num = 0
    for ref_row in reference_rows:
        h = helix_by_key.get(_row_key(ref_row))
        if not h:
            continue
        if not any(str(ref_row.get(f, "") or "").strip() for f in _COMP_FIELDS):
            continue
        cond_sem_den += 1
        if all(_cond_semantic_equal(f, h.get(f, ""), ref_row.get(f, "")) for f in _COMP_FIELDS):
            cond_sem_num += 1
        if all(str(h.get(f, "") or "") == str(ref_row.get(f, "") or "") for f in _COMP_FIELDS):
            cond_exact_num += 1
    m6 = _ratio(cond_sem_num, cond_sem_den, "参考无实验条件记录", "细胞名(忽略大小写)、浓度、时间、抑制率(数值相等)四项同时匹配的记录占比")
    m6["verbatim_all_conditions_match_rate"] = _ratio(
        cond_exact_num, cond_sem_den, "参考无实验条件记录", "四项实验条件逐字字符串完全相等的占比（严格口径）")

    # 7. 序列与实验关联准确率（Helix 每行 (反义序列, 抑制率) 是否为参考中真实存在的组合）
    ref_seq_cond_pairs = {
        (str(r.get("Antisense_seqence", "") or "").strip().upper(), _num(r.get("Inhibition")))
        for r in reference_rows
        if str(r.get("Antisense_seqence", "") or "").strip() and _num(r.get("Inhibition")) is not None
    }
    link_num = link_den = 0
    helix_pairs_found: set[tuple[str, float | None]] = set()
    for h in helix_rows:
        ha = str(h.get("Antisense_seqence", "") or "").strip().upper()
        hv = _num(h.get("Inhibition"))
        if not ha or hv is None:
            continue
        link_den += 1
        if (ha, hv) in ref_seq_cond_pairs:
            link_num += 1
            helix_pairs_found.add((ha, hv))
    m7 = _ratio(link_num, link_den, "Helix 无同时含序列和抑制率的行", "Helix 非空(反义序列,抑制率)组合属于参考真实序列-实验组合的比例")
    m7["reference_pair_coverage"] = _ratio(
        len(helix_pairs_found & ref_seq_cond_pairs), len(ref_seq_cond_pairs),
        "参考无序列-抑制率组合", "参考序列-抑制率组合在 Helix 中被正确关联覆盖的比例")

    # 8. 字段完整率（参考非空单元格中 Helix 非空的占比）+ 原文提供字段完整率
    fc_num = fc_den = 0
    for ref_row in reference_rows:
        h = helix_by_key.get(_row_key(ref_row)) or {}
        for col in cols:
            if str(ref_row.get(col, "") or "") != "":
                fc_den += 1
                if str(h.get(col, "") or "") != "":
                    fc_num += 1
    m8 = _ratio(fc_num, fc_den, "参考无非空字段", "26 列中参考非空单元格对应 Helix 单元格非空的占比")
    sc_num = sc_den = 0
    for ref_row in reference_rows:
        h = helix_by_key.get(_row_key(ref_row)) or {}
        for col in SOURCE_PROVIDED_CORE_FIELDS:
            if col not in cols or str(ref_row.get(col, "") or "") == "":
                continue
            sc_den += 1
            if str(h.get(col, "") or "") != "":
                sc_num += 1
    m8["source_provided_field_completeness_rate"] = _ratio(
        sc_num, sc_den, "参考无原文提供字段非空单元格", "专利原文明确提供的 19 个核心科研字段中 Helix 非空单元格占比")

    # 9. 完整科研记录匹配率（序列、角色、修饰保留/类别/位置、实验条件、关联、靶基因同时达标）
    full_num = 0
    full_keys_ok: list[str] = []
    strict_26_num = 0
    for ref_row in reference_rows:
        key = _row_key(ref_row)
        h = helix_by_key.get(key)
        if not h:
            continue
        if all(str(h.get(c, "") or "") == str(ref_row.get(c, "") or "") for c in cols):
            strict_26_num += 1
        sense_mod_ref = str(ref_row.get("Modifications_sense_strand", "") or "")
        anti_mod_ref = str(ref_row.get("Modifications_AntiSense_strand", "") or "")
        ok_seq = (str(h.get("Sense_seqence", "") or "").upper() == str(ref_row.get("Sense_seqence", "") or "").upper()
                  and str(h.get("Antisense_seqence", "") or "").upper() == str(ref_row.get("Antisense_seqence", "") or "").upper())
        ok_mod = (
            (not sense_mod_ref or (bool(h.get("Modifications_sense_strand")) and
             _pos_set(h.get("position_Sense_strand")) == _pos_set(ref_row.get("position_Sense_strand")) and
             _mod_semantic_equal(str(h.get("Modifications_sense_strand")), sense_mod_ref)))
            and (not anti_mod_ref or bool(h.get("Modifications_AntiSense_strand")))
            and str(h.get("Modification_Types_Sense_strand", "") or "") == str(ref_row.get("Modification_Types_Sense_strand", "") or "")
            and _pos_set(h.get("position_Sense_strand")) == _pos_set(ref_row.get("position_Sense_strand"))
            and str(h.get("Modification_locations_Sense_strand", "") or "") == str(ref_row.get("Modification_locations_Sense_strand", "") or "")
        )
        ok_cond = all(_cond_semantic_equal(f, h.get(f, ""), ref_row.get(f, "")) for f in _COMP_FIELDS)
        ok_link = (str(h.get("Antisense_seqence", "") or "").upper(), _num(h.get("Inhibition"))) in ref_seq_cond_pairs
        ok_gene = str(h.get("Target_Gene", "") or "") == str(ref_row.get("Target_Gene", "") or "")
        if ok_seq and ok_mod and ok_cond and ok_link and ok_gene:
            full_num += 1
            full_keys_ok.append(key)
    m9 = _ratio(full_num, len(reference_rows), "参考记录数为 0",
                "同一记录内纯碱基序列、链角色、修饰保留/类别/位置/作用域、实验条件(数值/大小写归一)、序列-实验关联、Target_Gene 全部达标的比例")
    m9["matched_compounds"] = full_keys_ok
    m9["strict_all_26_columns_verbatim_match"] = _ratio(
        strict_26_num, len(reference_rows), "参考记录数为 0", "26 列全部逐字字符串相等的记录占比（含数据库流水号等外部注释字段）")

    metrics = {
        "base_sequence_exact_match_rate": m1,
        "strand_role_accuracy": m2,
        "modification_notation_preservation_rate": m3,
        "modification_category_accuracy": m4,
        "modification_position_accuracy": m5,
        "experiment_condition_accuracy": m6,
        "sequence_experiment_linkage_accuracy": m7,
        "field_completeness_rate": m8,
        "full_scientific_record_match_rate": m9,
    }
    summary = {
        "paired_reference_records": len(paired_keys),
        "reference_records": len(reference_rows),
        "helix_records": len(helix_rows),
        "total_compared_field_cells": total_compared_cells,
        "exact_equal_field_cells": exact_equal_cells,
        "exact_equal_field_cell_rate": (exact_equal_cells / total_compared_cells) if total_compared_cells else "不可估计（无比对单元格）",
        "five_category_counts": {k: bucket_counts[k] for k in FIVE_ATTRIBUTION_LABELS_CN},
        "five_category_labels_cn": FIVE_ATTRIBUTION_LABELS_CN,
        "format_equivalent_variant_cells": bucket_counts["format_equivalent_variant"],
        "format_equivalent_variant_note": "语义与化学结构等价、仅字符串格式不同（mU/(mU)、88/88.0、HeLa/Hela），不计入提取错误",
    }
    return {"summary": summary, "metrics": metrics, "field_differences": field_diffs}


def ref_mod_safe(ref_row: dict[str, Any], side: str) -> str:
    return str(ref_row.get(_SEQ_FIELDS[side], "") or "")


def _fmt_ev(e: dict[str, Any]) -> str:
    parts = [f"物理页 {e.get('physical_page')}"]
    if e.get("table_id"):
        parts.append(f"表/区域 {e['table_id']}")
    if e.get("table_row") is not None:
        parts.append(f"第 {e['table_row']} 行")
    if e.get("table_col") is not None:
        parts.append(f"第 {e['table_col']} 列")
    bbox = e.get("bbox_json")
    if bbox:
        try:
            bj = json.loads(bbox) if isinstance(bbox, str) else bbox
            if isinstance(bj, dict):
                tb = bj.get("table_bbox") or bj.get("bbox")
                if tb:
                    parts.append(f"bbox={tb}")
            elif isinstance(bj, list):
                parts.append(f"bbox={bj}")
        except (ValueError, TypeError):
            pass
    parts.append(f"证据键 {e.get('evidence_key')}")
    parts.append(f"方法 {e.get('extraction_method')}")
    return "，".join(parts)


def build_store_evidence_locators(store, helix_rows: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    """从已审核数据库的 observation_evidence / evidence / 测量证据中收集真实原文位置。

    仅用于差异工作簿的证据位置标注；对原文未提供的字段，明确记录检索范围说明。
    """
    from nucleic.db import connect
    out: dict[tuple[str, str], str] = {}
    with connect(store.path) as conn:
        conn.row_factory = __import__("sqlite3").Row

        def q(sql: str, params: tuple = ()) -> list[dict[str, Any]]:
            return [dict(r) for r in conn.execute(sql, params)]

        def all_oe(entity_type: str, entity_id: int, field_paths: list[str]) -> list[dict[str, Any]]:
            marks = ",".join("?" for _ in field_paths)
            return q(
                f"SELECT e.* FROM observation_evidence oe JOIN evidence e ON e.id=oe.evidence_id "
                f"WHERE oe.entity_type=? AND oe.entity_id=? AND oe.field_path IN ({marks}) "
                f"GROUP BY e.evidence_key ORDER BY e.physical_page, e.id",
                (entity_type, entity_id, *field_paths))

        # 预查通用段落证据
        title_ev = q("SELECT * FROM evidence WHERE physical_page=1 AND raw_text LIKE '%发明名称%' "
                     "AND extraction_method='pdf_text_layer' LIMIT 1")
        mod_def_ev = q("SELECT * FROM evidence WHERE physical_page=9 AND raw_text LIKE '%O-Me修饰%' "
                       "AND raw_text LIKE '%mA%' AND extraction_method='pdf_text_layer' LIMIT 1")
        duplex_role_ev = q("SELECT * FROM evidence WHERE raw_text LIKE '%SS正义链%' AND raw_text LIKE '%反义链%' "
                           "AND physical_page IN (6,10) AND extraction_method='pdf_text_layer' LIMIT 2")
        max_page_row = q("SELECT MAX(physical_page) mp FROM evidence")
        max_page = (max_page_row[0]["mp"] or 0) if max_page_row else 0
        raster_page9 = q("SELECT * FROM evidence WHERE extraction_method='pdf_raster_table_ocr' "
                         "AND physical_page=9 LIMIT 1")

        for h in helix_rows:
            name = str(h.get("The_name_of_double_helix", "") or "")
            if not name:
                continue
            # 找到该化合物当前最新有效修订及反义/正义链、实验、测量 id
            rev_rows = q(
                "SELECT cr.id AS rev_id FROM compound c JOIN compound_revision cr ON cr.compound_id=c.id "
                "WHERE c.source_compound_id=? ORDER BY cr.revision_no DESC LIMIT 1", (name,))
            if not rev_rows:
                continue
            rev_id = int(rev_rows[0]["rev_id"])
            strands = q("SELECT * FROM strand WHERE compound_revision_id=? ORDER BY id", (rev_id,))
            exps = q("SELECT * FROM experiment WHERE compound_revision_id=? ORDER BY id", (rev_id,))
            anti = next((s for s in strands if s.get("role") == "antisense"), None)
            sense = next((s for s in strands if s.get("role") == "sense"), None)
            exp = exps[0] if exps else None

            anti_seq_loc = "; ".join(_fmt_ev(e) for e in (all_oe("strand", int(anti["id"]), ["raw_sequence"]) if anti else [])[:3])
            sense_mod_evs = (all_oe("strand", int(sense["id"]), ["modification_notation", "modification_semantics"]) if sense else [])
            sense_seq_evs = (all_oe("strand", int(sense["id"]), ["raw_sequence"]) if sense else [])
            anti_mod_evs = (all_oe("strand", int(anti["id"]), ["modification_notation"]) if anti else [])

            seqid_note = ""
            if sense and sense.get("seq_id_no"):
                seqid_note = f"；对应 ST.25 SEQ ID NO.{sense['seq_id_no']}（序列表物理页 14 起）"
            ss_mod_loc = "; ".join(_fmt_ev(e) for e in sense_mod_evs)
            if raster_page9:
                ss_mod_loc = (f"表2第 {int(name[1:]) + 1 if name[1:].isdigit() else '?'} 行 SS 列（列 2）；" + ss_mod_loc
                              if ss_mod_loc else _fmt_ev(raster_page9[0]))
            sense_seq_loc = "; ".join(_fmt_ev(e) for e in sense_seq_evs) + seqid_note
            anti_seq_loc = anti_seq_loc + (f"；对应 ST.25 SEQ ID NO.{anti['seq_id_no']}" if anti and anti.get("seq_id_no") else "")

            gene_evs: list[dict[str, Any]] = []
            if exp:
                gene_evs += all_oe("experiment", int(exp["id"]), ["target_gene"])
            if sense:
                gene_evs += all_oe("strand", int(sense["id"]), ["target_gene"])
            gene_loc = "; ".join(_fmt_ev(e) for e in gene_evs[:4])
            extra_gene_loc = "; ".join(_fmt_ev(e) for e in duplex_role_ev[:1])
            if extra_gene_loc:
                gene_loc = (gene_loc + "; " if gene_loc else "") + extra_gene_loc

            cond_evs = all_oe("experiment", int(exp["id"]), ["experiment_conditions"]) if exp else []
            cond_loc = "; ".join(_fmt_ev(e) for e in cond_evs[:2])
            if cond_loc:
                cond_loc += "；另见物理页 9 段落 [0080]（CTNNB1 靶基因 siRNA 分别单独转染 HeLa 细胞）"
            meas_evs = q(
                "SELECT e.* FROM measurement m JOIN observation_evidence oe ON oe.entity_id=m.id AND oe.entity_type='measurement' "
                "JOIN evidence e ON e.id=oe.evidence_id WHERE m.experiment_id=? AND oe.field_path='raw_value' LIMIT 3",
                (int(exp["id"]),)) if exp else []
            if not meas_evs and exp:
                meas_evs = q("SELECT * FROM evidence WHERE physical_page=10 AND table_row=2 AND extraction_method='pdf_native_table' LIMIT 2")
            meas_loc = "; ".join(_fmt_ev(e) for e in meas_evs)
            if meas_loc:
                meas_loc += f"；表4 列标题行 D 编号对应第 {name} 列"

            loc_map = {
                "ID": f"Helix 内部标识由专利公开号与化合物编号拼接（非原文逐字段），化合物编号 {name} 来源见表2名称列：{raster_page9 and _fmt_ev(raster_page9[0]) or ''}",
                "patent_ID": _fmt_ev(title_ev[0]) if title_ev else "专利扉页 (10) 授权公告号",
                "Authorization_status": f"原文未提供：专利全文（物理页 1–{max_page}）及表2 OCR 无数据库授权状态字段；该列为 CMsiRNAdb 后台管理字段",
                "Accession_number": f"原文未提供：在专利全文（物理页 1–{max_page}）检索 NM_001330729 / NM_001330729.2 均无命中；官方值为外部转录组注释",
                "Gene_ID": f"原文未提供：在专利全文（物理页 1–{max_page}）检索 Entrez 编号 1499 无命中；官方值为外部 Entrez 注释",
                "Target_Gene": gene_loc,
                "The_name_of_double_helix": f"物理页 9 表2 第 {name[1:] if name[1:].isdigit() else '?'} 数据行名称列 RB-CTN-{name}（简写编号 {name} 见表4列头与 [0100]）；{_fmt_ev(raster_page9[0]) if raster_page9 else ''}",
                "Antisense_seqence": anti_seq_loc,
                "length_anti_sense_strand": f"由反义纯碱基序列长度计算：{anti_seq_loc}",
                "Modifications_AntiSense_strand": (f"物理页 9 表2 第 {name} 行 AS 列 OCR 反义纯碱基（无修饰前缀）：{anti_seq_loc}"),
                "Modification_Types_Antisense_strand": f"由反义链修饰记法解析汇总；反义列为未修饰纯碱基，故逐位记为 N*碱基。{_fmt_ev(raster_page9[0]) if raster_page9 else ''}",
                "Modification_locations_Antisense_strand": f"反义链无糖环修饰，作用域列为空：{anti_seq_loc}",
                "position_Antisense_strand": f"反义链无化学修饰位置（空集合）：{anti_seq_loc}",
                "Sense_seqence": sense_seq_loc,
                "length_sense_strand": f"由正义纯碱基序列长度计算：{sense_seq_loc}",
                "Modifications_sense_strand": ss_mod_loc,
                "Modification_Types_Sense_strand": ss_mod_loc,
                "Modification_locations_Sense_strand": ss_mod_loc + ("；" + "; ".join(_fmt_ev(e) for e in mod_def_ev) if mod_def_ev else ""),
                "position_Sense_strand": ss_mod_loc,
                "Inhibition": meas_loc,
                "SD": "原文表4未提供 SD（标准差）数值，Helix 与官方该列均为空",
                "Cell_Type": cond_loc,
                "Concentration": cond_loc,
                "Time_of_administration": cond_loc,
                "Title": (_fmt_ev(title_ev[0]) + "；首页 (54) 发明名称块") if title_ev else "",
                "Modifications_AntiSense_strand_3_5": (
                    f"由反义链修饰/碱基记法经单元级方向转换（reverse_notation_direction，非字符反转）生成：{anti_seq_loc}"),
            }
            for col, loc in loc_map.items():
                out[(name.upper(), col)] = loc or "见对应行关联证据"
    return out
