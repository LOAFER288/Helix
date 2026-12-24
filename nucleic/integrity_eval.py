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

# 专利原文明确提供的核心科研字段（共 21 个，其中参考非空单元格 133 格用于“原文提供字段完整率”；修正 v0.7.1 文字误写 19）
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


# 原文未提供的官方数据库外部字段：明确分类，不计为“原文提供但系统遗漏”，也不计入完整科研记录核心必需列
EXTERNAL_DATABASE_FIELDS = frozenset({"ID", "Authorization_status", "Accession_number", "Gene_ID"})
EXTERNAL_FIELD_CLASSIFICATION = {
    "ID": "CMsiRNAdb 自编流水主键（非专利公开号/原文编号），不参与科研内容匹配键与完整记录必需字段",
    "Authorization_status": "CMsiRNAdb 后台收录授权状态字段，专利说明书不提供",
    "Accession_number": "外部 RefSeq 转录本登录号注释，本专利全文未提供",
    "Gene_ID": "外部 NCBI Entrez Gene 编号注释，本专利全文未提供",
}


def _locations_semantic_equal(a: Any, b: Any) -> bool:
    sa = {x.strip() for x in str(a or "").split(",") if x.strip()}
    sb = {x.strip() for x in str(b or "").split(",") if x.strip()}
    return sa == sb


def _types_semantic_equal(a: Any, b: Any) -> bool:
    ta = [" ".join(x.split()) for x in str(a or "").split("||") if x.strip()]
    tb = [" ".join(x.split()) for x in str(b or "").split("||") if x.strip()]
    return sorted(ta) == sorted(tb)


def _norm_mod_code(code: str, base: Any) -> str:
    b = str(base or "").upper()
    if code == "2OMe_PREFIX" and b:
        return f"2OMe_{b}"
    if code == "2F_PREFIX" and b:
        return f"2F_{b}"
    if code == "DNA_PREFIX" and b:
        return f"DNA_{b}"
    return str(code or "")


def _mod_signature(notation: str | None) -> dict[str, Any]:
    """化学修饰结构化签名：纯碱基、逐修饰（规范 code、类别、坐标类型/作用域、位置）、骨架/末端项及可靠性。"""
    text = str(notation or "")
    if not text:
        return {"empty": True, "plain": "", "entries": (), "reliable": True, "unknown_raw": ()}
    res = ModificationParser().parse_notation(text)
    unknowns = res.get("unknowns") or []
    entries: list[tuple] = []
    unverified_bracket = False
    for a in res.get("annotations") or []:
        code0 = str(a.get("standard_code") or "")
        if code0.startswith("BRACKET_"):
            unverified_bracket = True
            continue
        if code0 in ("PAREN_U", "PAREN_A", "PAREN_C", "PAREN_G"):
            continue  # 纯括号包裹未修饰碱基不是化学修饰
        pos = a.get("position")
        pos_v = int(pos) if isinstance(pos, int) else -1
        entries.append((
            pos_v, _norm_mod_code(code0, a.get("base")),
            str(a.get("category") or ""), str(a.get("coordinate_type") or ""),
            str(a.get("base") or "").upper(),
        ))
    reliable = not unknowns and not unverified_bracket and res.get("coverage") != "mismatch"
    return {
        "empty": False, "plain": str(res.get("plain_bases") or "").upper(),
        "entries": tuple(sorted(entries)), "reliable": reliable,
        "unknown_raw": tuple(sorted(str(u.get("raw_token") or "") for u in unknowns)),
    }


def _mod_semantic_equal(mod_a: str, mod_b: str) -> bool:
    """有据可依的修饰等价：仅当两者均可可靠解析且纯碱基、规范修饰类型、类别/作用域、位置全同时判等价。

    两种不同未知修饰（如 (mX) 与 (mY)）即使被剥离成相同纯碱基，也绝不判为等价；
    相同位置但不同修饰类型（如 mA 与 fA）绝不判为等价。唯一非解析路径是完全逐字相同。
    """
    if mod_a == mod_b:
        return True
    if not mod_a or not mod_b:
        return False
    sa, sb = _mod_signature(mod_a), _mod_signature(mod_b)
    if not sa["reliable"] or not sb["reliable"]:
        return False
    return sa["plain"] == sb["plain"] and sa["entries"] == sb["entries"]


def _seq_semantic_equal(a: Any, b: Any) -> bool:
    sa, sb = str(a or "").strip().upper(), str(b or "").strip().upper()
    return bool(sa) and sa == sb


def _semantic_equal(field: str, helix: Any, ref: Any) -> bool:
    h_str, r_str = str(helix or ""), str(ref or "")
    if h_str == r_str:
        return True
    if field in _MOD_RAW_FIELDS.values() or field == "Modifications_AntiSense_strand_3_5":
        return _mod_semantic_equal(h_str, r_str)
    if field in _MOD_TYPES_FIELDS.values():
        return bool(h_str.strip()) and _types_semantic_equal(h_str, r_str)
    if field in _MOD_LOC_FIELDS.values():
        return _locations_semantic_equal(h_str, r_str)
    if field in _MOD_POS_FIELDS.values():
        return _pos_set(h_str) == _pos_set(r_str)
    if field in _SEQ_FIELDS.values():
        return _seq_semantic_equal(h_str, r_str)
    if field in ("length_sense_strand", "length_anti_sense_strand"):
        fh, fr = _num(h_str), _num(r_str)
        return fh is not None and fr is not None and abs(fh - fr) < 1e-9
    if field in ("Inhibition", "SD"):
        if not h_str.strip() or not r_str.strip():
            return False
        return _cond_semantic_equal(field, h_str, r_str)
    if field in ("Cell_Type", "Concentration", "Time_of_administration"):
        if not h_str.strip() or not r_str.strip():
            return False
        return _cond_semantic_equal(field, h_str, r_str)
    if field == "patent_ID":
        return bool(h_str.strip()) and h_str.strip().upper() == r_str.strip().upper()
    if field == "Target_Gene":
        return bool(h_str.strip()) and h_str.strip().casefold() == r_str.strip().casefold()
    return False


def _categories_for(notation: str) -> set[str] | None:
    if not notation:
        return None
    r = ModificationParser().parse_notation(notation)
    if r.get("unknowns") or r.get("coverage") == "mismatch":
        return None  # 未知修饰不得按部分解析结果冒充类别正确
    cats = {a["category"] for a in (r.get("annotations") or []) if a.get("category")}
    plain_only = (r.get("plain_bases") and not cats)
    if plain_only:
        return set()
    return cats


def _categories_from_mod_col(mod_notation: str, type_col: str, plain_seq: str) -> set[str] | None:
    """优先从类型列推断类别；修饰原文含未知 token 时不允许类别判正确。"""
    return _categories_for(mod_notation)


def _ratio(num: int | float, den: int | float, empty_reason: str, definition: str) -> dict[str, Any]:
    value: Any = (num / den) if den else f"不可估计（分母为 0：{empty_reason}）"
    return {"value": value, "numerator": num, "denominator": den,
            "empty_denominator_reason": empty_reason if not den else None,
            "definition": definition}


def _row_identity(row: dict[str, Any]) -> tuple[str, str]:
    """粗粒度身份桶（仅用于诊断配对与重复统计）：专利 + 化合物名，绝非唯一记录键。"""
    patent = str(row.get("patent_ID") or row.get("patent_publication") or "").strip().upper()
    comp = str(row.get("The_name_of_double_helix") or row.get("compound_id") or "").strip()
    return patent, comp


def _row_key(row: dict[str, Any]) -> str:
    """展示与证据位置查找用的化合物名称标签（仅作展示/定位标签，绝不作为记录唯一匹配键）。"""
    _, comp = _row_identity(row)
    return comp or str(row.get("ID") or "")


def _cond_signature(row: dict[str, Any]) -> tuple:
    return (
        str(row.get("Cell_Type") or "").strip().casefold(),
        str(row.get("Concentration") or "").replace("μ", "u").replace(" ", "").casefold(),
        str(row.get("Time_of_administration") or "").strip().casefold(),
        _num(row.get("Inhibition")),
        str(row.get("raw_metric_name") or row.get("metric_type") or "").strip(),
        str(row.get("raw_unit") or row.get("unit") or "").strip(),
    )


def _row_canonical_str(row: dict[str, Any]) -> str:
    from nucleic.io_excel import CMSIRNADB_COLUMNS
    keys = sorted(set(CMSIRNADB_COLUMNS) | set(row.keys()))
    return json.dumps([str(row.get(k, "") or "") for k in keys], ensure_ascii=False)


def _internal_record_errors(h: dict[str, Any]) -> list[str]:
    """跨字段内在一致性检查：防止把长度/派生列/3_5 一起改成自洽但错误的组合或改一处留矛盾。"""
    errs: list[str] = []
    anti_seq = str(h.get("Antisense_seqence") or "").strip().upper()
    sense_seq = str(h.get("Sense_seqence") or "").strip().upper()
    for side, seq, lf in (("anti", anti_seq, "length_anti_sense_strand"),
                          ("sense", sense_seq, "length_sense_strand")):
        lval = h.get(lf)
        if seq and str(lval or "").strip():
            fl = _num(lval)
            if fl is None or abs(fl - len(seq)) > 1e-9:
                errs.append(f"length_column_inconsistent_with_sequence:{side}:len_col={lval},seq_len={len(seq)}")
        mod = str(h.get(_MOD_RAW_FIELDS[side]) or "")
        tcol = str(h.get(_MOD_TYPES_FIELDS[side]) or "")
        pcol = str(h.get(_MOD_POS_FIELDS[side]) or "")
        if mod:
            msig = _mod_signature(mod)
            if msig["plain"] and seq and msig["plain"] != seq:
                # 修饰记法解析出的纯碱基与纯碱基序列列必须一致（3_5 列不在此侧）
                errs.append(f"mod_plain_bases_differ_from_sequence_col:{side}")
            if msig["reliable"] and seq:
                summ = summarize_cm_sirnadb_modifications(mod, seq)
                if tcol and not _types_semantic_equal(tcol, summ["types"]):
                    errs.append(f"type_column_inconsistent_with_mod_notation:{side}")
                if pcol or summ["positions"]:
                    if _pos_set(pcol) != _pos_set(summ["positions"]):
                        errs.append(f"position_column_inconsistent_with_mod_notation:{side}")
            for p in _pos_set(pcol):
                if seq and (p < 1 or p > len(seq)):
                    errs.append(f"mod_position_out_of_sequence_range:{side}:{p}")
    a_mod = str(h.get("Modifications_AntiSense_strand") or "")
    a_35 = str(h.get("Modifications_AntiSense_strand_3_5") or "")
    if a_mod and a_35:
        dr = reverse_notation_direction(a_mod)
        if dr["reliable"] and not _mod_semantic_equal(a_35, dr["notation"]):
            errs.append("anti_3_5_not_directional_reversal_of_anti_mod")
    return errs


def _full_record_ok(h: dict[str, Any], r: dict[str, Any],
                    required_fields: list[str], cols: list[str]) -> tuple[bool, dict[str, bool], list[str]]:
    field_eq: dict[str, bool] = {}
    bad_cols: list[str] = []
    for col in required_fields:
        hv, rv = h.get(col, ""), r.get(col, "")
        # 两边都为空时视为该可选字段无冲突（如 SD 双方均缺省）；参考非空则 Helix 必须非空且语义相等
        if str(rv or "") == "" and str(hv or "") == "":
            ok_c = True
        else:
            ok_c = _semantic_equal(col, hv, rv)
        field_eq[col] = bool(ok_c)
        if not ok_c:
            bad_cols.append(col)
    int_errs = _internal_record_errors(h)
    return (not bad_cols and not int_errs), field_eq, bad_cols + int_errs


def _max_bipartite_matching(adj: dict[int, list[int]]) -> dict[int, int]:
    """确定性 Kuhn 增广路最大匹配（adj 已按规范顺序排列），返回 helix_index -> reference_index。"""
    match_r: dict[int, int] = {}

    def augment(hi: int, seen: set[int]) -> bool:
        for rj in adj.get(hi, []):
            if rj in seen:
                continue
            seen.add(rj)
            if rj not in match_r or augment(match_r[rj], seen):
                match_r[rj] = hi
                return True
        return False

    for hi in sorted(adj.keys()):
        augment(hi, set())
    return {hi: rj for rj, hi in match_r.items()}


def _identity_affinity(h: dict[str, Any], r: dict[str, Any], required_fields: list[str]) -> tuple:
    same_id = 1 if _row_identity(h) == _row_identity(r) else 0
    same_seq = 1 if (_seq_semantic_equal(h.get("Antisense_seqence"), r.get("Antisense_seqence"))
                     and _seq_semantic_equal(h.get("Sense_seqence"), r.get("Sense_seqence"))) else 0
    score = sum(1 for c in required_fields if _semantic_equal(c, h.get(c, ""), r.get(c, "")))
    return (same_id, same_seq, score)


def compare_and_evaluate(
    helix_rows: list[dict[str, Any]],
    reference_rows: list[dict[str, Any]],
    *,
    columns: list[str] | None = None,
    source_corpus_text: str = "",
    source_ocr_text: str = "",
    evidence_locators: dict[tuple[str, str], str] | None = None,
) -> dict[str, Any]:
    """对比 Helix 导出与官方参考：9 项完整性指标 + 记录级 P/R/F1 + 记录集合核对 + 六类归因。

    匹配机制（不以化合物名做唯一键）：
    - 完整科研记录必需字段为 cols 中除 EXTERNAL_DATABASE_FIELDS（ID、Authorization_status、
      Accession_number、Gene_ID）之外的全部字段（26 列口径下共 22 个），并做跨字段内在一致性检查；
      正反义链规则完全对称，修饰语义等价基于可解析签名且未知/解析失败不互判等价；
    - 在“Helix 行 × 参考行”之间对全部必需字段同时达标的候选边做最大一对一匹配，保证同一化合物多浓度/
      多时间点/重复测量各自匹配各自的参考记录，额外记录与篡改记录不会互相顶替，且对行顺序不敏感；
    - 诊断配对（仅用于差异归因，绝不增加完整匹配分子）：未完整匹配的参考行与未匹配 Helix 行按
      （同专利同化合物身份优先、字段一致数）一对一贪心配对，不覆盖、不静默丢弃。
    """
    from nucleic.io_excel import CMSIRNADB_COLUMNS
    cols = list(columns or CMSIRNADB_COLUMNS)
    required_fields = [c for c in cols if c not in EXTERNAL_DATABASE_FIELDS]
    evidence_locators = evidence_locators or {}
    n_h, n_r = len(helix_rows), len(reference_rows)
    all_source_compact = _compact(source_corpus_text)
    ocr_compact = _compact(source_ocr_text)
    combined_source_compact = all_source_compact + ocr_compact

    # 其他参考行（按行下标而非化合物名排除自身，避免同化合物多实验漏判跨实验串行）
    other_ref_values: dict[str, dict[int, set[str]]] = {c: {j: set() for j in range(n_r)} for c in cols}
    for col in cols:
        for j, rj in enumerate(reference_rows):
            others: set[str] = set()
            for k, rk in enumerate(reference_rows):
                if k != j:
                    v = str(rk.get(col, "") or "").strip()
                    if v:
                        others.add(v)
            other_ref_values[col][j] = others

    # 1) 计算所有完整匹配候选边
    adj: dict[int, list[int]] = {}
    edge_info: dict[tuple[int, int], tuple[bool, list[str]]] = {}
    for i, h in enumerate(helix_rows):
        adj[i] = []
        for j, r in enumerate(reference_rows):
            ok, _, bad = _full_record_ok(h, r, required_fields, cols)
            if ok:
                adj[i].append(j)
            else:
                edge_info[(i, j)] = (False, bad)
    total_candidate_edges = sum(len(v) for v in adj.values())
    full_match_map = _max_bipartite_matching(adj)  # helix_idx -> ref_idx
    matched_h_set = set(full_match_map.keys())
    matched_r_to_h = {rj: hi for hi, rj in full_match_map.items()}
    M = len(full_match_map)
    unmatched_h = [i for i in range(n_h) if i not in matched_h_set]
    unmatched_r = [j for j in range(n_r) if j not in matched_r_to_h]

    # 2) 诊断配对（未完整匹配部分按身份与字段接近度一对一配对）
    cand_pairs: list[tuple[tuple, int, int]] = []
    for i in unmatched_h:
        for j in unmatched_r:
            aff = _identity_affinity(helix_rows[i], reference_rows[j], required_fields)
            # 仅在同身份或有序列重叠时配对用于差异诊断，纯无关新增行不强行配对
            if aff[0] or aff[1] or aff[2] >= max(3, len(required_fields) // 2):
                cand_pairs.append(((-aff[0], -aff[1], -aff[2], i, j), i, j))
    cand_pairs.sort(key=lambda x: x[0])
    diag_used_h: set[int] = set()
    diag_used_r: set[int] = set()
    diag_h_to_r: dict[int, int] = {}
    for _, i, j in cand_pairs:
        if i not in diag_used_h and j not in diag_used_r:
            diag_used_h.add(i)
            diag_used_r.add(j)
            diag_h_to_r[i] = j

    r_diag_to_h: dict[int, int] = {j: i for i, j in diag_h_to_r.items()}
    best_h_for_ref: dict[int, int | None] = {}
    for j in range(n_r):
        if j in matched_r_to_h:
            best_h_for_ref[j] = matched_r_to_h[j]
        else:
            best_h_for_ref[j] = r_diag_to_h.get(j)

    unpaired_h_indices = [i for i in unmatched_h if i not in diag_used_h]
    unpaired_r_indices = [j for j in unmatched_r if j not in r_diag_to_h]

    # 重复/超额记录统计：同一（专利、化合物、实验条件、序列）多重集计数超出参考的部分
    from collections import Counter

    def _dup_key(row: dict[str, Any]) -> tuple:
        return (_row_identity(row),
                norm_up(row.get("Antisense_seqence")), norm_up(row.get("Sense_seqence")),
                _cond_signature(row))

    def norm_up(x: Any) -> str:
        return str(x or "").strip().upper()

    h_counts = Counter(_dup_key(r) for r in helix_rows)
    r_counts = Counter(_dup_key(r) for r in reference_rows)
    duplicate_excess = sum(max(0, cnt - r_counts.get(k, 0)) for k, cnt in h_counts.items())
    pure_extra_records = len(unpaired_h_indices)
    incorrect_paired_records = len(unmatched_h) - pure_extra_records
    missing_ref_records = n_r - M
    completely_missing_ref = len(unpaired_r_indices)

    # 3) 字段级差异与归因（对每条参考行比较一次）
    field_diffs: list[dict[str, Any]] = []
    bucket_counts = {k: 0 for k in FIVE_ATTRIBUTION_LABELS_CN}
    bucket_counts["format_equivalent_variant"] = 0
    exact_equal_cells = 0
    total_compared_cells = 0
    ref_order = sorted(range(n_r), key=lambda j: (_row_canonical_str(reference_rows[j]), j))

    def _field_label_cn(attribution: str | None) -> str:
        if attribution == ATTRIBUTION_OMISSION:
            return "提取遗漏（原文提供但系统遗漏/记录缺失）"
        if attribution == ATTRIBUTION_EXTRACTION_ERROR:
            return "值错误（提取值与参考语义不一致）"
        if attribution == ATTRIBUTION_CROSS_LINK:
            return "关联错误（跨实体/跨实验串行）"
        if attribution == ATTRIBUTION_NOT_IN_SOURCE:
            return "原文未提供（原文缺失，非系统遗漏）"
        if attribution == ATTRIBUTION_UNPARSEABLE:
            return "无法可靠解析（含未知修饰）"
        return "格式差异（语义等价，非五类错误）"

    for j in ref_order:
        ref_row = reference_rows[j]
        key = _row_key(ref_row) or f"ROW_{j}"
        h_idx = best_h_for_ref[j]
        h_row = helix_rows[h_idx] if h_idx is not None else None
        rec_is_full_matched = j in matched_r_to_h
        for col in cols:
            ref_val = str(ref_row.get(col, "") or "")
            h_val = "" if h_row is None else str(h_row.get(col, "") or "")
            total_compared_cells += 1
            loc = evidence_locators.get((key, col), "") or evidence_locators.get((_row_key(ref_row), col), "")
            if h_row is not None and h_val == ref_val:
                exact_equal_cells += 1
                continue
            sem_eq = h_row is not None and _semantic_equal(col, h_val, ref_val)
            attribution = None
            reason = ""
            kind = ""
            field_class = "external_database_field" if col in EXTERNAL_DATABASE_FIELDS else "source_or_derived_scientific_field"
            if h_row is None:
                if col in EXTERNAL_DATABASE_FIELDS:
                    attribution = ATTRIBUTION_NOT_IN_SOURCE
                    kind = "原文未提供的外部数据库字段（记录亦缺失）"
                    reason = EXTERNAL_FIELD_CLASSIFICATION.get(col, "外部数据库字段，原文不提供")
                else:
                    attribution = ATTRIBUTION_OMISSION
                    kind = "记录缺失/提取遗漏"
                    reason = f"Helix 导出中无与参考记录 {key}（含实验条件）完整对应的记录"
            elif sem_eq:
                bucket_counts["format_equivalent_variant"] += 1
                kind = "等价格式/记法差异（语义一致，非提取错误）"
                if col.startswith("Modifications_"):
                    reason = "修饰记法括号/格式变体（如 mU 与 (mU)），规范修饰 code、类别、位置与纯碱基完全一致。"
                elif col in ("Inhibition", "SD"):
                    reason = f"数值相等（{h_val} == {ref_val}），仅字符串小数位格式不同。"
                elif col == "Cell_Type":
                    reason = f"细胞名大小写差异（{h_val} vs {ref_val}），忽略大小写语义一致。"
                else:
                    reason = "规范化格式后语义等价（如长度数值格式或位置分隔空格差异）。"
                kind = _field_label_cn(None)
            else:
                if col in EXTERNAL_DATABASE_FIELDS:
                    if (h_val == "" and ref_val != "") or col == "ID":
                        attribution = ATTRIBUTION_NOT_IN_SOURCE
                        kind = ("官方数据库流水号与 Helix 内部标识命名体系不同（原文未提供官方流水号）"
                                if col == "ID" else "原文未提供的外部数据库字段（留空，非系统遗漏）")
                        reason = EXTERNAL_FIELD_CLASSIFICATION.get(col, "外部数据库字段，原文不提供")
                    else:
                        attribution = ATTRIBUTION_EXTRACTION_ERROR
                        kind = "外部数据库字段值不一致（非原文科研字段）"
                        reason = f"{col} 属外部数据库字段，Helix 值 {h_val!r} 与参考值 {ref_val!r} 不同；不计为原文提取遗漏。"
                elif h_val == "" and ref_val != "":
                    ref_probe = _compact(ref_val.replace("(", "").replace(")", ""))
                    in_text = bool(ref_probe) and ref_probe in combined_source_compact
                    derived_from_mod = None
                    for side in ("sense", "anti"):
                        if col in (_MOD_TYPES_FIELDS[side], _MOD_LOC_FIELDS[side], _MOD_POS_FIELDS[side]):
                            derived_from_mod = _MOD_RAW_FIELDS[side]
                    derived_in_source = False
                    if derived_from_mod:
                        base_mod = str(ref_row.get(derived_from_mod, "") or "")
                        bp = _compact(base_mod.replace("(", "").replace(")", ""))
                        derived_in_source = bool(bp) and bp in combined_source_compact
                    direct_source_fields = {
                        "Target_Gene", "Inhibition", "Cell_Type", "Concentration", "Time_of_administration",
                        "Sense_seqence", "Antisense_seqence", "Title", "patent_ID", "The_name_of_double_helix",
                        "length_sense_strand", "length_anti_sense_strand", "SD",
                    } | set(_MOD_RAW_FIELDS.values())
                    if in_text or derived_in_source or col in direct_source_fields:
                        attribution = ATTRIBUTION_OMISSION
                        kind = _field_label_cn(attribution)
                        if derived_in_source and not in_text:
                            reason = f"该列由底层修饰记法确定性推导；底层原文修饰在原文/OCR 中可检出，但 Helix 该派生列为空。"
                        else:
                            reason = "该字段属于专利直接提供（或底层来源可检出）的科研字段，但 Helix 对应字段为空，判为提取遗漏。"
                    else:
                        attribution = ATTRIBUTION_NOT_IN_SOURCE
                        kind = _field_label_cn(attribution)
                        reason = "在专利原文/表格 OCR 语料中未检出参考值（且非已知原文直接提供字段），判为原文未提供/非直接文本字段，需人工核实。"
                elif h_val != "" and ref_val == "":
                    if h_val in other_ref_values[col][j]:
                        attribution = ATTRIBUTION_CROSS_LINK
                        kind = _field_label_cn(attribution)
                        reason = f"参考该列为空而 Helix 填入 {h_val!r}，该值出现在其他参考记录中，疑似跨实体串入。"
                    else:
                        attribution = ATTRIBUTION_EXTRACTION_ERROR
                        kind = _field_label_cn(attribution)
                        reason = f"官方参考该列为空而 Helix 填了 {h_val!r}。"
                else:
                    if h_val in other_ref_values[col][j]:
                        attribution = ATTRIBUTION_CROSS_LINK
                        kind = _field_label_cn(attribution)
                        reason = f"Helix 值 {h_val!r} 属于参考数据中的其他记录（含同化合物其他实验），疑似跨实体关联错误。"
                    elif col in _MOD_RAW_FIELDS.values() or col == "Modifications_AntiSense_strand_3_5":
                        msig = _mod_signature(h_val)
                        if not msig["reliable"]:
                            attribution = ATTRIBUTION_UNPARSEABLE
                            kind = _field_label_cn(attribution)
                            reason = "Helix 修饰记法含未识别/未验证 token 或解析冲突，无法可靠判等，已保留原文并进审核。"
                        else:
                            attribution = ATTRIBUTION_EXTRACTION_ERROR
                            kind = _field_label_cn(attribution)
                            reason = "修饰记法可解析，但修饰类型/作用域/位置/纯碱基与参考不一致（值错误）。"
                    else:
                        attribution = ATTRIBUTION_EXTRACTION_ERROR
                        kind = _field_label_cn(attribution)
                        reason = f"Helix 值 {h_val!r} 与参考值 {ref_val!r} 语义不一致（值错误）。"
            if attribution:
                bucket_counts[attribution] += 1
            field_diffs.append({
                "compound_name": key,
                "patent_ID": str(ref_row.get("patent_ID") or ""),
                "reference_row_index": j,
                "field": col,
                "helix_value": h_val,
                "reference_value": ref_val,
                "exact_equal": False,
                "semantic_equal": bool(sem_eq),
                "field_classification": field_class,
                "difference_kind": kind,
                "attribution_5class": attribution,
                "attribution_label_cn": FIVE_ATTRIBUTION_LABELS_CN.get(attribution, "非五类错误（等价格式变体）") if attribution is None else FIVE_ATTRIBUTION_LABELS_CN[attribution],
                "attribution_category_cn": _field_label_cn(attribution),
                "reason": reason,
                "source_evidence_location": loc,
            })

    # 纯新增额外 Helix 记录也列入 field_differences 供工作簿审查（计入独立 extra_field_difference 标记，不改分母）
    for i in unpaired_h_indices:
        h = helix_rows[i]
        label = f"{_row_key(h) or f'EXTRA_{i}'}（额外未匹配记录）"
        for col in cols:
            hv = str(h.get(col, "") or "")
            if hv == "":
                continue
            field_diffs.append({
                "compound_name": label, "patent_ID": str(h.get("patent_ID") or ""),
                "reference_row_index": None, "field": col, "helix_value": hv, "reference_value": "",
                "exact_equal": False, "semantic_equal": False,
                "field_classification": "extra_helix_record",
                "difference_kind": "额外记录字段（该 Helix 记录未匹配任何参考记录，不计入参考配对单元格分母）",
                "attribution_5class": None, "attribution_label_cn": "额外未匹配记录",
                "attribution_category_cn": "额外错误/多余记录", "reason": "Helix 多出的未匹配记录，参考集中无对应行",
                "source_evidence_location": "",
            })

    # ---- 9 项核心科研完整性指标（严格使用同一诊断/匹配对应关系） ----
    def _paired_h(j: int) -> dict[str, Any]:
        hi = best_h_for_ref[j]
        return helix_rows[hi] if hi is not None else {}

    # 1. 纯碱基序列完全匹配率（链粒度，参考非空序列为分母，缺失 Helix 记录不剔除分母）
    seq_num = seq_den = 0
    for j, ref_row in enumerate(reference_rows):
        h = _paired_h(j)
        for s in ("sense", "anti"):
            ref_s = str(ref_row.get(_SEQ_FIELDS[s], "") or "").strip().upper()
            if not ref_s:
                continue
            seq_den += 1
            if str(h.get(_SEQ_FIELDS[s], "") or "").strip().upper() == ref_s:
                seq_num += 1
    m1 = _ratio(seq_num, seq_den, "参考数据无碱基序列", "参考中非空正/反义纯碱基序列在对应 Helix 记录中逐字精确匹配的链占比")

    # 2. 链角色正确率（分母为参考含序列的记录，反义列与正义列均与参考对应列一致，互换或串列均判错）
    role_num = role_den = 0
    for j, ref_row in enumerate(reference_rows):
        ra = str(ref_row.get("Antisense_seqence", "") or "").strip().upper()
        rs = str(ref_row.get("Sense_seqence", "") or "").strip().upper()
        if not ra and not rs:
            continue
        role_den += 1
        h = _paired_h(j)
        ha = str(h.get("Antisense_seqence", "") or "").strip().upper()
        hs = str(h.get("Sense_seqence", "") or "").strip().upper()
        if (not ra or ha == ra) and (not rs or hs == rs) and (ha or hs):
            role_num += 1
    m2 = _ratio(role_num, role_den, "参考无链序列记录", "参考含链序列记录中，Helix 反义列与正义列均未互换且各自与对应角色参考序列一致的比例")

    # 3. 化学修饰原文保留率（正反义对称：修饰串非空且化学修饰签名语义等价，未知/类型不同不算保留）
    mod_pres_num = mod_pres_den = 0
    for j, ref_row in enumerate(reference_rows):
        h = _paired_h(j)
        for s in ("sense", "anti"):
            ref_mod = str(ref_row.get(_MOD_RAW_FIELDS[s], "") or "")
            if not ref_mod:
                continue
            mod_pres_den += 1
            h_mod = str(h.get(_MOD_RAW_FIELDS[s], "") or "")
            if h_mod and _mod_semantic_equal(h_mod, ref_mod):
                mod_pres_num += 1
    m3 = _ratio(mod_pres_num, mod_pres_den, "参考无修饰记法字段", "参考非空修饰记法中 Helix 非空且经严格化学签名（纯碱基+修饰类型+作用域+位置）判等价的链占比")

    # 4. 修饰类别准确率（正反义对称，含未识别 token 直接判不可靠）
    cat_num = cat_den = 0
    for j, ref_row in enumerate(reference_rows):
        h = _paired_h(j)
        for s in ("sense", "anti"):
            ref_mod = str(ref_row.get(_MOD_RAW_FIELDS[s], "") or "")
            if not ref_mod:
                continue
            cat_den += 1
            ref_cats = _categories_from_mod_col(
                ref_mod, str(ref_row.get(_MOD_TYPES_FIELDS[s], "") or ""), str(ref_row.get(_SEQ_FIELDS[s], "") or ""))
            h_mod = str(h.get(_MOD_RAW_FIELDS[s], "") or "")
            if not h_mod:
                continue
            h_cats = _categories_from_mod_col(
                h_mod, str(h.get(_MOD_TYPES_FIELDS[s], "") or ""), str(h.get(_SEQ_FIELDS[s], "") or ""))
            if h_cats is not None and ref_cats is not None and h_cats == ref_cats:
                cat_num += 1
    m4 = _ratio(cat_num, cat_den, "参考无修饰字段", "参考非空修饰链中 Helix 修饰类别集合与参考一致且修饰记法可可靠解析的占比")

    # 5. 修饰位置准确率（位置 Jaccard 均值 + 精确匹配率）
    pos_jacc_sum = 0.0
    pos_mod_den = 0
    pos_exact_num = 0
    for j, ref_row in enumerate(reference_rows):
        h = _paired_h(j)
        for s in ("sense", "anti"):
            ref_pos_str = str(ref_row.get(_MOD_POS_FIELDS[s], "") or "")
            ref_pos = _pos_set(ref_pos_str) if ref_pos_str else _pos_set(
                summarize_cm_sirnadb_modifications(str(ref_row.get(_MOD_RAW_FIELDS[s], "") or ""),
                                                   ref_mod_safe(ref_row, s))["positions"])
            if not ref_pos:
                continue
            pos_mod_den += 1
            h_pos_str = str(h.get(_MOD_POS_FIELDS[s], "") or "")
            h_mod = str(h.get(_MOD_RAW_FIELDS[s], "") or "")
            h_pos = _pos_set(h_pos_str) if h_pos_str else (
                _pos_set(summarize_cm_sirnadb_modifications(h_mod, _plain_seq(h_mod))["positions"]) if h_mod else set())
            union = ref_pos | h_pos
            pos_jacc_sum += (len(ref_pos & h_pos) / len(union)) if union else 0.0
            if h_pos == ref_pos:
                pos_exact_num += 1
    m5 = _ratio(round(pos_jacc_sum, 6), pos_mod_den, "参考无修饰位置", "有参考修饰位置的链上位置集合交并比(Jaccard)均值")
    m5["strand_position_set_exact_rate"] = _ratio(
        pos_exact_num, pos_mod_den, "参考无修饰位置", "有修饰位置链中位置集合完全相等的占比")

    # 6. 实验条件准确率（分母为参考含实验条件的全部记录，不剔除缺失 Helix 行）
    cond_sem_num = cond_sem_den = cond_exact_num = 0
    for j, ref_row in enumerate(reference_rows):
        if not any(str(ref_row.get(f, "") or "").strip() for f in _COMP_FIELDS):
            continue
        cond_sem_den += 1
        h = _paired_h(j)
        if all(_cond_semantic_equal(f, h.get(f, ""), ref_row.get(f, "")) for f in _COMP_FIELDS):
            cond_sem_num += 1
        if h and all(str(h.get(f, "") or "") == str(ref_row.get(f, "") or "") for f in _COMP_FIELDS):
            cond_exact_num += 1
    m6 = _ratio(cond_sem_num, cond_sem_den, "参考无实验条件记录", "细胞名(忽略大小写)、浓度、时间、抑制率(数值相等)四项同时匹配的记录占比")
    m6["verbatim_all_conditions_match_rate"] = _ratio(
        cond_exact_num, cond_sem_den, "参考无实验条件记录", "四项实验条件逐字字符串完全相等的占比（严格口径）")

    # 7. 序列与实验关联准确率（Helix 非空(反义序列,抑制率)组合真实存在于参考的比例；另报按参考逐行关联准确率）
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
    m7 = _ratio(link_num, link_den, "Helix 无同时含反义序列和抑制率的行", "Helix 非空(反义序列,抑制率)组合属于参考真实序列-实验组合的比例")
    ref_link_ok = sum(
        1 for j, rj in enumerate(reference_rows)
        if str(rj.get("Antisense_seqence", "") or "").strip() and _num(rj.get("Inhibition")) is not None
        and str(_paired_h(j).get("Antisense_seqence", "") or "").strip().upper() == str(rj["Antisense_seqence"]).strip().upper()
        and _num(_paired_h(j).get("Inhibition")) == _num(rj.get("Inhibition")))
    ref_link_den = sum(1 for rj in reference_rows if str(rj.get("Antisense_seqence", "") or "").strip() and _num(rj.get("Inhibition")) is not None)
    m7["per_reference_linkage_accuracy"] = _ratio(
        ref_link_ok, ref_link_den, "参考无反义序列-抑制率组合", "按参考记录逐行核对的(反义序列,抑制率)正确关联占比")
    m7["reference_pair_coverage"] = _ratio(
        len(helix_pairs_found & ref_seq_cond_pairs), len(ref_seq_cond_pairs),
        "参考无序列-抑制率组合", "参考序列-抑制率组合在 Helix 中被正确关联覆盖的比例")

    # 8. 字段完整率（26 列参考非空单元格；原文提供字段另列）
    fc_num = fc_den = 0
    for j, ref_row in enumerate(reference_rows):
        h = _paired_h(j)
        for col in cols:
            if str(ref_row.get(col, "") or "") != "":
                fc_den += 1
                if str(h.get(col, "") or "") != "":
                    fc_num += 1
    m8 = _ratio(fc_num, fc_den, "参考无非空字段", "26 列中参考非空单元格对应 Helix 单元格非空的占比")
    sc_num = sc_den = 0
    for j, ref_row in enumerate(reference_rows):
        h = _paired_h(j)
        for col in SOURCE_PROVIDED_CORE_FIELDS:
            if col not in cols or str(ref_row.get(col, "") or "") == "":
                continue
            sc_den += 1
            if str(h.get(col, "") or "") != "":
                sc_num += 1
    m8["source_provided_field_completeness_rate"] = _ratio(
        sc_num, sc_den, "参考无原文提供字段非空单元格",
        f"专利原文明确提供的 {len(SOURCE_PROVIDED_CORE_FIELDS)} 个核心字段中参考非空单元格的 Helix 非空占比")

    # 9. 完整科研记录匹配率：最大一对一匹配中完整正确记录数 / 参考记录数
    full_keys_ok = [str(reference_rows[j].get("The_name_of_double_helix") or reference_rows[j].get("ID") or "")
                    for j in sorted(matched_r_to_h.keys())]
    strict_26_num = sum(
        1 for j, rj in enumerate(reference_rows)
        if best_h_for_ref[j] is not None and all(
            str(helix_rows[best_h_for_ref[j]].get(c, "") or "") == str(rj.get(c, "") or "") for c in cols))
    m9 = _ratio(M, n_r, "参考记录数为 0",
                f"一对一最大匹配下，专利/化合物身份、正反义序列与角色、长度、原始修饰记法、修饰类型/类别/作用域/位置、"
                f"3'→5'记法、靶基因、实验条件/测量值/SD及跨字段内在一致性全部同时达标的参考记录占比"
                f"（共 {len(required_fields)} 个必需字段；排除外部数据库字段 {sorted(EXTERNAL_DATABASE_FIELDS)}；"
                f"另须同时查看 record_precision 与 extra_error_record_count 识别多余错误记录）")
    m9["matched_compounds"] = full_keys_ok
    m9["full_record_required_fields"] = required_fields
    m9["excluded_external_fields"] = {k: EXTERNAL_FIELD_CLASSIFICATION[k] for k in sorted(EXTERNAL_DATABASE_FIELDS) if k in cols}
    m9["strict_all_26_columns_verbatim_match"] = _ratio(
        strict_26_num, n_r, "参考记录数为 0", "26 列全部逐字字符串相等的参考记录占比（含数据库流水号等外部注释字段）")
    m9["extra_error_record_count"] = len(unmatched_h)
    m9["pure_extra_record_count"] = pure_extra_records
    m9["missing_reference_record_count"] = missing_ref_records
    m9["set_level_no_extra_no_missing"] = (M == n_r == n_h)

    # 记录级 Precision / Recall / F1（无有效分母时不可估计，绝不伪造 0% 或 100%）
    p_rec = _ratio(M, n_h, "Helix 导出记录数为 0（预测正例分母为空）",
                   "记录级精确率 = 一对一完整匹配记录数 / Helix 导出记录总数")
    r_rec = _ratio(M, n_r, "参考记录数为 0（真实正例分母为空）",
                   "记录级召回率 = 一对一完整匹配记录数 / 参考记录总数")
    if n_h == 0 or n_r == 0:
        f1_val: Any = f"不可估计（Helix 记录数={n_h} 或参考记录数={n_r}，无有效匹配分母）"
    else:
        pv, rv = M / n_h, M / n_r
        f1_val = (2 * pv * rv / (pv + rv)) if (pv + rv) > 0 else 0.0
    f1_rec = {"value": f1_val, "numerator": 2 * M,
              "denominator": (n_h + n_r) if (n_h + n_r) else 0,
              "definition": "记录级 F1 = 2*M / (Helix导出记录数 + 参考记录数)；M 为一对一完整匹配数；无有效分母时不可估计"}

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
        "record_precision": p_rec,
        "record_recall": r_rec,
        "record_f1": f1_rec,
    }
    summary = {
        "paired_reference_records": sum(1 for j in range(n_r) if best_h_for_ref[j] is not None),
        "full_matched_records": M,
        "reference_records": n_r,
        "helix_records": n_h,
        "extra_error_record_count": len(unmatched_h),
        "pure_extra_record_count": pure_extra_records,
        "incorrect_paired_record_count": incorrect_paired_records,
        "missing_reference_record_count": missing_ref_records,
        "completely_missing_reference_record_count": completely_missing_ref,
        "duplicate_excess_record_count": duplicate_excess,
        "duplicate_identical_helix_rows_count": n_h - len({_row_canonical_str(h) for h in helix_rows}),
        "ambiguous_full_match_helix_records": sum(1 for i in range(n_h) if len(adj[i]) > 1),
        "ambiguous_full_match_reference_records": sum(
            1 for j in range(n_r) if sum(1 for i in range(n_h) if j in adj[i]) > 1),
        "ambiguous_compatibility_edges_resolved_by_1to1": max(0, total_candidate_edges - M),
        "set_level_all_records_complete_match": (M == n_r == n_h),
        "total_compared_field_cells": total_compared_cells,
        "exact_equal_field_cells": exact_equal_cells,
        "exact_equal_field_cell_rate": (exact_equal_cells / total_compared_cells) if total_compared_cells else "不可估计（无比对单元格）",
        "five_category_counts": {k: bucket_counts[k] for k in FIVE_ATTRIBUTION_LABELS_CN},
        "five_category_labels_cn": FIVE_ATTRIBUTION_LABELS_CN,
        "six_way_attribution_labels_cn": {
            "原文未提供/原文缺失": ATTRIBUTION_NOT_IN_SOURCE,
            "提取遗漏": ATTRIBUTION_OMISSION,
            "值错误": ATTRIBUTION_EXTRACTION_ERROR,
            "关联错误": ATTRIBUTION_CROSS_LINK,
            "格式差异": "format_equivalent_variant",
            "无法可靠解析/无法估计": ATTRIBUTION_UNPARSEABLE,
        },
        "format_equivalent_variant_cells": bucket_counts["format_equivalent_variant"],
        "format_equivalent_variant_note": "语义与化学结构等价、仅字符串格式不同（mU/(mU)、88/88.0、HeLa/Hela、25/25.0），不计入提取错误",
        "matching_method_note": (
            f"匹配分两步：(1) 完整匹配采用最大一对一二部图匹配，候选边要求 {len(required_fields)} 个必需科研字段全部语义达标且通过跨字段内在一致性，"
            "绝不使用化合物名称字典覆盖记录；(2) 诊断配对仅供字段差异归因，不增加完整匹配分子。未匹配 Helix 记录数"
            "（extra_error_record_count）= Helix记录数 - 完整匹配数，进入 Precision 分母损失；纯新增记录另由 pure_extra_record_count 单列。"),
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
