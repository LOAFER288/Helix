"""BR-R0 独立人工设计评测用例（带手算预期答案，不依赖新版评测器输出生成）。

每个用例的 expected 字段均为依据 identity-v0.8.1 / br-eval-v0.8.1 规则手工推导，
legacy_p0 标注旧版 v0.8.0 评测器会暴露的错误指标。
"""

from __future__ import annotations

import copy
from typing import Any


def rec(compound: str, seq: str = "", *, pub: str = "P1", annotation_id: str = "",
        record_id: str = "", role: str = "antisense", strand: str = "antisense",
        page: int = 9, table: str = "T1", row: int = 1, col: int = 1,
        mods: list[dict[str, Any]] | None = None, sense: str = "", antisense: str = "",
        cell: str = "HeLa", conc: str = "100 nM", time: str = "48 h",
        metric: str = "inhibition_pct", value: str = "88", unit: str = "%",
        gene: str = "CTNNB1", association: str = "confirmed",
        field_status: dict[str, str] | None = None,
        verification_status: str = "", direction: str = "5to3",
        duplex_pair: str = "paired") -> dict[str, Any]:
    sequence: dict[str, Any] = {}
    if seq:
        sequence[strand] = {"raw": seq, "normalized": seq, "role": role,
                            "direction": direction, "modifications": mods or [],
                            "raw_mod_notation": ""}
    if sense:
        sequence["sense"] = {"raw": sense, "normalized": sense, "role": "sense",
                             "direction": direction, "modifications": []}
    if antisense:
        sequence["antisense"] = {"raw": antisense, "normalized": antisense, "role": "antisense",
                                 "direction": direction, "modifications": []}
    if sequence:
        sequence["duplex_pair"] = duplex_pair
    return {
        "record_id": record_id or f"{pub}:{compound}",
        "annotation_id": annotation_id or f"A:{pub}:{compound}",
        "publication": pub, "compound_id": compound, "compound_scope": pub,
        "seq_id_no": "", "strand_slot": "duplex" if (sense or antisense) else "strand#0",
        "identity_granularity": "record",
        "evidence": {"physical_page": page, "table_id": table,
                     "table_row": row, "table_col": col, "evidence_key": f"ev:{pub}:{compound}:{row}:{col}"},
        "sequence": sequence,
        "target_gene": gene,
        "experiment": {"experiment_id": f"E:{compound}", "cell_line_raw": cell,
                       "concentration_raw": conc, "time_raw": time},
        "measurement": {"measurement_id": f"M:{compound}", "metric_type": metric,
                        "raw_value": value, "raw_unit": unit},
        "association": {"status": association},
        "field_status": field_status or {},
        "verification_status": verification_status,
        "modification_status": "reported" if mods else "not_reported",
    }


def bundle(records: list[dict[str, Any]], *, pub: str = "P1",
           reference_level: str = "A", reference_scope: str = "complete_manual",
           reference_complete: bool = True, scope: dict[str, Any] | None = None,
           tables: list[dict[str, Any]] | None = None,
           screening: dict[str, Any] | None = None,
           coverage: dict[str, Any] | None = None,
           pdf_layer: str = "native_text", family_key: str = "fam:P1") -> tuple[dict[str, Any], dict[str, Any]]:
    extraction = {
        "metadata": {"publication_number": pub, "pdf_layer": pdf_layer,
                     "source": "google_patents", "language": "en"},
        "family_key": family_key,
        "records": records,
        "tables_detected": tables or [],
        "screening": screening or {},
        "coverage": coverage or {},
    }
    reference = {
        "publication": pub, "reference_level": reference_level,
        "reference_scope": reference_scope, "reference_complete": reference_complete,
        "scope": scope or {}, "records": records,
        "tables": tables or [], "family_key": family_key,
    }
    return extraction, reference


def build_cases() -> dict[str, dict[str, Any]]:
    cases: dict[str, dict[str, Any]] = {}
    S = "AUGCUAGC"  # 8 nt 参考序列

    def add(name: str, preds: list[dict[str, Any]], refs: list[dict[str, Any]],
            expected: dict[str, Any], *, legacy_p0: str = "", **kw):
        extraction, reference = bundle(copy.deepcopy(preds), **kw)
        extraction["records"] = copy.deepcopy(preds)
        reference["records"] = copy.deepcopy(refs)
        cases[name] = {"extraction": extraction, "reference": reference,
                       "expected": expected, "legacy_p0": legacy_p0}

    # ---- BR-R0.2：CER 与序列准确率 ----
    add("cer_substitution", [rec("D1", "AUGCUGGC")], [rec("D1", S)],
        {"cer": 0.125, "edits": 1, "substitutions": 1, "insertions": 0, "deletions": 0,
         "matched": 1, "exact_match_count": 0, "tp": 0, "fn": 1, "denominator": 8},
        legacy_p0="旧版仅对完全相同序列计算 CER，输出不可估计/1.0，无法发现单碱基替换")
    add("cer_insertion", [rec("D1", "AUGCUAGGC")], [rec("D1", S)],
        {"cer": 0.125, "edits": 1, "insertions": 1, "matched": 1, "exact_match_count": 0, "tp": 0, "fn": 1},
        legacy_p0="旧版无法发现单碱基插入")
    add("cer_deletion", [rec("D1", "AUGCUAG")], [rec("D1", S)],
        {"cer": 0.125, "edits": 1, "deletions": 1, "matched": 1, "exact_match_count": 0, "tp": 0, "fn": 1},
        legacy_p0="旧版无法发现单碱基删除")
    add("cer_multi_error", [rec("D1", "AGUCUGGA")], [rec("D1", S)],
        {"cer": 0.5, "edits": 4, "substitutions": 4, "matched": 1, "exact_match_count": 0, "tp": 0, "fn": 1},
        legacy_p0="旧版无法发现多字符错误")

    same_seq = [
        rec("D1", S, annotation_id="A:D1", row=1),
        rec("D2", S, annotation_id="A:D2", row=2),
    ]
    add("same_sequence_multiple_records", same_seq, same_seq,
        {"matched": 2, "tp": 2, "fn": 0, "cer": 0.0, "denominator": 16},
        legacy_p0="旧版按序列集合去重，2 条记录被当 1 条，无法支持同序列多记录")
    add("sequence_correct_identity_wrong", [rec("D9", S)], [rec("D1", S)],
        {"matched": 0, "tp": 0, "fn": 2, "ambiguous": 2,
         "unresolved_predictions": 0, "unresolved_references": 0,
         "cer": "不可估计"},
        legacy_p0="旧版按序列完全一致匹配，会错误判为 TP；新版在同一证据坐标但化合物冲突时标 ambiguous")
    add("sequence_wrong_identity_correct", [rec("D1", "AUGCUGGC")], [rec("D1", S)],
        {"matched": 1, "cer": 0.125, "exact_match_count": 0, "tp": 0, "fn": 1},
        legacy_p0="旧版在身份一致但序列错误时使 CER 不可估计")
    # 手算：24 个参考碱基中位置匹配 6 个（AAAAAAAA 命中 A 2 位；CCCCCCCC 命中 C 2 位；
    # GGGGGGGG 命中 G 2 位），18 次替换 → CER=18/24=0.75
    add("all_predictions_wrong", [rec("D1", "AAAAAAAA"), rec("D2", "CCCCCCCC"), rec("D3", "GGGGGGGG")],
        [rec("D1", S), rec("D2", S), rec("D3", S)],
        {"matched": 3, "tp": 0, "fn": 3, "cer": 0.75, "edits": 18, "denominator": 24},
        legacy_p0="旧版 CER 不可估计而非 1.0")
    add("no_reference_records", [rec("D1", S)], [],
        {"matched": 0, "cer": "不可估计", "recall": "不可估计"})

    # ---- BR-R0.3：完整科研记录评测 ----
    good = rec("D1", S, sense="AUGCUAGC", antisense="GCUAGCAU", value="88", conc="100 nM",
               cell="HeLa", time="48 h", gene="CTNNB1")
    bad_exp = rec("D1", S, sense="AUGCUAGC", antisense="GCUAGCAU", value="20", conc="999 nM",
                  cell="HepG2", time="99 h", gene="CTNNB1")
    add("complete_record_all_correct", [good], [good],
        {"strict_match_rate": 1.0, "tp": 1, "fp": 0, "fn": 0, "f1": 1.0},
        legacy_p0="旧版仅比较 (compound_name, sequence)，不评测修饰、条件与测量")
    add("complete_record_wrong_experiment", [bad_exp], [good],
        {"strict_match_rate": 0.0, "complete_tp": 0, "complete_fn": 1,
         "seq_tp": 1, "seq_fn": 0,
         "field_correct": {"raw_value": False, "concentration_raw": False,
                           "cell_line_raw": False, "time_raw": False}},
        legacy_p0="旧版序列完全正确即判完整科研记录 TP/F1=1.0（P0）")
    nr_ref = rec("D1", S, sense="AUGCUAGC", antisense="GCUAGCAU", gene="",
                 field_status={"target_gene": "not_reported_in_source"})
    nr_pred = rec("D1", S, sense="AUGCUAGC", antisense="GCUAGCAU", gene="",
                  field_status={"target_gene": "not_reported_in_source"})
    add("complete_record_not_reported_fields", [nr_pred], [nr_ref],
        {"strict_match_rate": 1.0, "target_gene_status": "not_reported_in_source"},
        legacy_p0="旧版不区分原文未报告与提取遗漏")
    missing_pred = rec("D1", S, sense="AUGCUAGC", antisense="GCUAGCAU", gene="")
    add("complete_record_missing_extraction_vs_not_reported", [missing_pred], [nr_ref],
        {"strict_match_rate": 0.0, "target_gene_pred_status": "missing_extraction",
         "target_gene_ref_status": "not_reported_in_source"})

    # ---- BR-R0.4：化学修饰归属 ----
    def mod_rec(compound: str, position: int, mtype: str = "2OMe", *,
                strand: str = "antisense", ctype: str = "nucleotide",
                token: str = "(mU)", parse_status: str = "parsed") -> dict[str, Any]:
        m = [{"strand_id": strand, "coordinate_type": ctype, "position": position,
              "mod_type": mtype, "category": ctype, "raw_token": token,
              "parse_status": parse_status}]
        return rec(compound, "AUGCUAGC", row=1 if compound == "D1" else 2, mods=m)

    m1, m2 = mod_rec("D1", 2), mod_rec("D2", 5)
    add("mod_swap_across_records", [mod_rec("D1", 5), mod_rec("D2", 2)], [m1, m2],
        {"joint_tp": 0, "joint_fp": 2, "joint_fn": 2, "joint_f1": 0.0,
         "position_tp": 0, "single_strand_full_pattern_match_rate": 0.0},
        legacy_p0="旧版全局位置集合 {2,5} 相同，位置 P/R/F1=1.0，无法检出跨记录归属错误")
    add("mod_type_wrong_position_right", [mod_rec("D1", 2, "PS")], [m1],
        {"position_prf_f1": 1.0, "joint_prf_f1": 0.0})
    add("mod_type_right_position_wrong", [mod_rec("D1", 3, "2OMe")], [m1],
        {"position_prf_f1": 0.0, "joint_prf_f1": 0.0})
    s_ref = rec("D1", "AUGCUAGC", mods=[{"strand_id": "sense", "coordinate_type": "terminal",
                                        "position": "5prime", "mod_type": "GalNAc", "category": "terminal"}])
    s_pred = rec("D1", "AUGCUAGC", mods=[{"strand_id": "sense", "coordinate_type": "nucleotide",
                                         "position": 1, "mod_type": "GalNAc", "category": "nucleotide"}])
    add("mod_terminal_vs_internal", [s_pred], [s_ref],
        {"joint_prf_f1": 0.0, "position_prf_f1": 0.0},
        legacy_p0="旧版把位置转字符串后 '5prime' 与 1 不相等但无法区分末端/内部修饰类别")
    link_ref = rec("D1", "AUGCUAGC", mods=[{"strand_id": "antisense", "coordinate_type": "internucleotide_linkage",
                                           "position": "link:3-4", "mod_type": "PS", "category": "internucleotide_linkage"}])
    link_pred = rec("D1", "AUGCUAGC", mods=[{"strand_id": "antisense", "coordinate_type": "internucleotide_linkage",
                                             "position": "link:2-3", "mod_type": "PS", "category": "internucleotide_linkage"}])
    add("mod_ps_linkage_offset", [link_pred], [link_ref], {"joint_prf_f1": 0.0, "position_prf_f1": 0.0})
    add("mod_unparseable", [mod_rec("D1", 2, "unknown", ctype="unknown", token="(XYZ)", parse_status="unparseable")],
        [m1], {"unknown_modification_ratio": 1.0, "joint_tp": 0, "policy": "never_infer_unknown_modifications"})
    multi = [mod_rec("D1", 2, "2OMe"), mod_rec("D1", 5, "PS", ctype="internucleotide_linkage")]
    multi[0]["sequence"]["antisense"]["modifications"].append(
        {"strand_id": "antisense", "coordinate_type": "internucleotide_linkage",
         "position": "link:3-4", "mod_type": "PS", "category": "internucleotide_linkage"})
    add("mod_multiple_coexist", [multi[0]], [multi[0]], {"joint_prf_f1": 1.0})

    # ---- BR-R0.5：部分参考集 ----
    ref_one, _ = bundle([], reference_scope="partially_verified", reference_complete=False)
    pred_two = [
        rec("D1", S, verification_status="confirmed_correct"),
        rec("D2", "AUGCUAGU", verification_status=""),
    ]
    add("partial_reference_extra_candidates", pred_two, [rec("D1", S)],
        {"extra_unverified": 1, "extra_confirmed_correct": 0, "precision": "不可估计", "recall": 1.0},
        reference_level="C", reference_scope="partially_verified", reference_complete=False,
        legacy_p0="旧版把全部非参考候选计入 FP，未核验候选被当成错误")
    add("reference_coverage_gap_used",
        [rec("D1", S), rec("D9", S, page=20, verification_status="")], [rec("D1", S)],
        {"extra_reference_coverage_gap": 1, "extra_unverified": 0, "precision": "不可估计"},
        reference_level="B", reference_scope="partial_public_db", reference_complete=False,
        scope={"pages": [9]},
        legacy_p0="旧版 reference_coverage_gap 分类未实际使用")

    # ---- BR-R0.6：单位归一化与指标区分 ----
    r_nm = rec("D1", S, conc="100 nM", time="48 h")
    p_um = rec("D1", S, conc="0.1 μM", time="2 days")
    add("unit_equivalence_concentration_time", [p_um], [r_nm],
        {"concentration_accuracy": 1.0, "time_accuracy": 1.0, "strict_match_rate": 1.0},
        legacy_p0="旧版原始字符串直接比较，100 nM 与 0.1 μM 误判错误")
    r_rem = rec("D1", S, metric="remaining_expression_pct", value="20")
    p_inh = rec("D1", S, metric="inhibition_pct", value="80")
    add("metric_not_equated", [p_inh], [r_rem],
        {"metric_type_accuracy": 0.0, "strict_match_rate": 0.0},
        legacy_p0="剩余表达率与抑制率不得视为同一指标")

    # ---- BR-R0.7：表格身份与覆盖 ----
    t1 = {"table_id": "T2a", "physical_page": 9, "bbox": [10, 10, 90, 50]}
    t2 = {"table_id": "T2b", "physical_page": 9, "bbox": [10, 60, 90, 100]}
    add("same_page_two_tables", [], [], {"table_tp": 2, "table_fp": 0, "table_fn": 0},
        tables=[t1, t2], legacy_p0="旧版按物理页集合匹配，同页多表无法区分")
    ex_cov, ref_cov = bundle([], tables=[t1],
                             coverage={"total_pages": 10, "scanned_pages": 10, "parsed_pages": 8,
                                       "ocr_candidate_pages": 4, "ocr_executed_pages": 2,
                                       "structure_recovered_pages": 3, "record_extracted_pages": 2,
                                       "skipped_pages": [{"page": 10, "reason": "no_text"}],
                                       "failed_pages": [{"page": 7, "reason": "ocr_timeout"}],
                                       "truncated_candidates": 200})
    ref_cov["tables"] = [t1]
    cases["coverage_real_computation"] = {
        "extraction": ex_cov, "reference": ref_cov,
        "expected": {"total_pages": 10, "parsed_pages": 8, "record_extracted_pages": 2,
                     "record_extracted_ratio": 0.2, "parse_not_equal_extract": True},
        "legacy_p0": "旧版 coverage 仅初始化为空字典，从未实际计算",
    }
    return cases


def legacy_format_cases() -> dict[str, dict[str, Any]]:
    """以 v0.8.0 扁平输入格式复现旧评测器的四项 P0 错误（用于新旧对照实证）。"""
    S = "AUGCUAGC"
    ex: dict[str, dict[str, Any]] = {}

    def flat(seqs: list[dict[str, Any]], *, pub: str = "P1",
             tables: list[dict[str, Any]] | None = None,
             coverage: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"metadata": {"publication_number": pub}, "sequences": seqs,
                "measurements": [], "relations": [], "evidence_keys": [],
                "table_issues": [], "tables_detected": tables or [],
                "coverage": coverage or {}}

    # P0-1：CER 只在完全相同序列上算，单碱基替换被静默忽略
    ex["legacy_p0_1_cer"] = {
        "extraction": flat([{"raw_sequence": "AUGCUGGC", "role": "antisense", "compound_name": "D1",
                             "evidence_key": "e1", "physical_page": 9}]),
        "reference": {"publication": "P1", "reference_complete": True,
                      "sequences": [{"sequence": S, "role": "antisense", "compound_name": "D1"}]},
        "expected_human": {"cer": 0.125, "matched_exact_match_rate": 0.0, "recall": 0.0},
        "legacy_bug": "旧版 matched = pred_seqs & gold_seqs 为空，CER=不可估计，无法发现单碱基替换",
    }
    # P0-2：完整科研记录只比较 (compound_name, sequence)，错误实验值仍判 TP
    ex["legacy_p0_2_complete_record"] = {
        "extraction": flat([{"raw_sequence": S, "role": "antisense", "compound_name": "D1",
                             "evidence_key": "e1", "physical_page": 9}],
                           ),
        "reference": {"publication": "P1", "reference_complete": True,
                      "sequences": [{"sequence": S, "role": "antisense", "compound_name": "D1"}]},
        "expected_human": {"complete_record_strict_match_rate": 0.0},
        "legacy_bug": "旧版 (compound_name, sequence) 相同即判完整科研记录 TP；新版按 17 字段逐项核验",
    }
    ex["legacy_p0_2_complete_record"]["extraction"]["experiments"] = [
        {"compound_name": "D1", "experiment_id": "E:D1", "cell_line_raw": "HepG2",
         "concentration_raw": "999 nM", "time_raw": "99 h"}]
    ex["legacy_p0_2_complete_record"]["extraction"]["measurements"] = [
        {"compound_id": "D1", "experiment_id": "E:D1", "measurement_id": "M:D1",
         "raw_value": "20", "raw_unit": "%", "metric_type": "inhibition_pct"}]
    ex["legacy_p0_2_complete_record"]["reference"]["experiments"] = [
        {"compound_name": "D1", "experiment_id": "E:D1", "cell_line_raw": "HeLa",
         "concentration_raw": "100 nM", "time_raw": "48 h"}]
    ex["legacy_p0_2_complete_record"]["reference"]["measurements"] = [
        {"compound_id": "D1", "experiment_id": "E:D1", "measurement_id": "M:D1",
         "raw_value": "88", "raw_unit": "%", "metric_type": "inhibition_pct"}]

    # P0-3：修饰位置全局集合，跨记录互换位置无法检出
    ex["legacy_p0_3_mod_swap"] = {
        "extraction": flat([
            {"raw_sequence": S, "role": "antisense", "compound_name": "D1",
             "mod_annotations": [{"category": "nucleotide", "position": 5, "type": "2OMe"}]},
            {"raw_sequence": S, "role": "antisense", "compound_name": "D2",
             "mod_annotations": [{"category": "nucleotide", "position": 2, "type": "2OMe"}]}]),
        "reference": {"publication": "P1", "reference_complete": True, "sequences": [
            {"sequence": S, "role": "antisense", "compound_name": "D1",
             "modifications": [{"category": "nucleotide", "position": 2, "type": "2OMe"}]},
            {"sequence": S, "role": "antisense", "compound_name": "D2",
             "modifications": [{"category": "nucleotide", "position": 5, "type": "2OMe"}]}]},
        "expected_human": {"modification_position_f1": 0.0, "modification_joint_f1": 0.0},
        "legacy_bug": "旧版全局位置集合 {2,5} 相等，position_prf.f1=1.0，无法检出 D1/D2 修饰归属互换",
    }
    # P0-4：部分参考集把所有额外候选计入 FP，reference_coverage_gap 未使用
    ex["legacy_p0_4_partial_reference"] = {
        "extraction": flat([
            {"raw_sequence": S, "role": "antisense", "compound_name": "D1"},
            {"raw_sequence": "AUGCUAGU", "role": "antisense", "compound_name": "D2"}]),
        "reference": {"publication": "P1", "reference_complete": False, "scope": {"pages": [9]},
                      "sequences": [{"sequence": S, "role": "antisense", "compound_name": "D1"}]},
        "expected_human": {"precision": "不可估计", "unverified_candidate": 1, "recall": 1.0},
        "legacy_bug": "旧版 fp=1、precision=0.5，把未核验候选判为错误；reference_coverage_gap 从不产生",
    }
    # 表格身份与覆盖（旧版同页集合匹配 + coverage 空置）
    ex["legacy_table_same_page"] = {
        "extraction": flat([], tables=[{"physical_page": 9, "bbox": [0, 0, 100, 50]},
                                       {"physical_page": 9, "bbox": [0, 60, 100, 110]}]),
        "reference": {"publication": "P1", "tables": [
            {"physical_page": 9, "bbox": [0, 60, 100, 110]},
            {"physical_page": 9, "bbox": [0, 0, 100, 50]}]},
        "expected_human": {"table_tp": 2},
        "legacy_bug": "旧版仅按物理页集合匹配，同页两表退化为 1 键集合；新版按 bbox IoU 一对一匹配区分两表",
    }
    ex["legacy_coverage_empty"] = {
        "extraction": flat([], coverage={"total_pages": 10, "parsed_pages": 8, "record_extracted_pages": 2}),
        "reference": {"publication": "P1"},
        "expected_human": {"record_extracted_ratio": 0.2},
        "legacy_bug": "旧版 coverage 初始化为空字典且从未计算",
    }
    return ex


if __name__ == "__main__":
    cs = build_cases()
    print("cases:", len(cs), ", ".join(cs))
