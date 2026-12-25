"""BR-R1.7：端到端科研评测闭环合成测试（全部数据明确标识 synthetic_test，不计入真实参考集）。

流程：Excel/JSON 标注 → 导入与 Schema 校验 → 父子记录及证据引用 → 标注来源与等级判定 →
不可变冻结 → 重新加载 → 完整评测参考结构 → Helix 预测匹配 → CER/P/R/F1/完整记录 →
差异分析与人工仲裁队列。

用法（在 my_agent 目录）：python evaluation/brr/brr2_e2e_validation.py
输出：output/brr_work/brr_v082_e2e_validation.json
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

from openpyxl import Workbook, load_workbook

AGENT = Path(__file__).resolve().parents[2]
ROOT = AGENT.parent
sys.path.insert(0, str(AGENT))
sys.path.insert(0, str(AGENT / "evaluation/brr"))

from nucleic.br_eval import evaluate_patent  # noqa: E402
from nucleic.brr_diff_arbitration import analyze_differences  # noqa: E402
from nucleic.brr_gold_pipeline import (  # noqa: E402
    GOLD_SCHEMA_VERSION, PIPELINE_VERSION, REQUIRED_SHEETS,
    _canonical_hash, _load_sheets_from_xlsx, gold_to_reference_v082,
    import_annotation, load_frozen_version, validate_version_name,
)

PUB = "SYNTHETIC_PATENT_A"
SEQ_S = "AUGCUAGCAUGCUAGCAUG"
SEQ_A = "CAUGCUAGCAUGCUAGCAU"
SCOPE_BY = "SYNTHETIC_TEST_ONLY"
SCOPE_DATE = "2026-12-25"


def _headers(wb: Workbook) -> None:
    schema = {
        "使用说明": ["项目", "内容"],
        "标注字段字典": ["字段名", "说明"],
        "专利与表格清单": ["公开号", "表格ID", "物理页码", "原件SHA256", "截图SHA256",
                      "原件有效记录数", "计数依据", "范围确认人", "范围确认日期", "逻辑表格组ID"],
        "候选记录核验": ["稳定记录ID", "公开号", "人工结论", "人工核验人", "核验日期",
                     "证据定位", "标注状态", "标注来源", "人工确认人", "人工确认日期", "人工确认结论"],
        "原始表格完整标注": ["稳定记录ID", "公开号", "物理页码", "表格ID", "表格行", "表格列", "证据定位",
                      "化合物编号", "SEQ_ID", "正义链序列", "反义链序列", "靶基因", "靶基因状态",
                      "实验编号", "细胞系", "浓度", "时间", "指标类型", "测量值", "测量单位",
                      "字段状态", "标注状态", "标注来源", "模型或工具声明", "人工确认人",
                      "人工确认日期", "人工确认结论", "复核人", "字段验证状态", "备注"],
        "正反义链与双链配对": ["稳定记录ID", "公开号", "表格ID", "父记录ID", "正义链记录ID", "反义链记录ID",
                       "正义链序列", "反义链序列", "方向约定", "配对依据", "证据定位",
                       "标注状态", "标注来源", "人工确认人", "人工确认日期", "人工确认结论"],
        "化学修饰标注": ["稳定记录ID", "公开号", "表格ID", "父记录ID", "链身份", "坐标类型", "修饰位置",
                    "修饰类型", "原始修饰记法", "解析状态", "证据定位", "字段状态",
                    "标注状态", "标注来源", "人工确认人", "人工确认日期", "人工确认结论"],
        "实验条件标注": ["稳定记录ID", "公开号", "表格ID", "父记录ID", "实验编号", "细胞系", "浓度",
                     "时间", "证据定位", "字段状态", "标注状态", "标注来源",
                     "人工确认人", "人工确认日期", "人工确认结论"],
        "实验测量标注": ["稳定记录ID", "公开号", "表格ID", "父记录ID", "实验编号", "测量编号", "指标类型",
                     "测量值", "测量单位", "SD/SEM/n", "证据定位", "字段状态",
                     "标注状态", "标注来源", "人工确认人", "人工确认日期", "人工确认结论"],
        "跨表格关系标注": ["稳定记录ID", "公开号", "源表格ID", "目标表格ID", "关系类型", "关联依据",
                      "父记录ID", "实验编号", "证据定位", "标注状态", "标注来源",
                      "人工确认人", "人工确认日期", "人工确认结论"],
        "歧义与争议记录": ["稳定记录ID", "公开号", "表格ID", "父记录ID", "争议类型", "原文证据定位",
                      "模糊字符/争议内容", "候选解释", "复核人", "仲裁结论", "标注状态", "标注来源"],
        "独立复核及仲裁记录": ["稳定记录ID", "公开号", "父记录ID", "复核轮次", "初标结论", "复核结论",
                        "分歧原因", "仲裁依据", "复核人", "仲裁人", "复核日期", "仲裁结论",
                        "标注状态", "标注来源"],
        "标注进度统计": ["统计项", "当前值", "口径说明"],
    }
    for name in REQUIRED_SHEETS:
        ws = wb.create_sheet(name)
        ws.append(schema[name])


def _d(row: list[str], headers: list[str]) -> dict[str, str]:
    assert len(row) == len(headers), (len(row), len(headers))
    return dict(zip(headers, row))


def build_synthetic_workbook(path: Path) -> Path:
    wb = Workbook()
    wb.remove(wb.active)
    _headers(wb)
    h = lambda name: [c.value for c in wb[name][1]]  # noqa: E731
    sha = "a" * 64

    def add(name: str, values: dict[str, str]) -> None:
        headers = h(name)
        wb[name].append([values.get(k, "") for k in headers])

    add("使用说明", {"项目": "synthetic_test_marker",
                 "内容": "本工作簿全部为合成测试数据，禁止计入真实 A1/A2 或 C1 参考数据"})
    add("标注字段字典", {"字段名": "SYNTHETIC_TEST", "说明": "合成闭环验证专用"})
    add("标注进度统计", {"统计项": "真实参考记录数", "当前值": "0", "口径说明": "本文件为合成测试数据"})
    for tid, page, valid, basis, complete in (
        ("T1", "1", "2", "synthetic_complete_table_T1", True),
        ("T2", "2", "100", "synthetic_partial_table_T2_10_of_100", False),
    ):
        add("专利与表格清单", {
            "公开号": PUB, "表格ID": tid, "物理页码": page,
            "原件SHA256": sha, "截图SHA256": sha,
            "原件有效记录数": valid, "计数依据": basis,
            "范围确认人": SCOPE_BY if complete else "",
            "范围确认日期": SCOPE_DATE if complete else "",
            "逻辑表格组ID": f"SYNTHETIC_GROUP_{tid}",
        })

    confirm = {"标注来源": "independent_human", "人工确认人": "SYNTHETIC_TEST_CONFIRMER",
               "人工确认日期": SCOPE_DATE, "人工确认结论": "approved", "复核人": "SYNTHETIC_TEST_REVIEWER",
               "字段验证状态": "source_supported", "标注状态": "approved"}
    # 两条完整参考记录：同序列不同修饰模式；D1 两个实验、三个测量；D2 一个实验一个测量
    add("原始表格完整标注", {
        "稳定记录ID": f"{PUB}|T1|R01", "公开号": PUB, "物理页码": "1", "表格ID": "T1",
        "表格行": "1", "表格列": "2", "证据定位": "p1/T1/R1/C2", "化合物编号": "D1",
        "SEQ_ID": "1", "正义链序列": SEQ_S, "反义链序列": SEQ_A, "靶基因": "CTNNB1",
        "靶基因状态": "reported", "字段状态": "reported", **confirm,
    })
    add("原始表格完整标注", {
        "稳定记录ID": f"{PUB}|T1|R02", "公开号": PUB, "物理页码": "1", "表格ID": "T1",
        "表格行": "2", "表格列": "2", "证据定位": "p1/T1/R2/C2", "化合物编号": "D2",
        "SEQ_ID": "2", "正义链序列": SEQ_S, "反义链序列": SEQ_A, "靶基因": "",
        "靶基因状态": "not_reported_in_source", "字段状态": "reported",
        "不确定性标记": "target_gene:not_reported_in_source", **confirm,
    })
    # T2：10 条已标注（其中 R10 存在未解决歧义），100 条有效记录 => 部分参考范围
    for i in range(1, 11):
        rid = f"{PUB}|T2|R{i:02d}"
        add("原始表格完整标注", {
            "稳定记录ID": rid, "公开号": PUB, "物理页码": "2", "表格ID": "T2",
            "表格行": str(i), "表格列": "3", "证据定位": f"p2/T2/R{i}/C3",
            "化合物编号": f"D{i+2}", "正义链序列": SEQ_S, "反义链序列": SEQ_A,
            "靶基因": "CTNNB1", "靶基因状态": "reported", "字段状态": "reported",
            **{**confirm, "标注状态": "review_pending" if i == 9 else "approved",
               "字段验证状态": "unverified" if i == 9 else "source_supported"},
        })
    # 未完成标注（仅填写标注人与备注）与未复核记录
    add("原始表格完整标注", {
        "稳定记录ID": f"{PUB}|T2|R11", "公开号": PUB, "物理页码": "2", "表格ID": "T2",
        "表格行": "11", "证据定位": "p2/T2/R11/C3", "标注人": "SYNTHETIC_TEST_ANNOTATOR",
        "备注": "仅备注，未完成标注",
    })
    add("原始表格完整标注", {
        "稳定记录ID": f"{PUB}|T2|R12", "公开号": PUB, "物理页码": "2", "表格ID": "T2",
        "表格行": "12", "证据定位": "p2/T2/R12/C3", "化合物编号": "D12",
        "正义链序列": SEQ_S, "标注状态": "review_pending", "标注来源": "independent_ai",
        "字段验证状态": "unverified",
    })
    # 候选记录核验
    add("候选记录核验", {
        "稳定记录ID": f"{PUB}|T1|R01|CAND", "公开号": PUB, "人工结论": "confirmed_correct",
        "人工核验人": "SYNTHETIC_TEST_REVIEWER", "核验日期": SCOPE_DATE,
        "证据定位": "p1/T1/R1/C2", **confirm,
    })
    # 双链配对
    for rid, sid, compound in ((f"{PUB}|T1|R01", "1", "D1"), (f"{PUB}|T1|R02", "2", "D2")):
        add("正反义链与双链配对", {
            "稳定记录ID": f"{PUB}|{sid}|PAIR", "公开号": PUB, "表格ID": "T1", "父记录ID": rid,
            "正义链记录ID": rid, "反义链记录ID": rid, "正义链序列": SEQ_S, "反义链序列": SEQ_A,
            "方向约定": "5to3", "配对依据": f"{compound}_duplex_confirmed",
            "证据定位": "p1/T1/R1/C2", **confirm,
        })
    # 化学修饰：D1 与 D2 使用相同序列但不同修饰模式；每条链多个修饰
    mod_specs = [
        ("M01", f"{PUB}|T1|R01", "sense", "nucleotide", "2", "2OMe", "mC", "nucleotide:2"),
        ("M02", f"{PUB}|T1|R01", "sense", "internucleotide_linkage", "link:3-4", "phosphorothioate", "PS", "link:3-4"),
        ("M03", f"{PUB}|T1|R01", "antisense", "nucleotide", "1", "LNA", "LNA_A", "nucleotide:1"),
        ("M04", f"{PUB}|T1|R01", "antisense", "terminal", "3prime", "GalNAc", "GalNAc", "terminal:3prime"),
        ("M05", f"{PUB}|T1|R02", "sense", "nucleotide", "4", "2OMe", "mU", "nucleotide:4"),
        ("M06", f"{PUB}|T1|R02", "antisense", "nucleotide", "2", "2OMe", "mC", "nucleotide:2"),
    ]
    for mid, pid, strand, ctype, pos, mtype, raw, ev in mod_specs:
        add("化学修饰标注", {
            "稳定记录ID": f"{PUB}|{mid}", "公开号": PUB, "表格ID": "T1", "父记录ID": pid,
            "链身份": strand, "坐标类型": ctype, "修饰位置": pos, "修饰类型": mtype,
            "原始修饰记法": raw, "解析状态": "parsed", "证据定位": f"p1/T1/{ev}",
            "字段状态": "reported", **confirm,
        })
    # 实验条件：D1 两个实验，D2 一个实验
    for cid, pid, eid, cell, conc, time in (
        ("C1", f"{PUB}|T1|R01", "E1", "HeLa", "100 nM", "48 h"),
        ("C2", f"{PUB}|T1|R01", "E2", "HepG2", "10 nM", "24 h"),
        ("C3", f"{PUB}|T1|R02", "E3", "HeLa", "50 nM", "48 h"),
    ):
        add("实验条件标注", {
            "稳定记录ID": f"{PUB}|{cid}", "公开号": PUB, "表格ID": "T1", "父记录ID": pid,
            "实验编号": eid, "细胞系": cell, "浓度": conc, "时间": time,
            "证据定位": f"p1/T1/{eid}", "字段状态": "reported", **confirm,
        })
    # 实验测量：同一实验多个指标，不同浓度不同抑制率
    for mid, pid, eid, metric, val, unit in (
        ("Q1", f"{PUB}|T1|R01", "E1", "inhibition_pct", "88", "%"),
        ("Q2", f"{PUB}|T1|R01", "E1", "remaining_expression_pct", "12", "%"),
        ("Q3", f"{PUB}|T1|R01", "E2", "inhibition_pct", "20", "%"),
        ("Q4", f"{PUB}|T1|R02", "E3", "inhibition_pct", "70", "%"),
    ):
        add("实验测量标注", {
            "稳定记录ID": f"{PUB}|{mid}", "公开号": PUB, "表格ID": "T1", "父记录ID": pid,
            "实验编号": eid, "测量编号": f"M_{mid}", "指标类型": metric, "测量值": val,
            "测量单位": unit, "SD/SEM/n": "n=3", "证据定位": f"p1/T1/{eid}/{metric}",
            "字段状态": "reported", **confirm,
        })
    # 跨表格关系
    add("跨表格关系标注", {
        "稳定记录ID": f"{PUB}|REL01", "公开号": PUB, "源表格ID": "T1", "目标表格ID": "T2",
        "关系类型": "compound_experiment_link", "关联依据": "synthetic compound D1 mapping",
        "父记录ID": f"{PUB}|T1|R01", "实验编号": "E1", "证据定位": "p1/T1->p2/T2",
        **confirm,
    })
    add("歧义与争议记录", {
        "稳定记录ID": f"{PUB}|AMB01", "公开号": PUB, "表格ID": "T2", "父记录ID": f"{PUB}|T2|R10",
        "争议类型": "ambiguous_base", "原文证据定位": "p2/T2/R10/C3",
        "模糊字符/争议内容": "A?GCUAGC", "候选解释": "AUGCUAGC / AAGCUAGC",
        "标注状态": "disputed", "标注来源": "independent_ai",
    })
    add("独立复核及仲裁记录", {
        "稳定记录ID": f"{PUB}|T1|R01", "公开号": PUB, "父记录ID": f"{PUB}|T1|R01",
        "复核轮次": "1", "初标结论": "approved", "复核结论": "approved",
        "复核人": "SYNTHETIC_TEST_REVIEWER", "复核日期": SCOPE_DATE,
        "仲裁结论": "approved", "标注状态": "approved", "标注来源": "independent_human",
    })
    add("独立复核及仲裁记录", {
        "稳定记录ID": f"{PUB}|T1|R02", "公开号": PUB, "父记录ID": f"{PUB}|T1|R02",
        "复核轮次": "1", "初标结论": "approved", "复核结论": "approved",
        "复核人": "SYNTHETIC_TEST_REVIEWER", "复核日期": SCOPE_DATE,
        "仲裁结论": "approved", "标注状态": "approved", "标注来源": "independent_human",
    })

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def build_synthetic_json(xlsx_path: Path, json_path: Path) -> Path:
    """同一科研内容写成 JSON，验证规范化后与 Excel 一致。"""
    sheets = _load_sheets_from_xlsx(xlsx_path)
    payload = {"schema_version": GOLD_SCHEMA_VERSION,
               "protocol_version": PIPELINE_VERSION,
               "synthetic_test_marker": True, "sheets": sheets}
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return json_path


def _predictions_from_reference(ref: dict[str, Any], *, table_ids: set[str] | None = None) -> dict[str, Any]:
    recs = copy.deepcopy(ref["records"])
    if table_ids is not None:
        recs = [r for r in recs if (r.get("evidence") or {}).get("table_id") in table_ids]
    rels = copy.deepcopy(ref.get("relations") or [])
    return {"publication": PUB, "records": recs, "relations": rels,
            "metadata": {"pdf_layer": "synthetic", "source": "synthetic_test"}}


def _mutate(pred: dict[str, Any], mutation: str) -> dict[str, Any]:
    p = copy.deepcopy(pred)
    recs = p["records"]
    r0 = next(r for r in recs if r["annotation_id"].startswith(f"{PUB}|T1|R01") and r.get("experiment_id") == "E1"
              and r.get("measurement", {}).get("metric_type") == "inhibition_pct")
    if mutation == "single_base_substitution":
        s = r0["sequence"]["sense"]
        s["raw"] = "AUGCUGGC" + s["raw"][8:]
        s["normalized"] = s["raw"].upper()
    elif mutation == "mod_position_change":
        for m in r0["sequence"]["sense"]["modifications"]:
            if m["position"] == "2":
                m["position"] = "5"
    elif mutation == "mod_type_change":
        for m in r0["sequence"]["sense"]["modifications"]:
            if m["mod_type"] == "2OMe":
                m["mod_type"] = "LNA"
    elif mutation == "swap_strands":
        r0["sequence"]["sense"], r0["sequence"]["antisense"] = (
            r0["sequence"]["antisense"], r0["sequence"]["sense"])
    elif mutation == "measurement_value_change":
        r0["measurement"]["raw_value"] = "20"
    elif mutation == "experiment_condition_change":
        r0["experiment"]["cell_line_raw"] = "HepG2"
        r0["experiment"]["concentration_raw"] = "999 nM"
    elif mutation == "delete_cross_table_relation":
        p["relations"] = []
    elif mutation == "delete_one_reference_prediction":
        p["records"] = [r for r in recs if not r["annotation_id"].startswith(f"{PUB}|T1|R02")]
    return p


def run_e2e() -> dict[str, Any]:
    import shutil
    work = ROOT / "output/brr_work/e2e_v082"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    xlsx = build_synthetic_workbook(work / "synthetic_annotation_workbook.xlsx")
    js = build_synthetic_json(xlsx, work / "synthetic_annotation.json")

    # Excel 与 JSON 相同科研内容
    out_x = import_annotation(xlsx, output_dir=work / "frozen_xlsx", dataset_version="synth_v1",
                              declared_grade="A1", declared_source="independent_human",
                              declared_scope="scoped_complete", is_independent_human=True)
    out_j = import_annotation(json_path=js, output_dir=work / "frozen_json", dataset_version="synth_v1",
                              declared_grade="A1", declared_source="independent_human",
                              declared_scope="scoped_complete", is_independent_human=True)
    assert out_x["frozen"] and out_j["frozen"], (out_x.get("errors"), out_j.get("errors"))
    lx = load_frozen_version(out_x["manifest_path"])
    lj = load_frozen_version(out_j["manifest_path"])
    assert _canonical_hash({k: v for k, v in lx["gold"].items()
                            if k not in ("content_hash", "raw_file_sha256", "raw_file_name", "frozen_at")}) == \
           _canonical_hash({k: v for k, v in lj["gold"].items()
                            if k not in ("content_hash", "raw_file_sha256", "raw_file_name", "frozen_at")})

    # 不可变冻结：同版本同内容幂等、异内容拒绝、修订需父版本
    idem = import_annotation(xlsx, output_dir=work / "frozen_xlsx", dataset_version="synth_v1",
                             declared_grade="A1", declared_source="independent_human",
                             declared_scope="scoped_complete", is_independent_human=True)
    assert idem["status"] == "frozen_idempotent"
    wb = load_workbook(xlsx)
    wb["原始表格完整标注"]["S2"] = "AUGCUAGCAAAAAAAAAAU"  # 修改测量关联列，内容变化
    wb.save(xlsx)
    try:
        import_annotation(xlsx, output_dir=work / "frozen_xlsx", dataset_version="synth_v1",
                          declared_grade="A1", declared_source="independent_human",
                          declared_scope="scoped_complete", is_independent_human=True)
        raise AssertionError("同版本异内容竟然覆盖已冻结版本")
    except ValueError as exc:
        conflict_msg = str(exc)
    assert "已冻结且内容不同" in conflict_msg
    # 恢复原工作簿，做合法修订
    xlsx = build_synthetic_workbook(work / "synthetic_annotation_workbook.xlsx")
    wb = load_workbook(xlsx)
    wb["原始表格完整标注"]["S2"] = "90"  # 测量值 88 -> 90
    wb.save(xlsx)
    revision = import_annotation(xlsx, output_dir=work / "frozen_xlsx", dataset_version="synth_v2",
                                 declared_grade="A1", declared_source="independent_human",
                                 declared_scope="scoped_complete", is_independent_human=True,
                                 parent_version="synth_v1", revision_reason="synthetic measurement revision")
    assert revision["manifest"]["lineage"]["parent_version"] == "synth_v1"
    xlsx = build_synthetic_workbook(work / "synthetic_annotation_workbook.xlsx")

    # 完整参考结构转换
    ref = gold_to_reference_v082(lx["gold"], PUB)
    assert ref["reference_scope"] == "partially_verified"  # T1 complete + T2 partial => 不能声明完整
    assert not ref["reference_complete"]
    assert len(ref["modifications"]) == 6 and len(ref["experiments"]) == 3 and len(ref["measurements"]) == 4
    assert len(ref["relations"]) == 1 and len(ref["duplex_pairs"]) == 2

    # 只看 T1 完整表范围
    ref_t1 = gold_to_reference_v082(lx["gold"], PUB, reference_scope="scoped_complete") \
        if False else dict(ref, reference_scope="scoped_complete", reference_complete=True,
                           evaluation_scope="table_scope",
                           scope={"pages": ["1"], "tables": ["T1"]},
                           records=[r for r in ref["records"] if (r.get("evidence") or {}).get("table_id") == "T1"],
                           relations=ref["relations"],
                           reference_scope_manifest={"reference_complete": True, "derived_reference_scope": "scoped_complete"})
    base_pred = _predictions_from_reference(ref_t1, table_ids={"T1"})
    base = evaluate_patent(base_pred, ref_t1, reference_level="A")
    assert base["sequence"]["all_candidates"]["recall"] == 1.0
    assert base["modification"]["joint_prf"]["f1"] == 1.0
    assert base["complete_record"]["complete_scientific_record"]["prf"]["f1"] == 1.0
    assert base["association"]["cross_table_relation_prf"]["recall"] == 1.0

    checks: dict[str, Any] = {}
    checks["1_correct_prediction"] = base["complete_record"]["complete_scientific_record"]["prf"]["f1"] == 1.0
    m = evaluate_patent(_mutate(base_pred, "single_base_substitution"), ref_t1, reference_level="A")
    checks["2_single_base_nonzero_cer"] = 0 < m["sequence"]["matched_sequence_cer"] < 1
    checks["3_mod_position_lowers_metric"] = (
        evaluate_patent(_mutate(base_pred, "mod_position_change"), ref_t1, reference_level="A")
        ["modification"]["position_prf"]["f1"] < 1.0)
    checks["4_mod_type_lowers_joint"] = (
        evaluate_patent(_mutate(base_pred, "mod_type_change"), ref_t1, reference_level="A")
        ["modification"]["joint_prf"]["f1"] < 1.0)
    checks["5_swap_strands_detected"] = (
        evaluate_patent(_mutate(base_pred, "swap_strands"), ref_t1, reference_level="A")
        ["strand_role_accuracy"] < 1.0)
    checks["6_measurement_value_detected"] = (
        evaluate_patent(_mutate(base_pred, "measurement_value_change"), ref_t1, reference_level="A")
        ["complete_record"]["complete_scientific_record"]["prf"]["f1"] < 1.0)
    checks["7_experiment_condition_detected"] = (
        evaluate_patent(_mutate(base_pred, "experiment_condition_change"), ref_t1, reference_level="A")
        ["experiment_condition_accuracy"]["joint"] < 1.0)
    checks["8_delete_relation_lowers_rel_recall"] = (
        evaluate_patent(_mutate(base_pred, "delete_cross_table_relation"), ref_t1, reference_level="A")
        ["association"]["cross_table_relation_prf"]["recall"] == 0.0)
    fn_eval = evaluate_patent(_mutate(base_pred, "delete_one_reference_prediction"), ref_t1, reference_level="A")
    checks["9_deleted_prediction_produces_fn"] = fn_eval["sequence"]["all_candidates"]["fn"] > 0

    # 部分参考范围（T2 10/100）：不得输出虚假整表召回率
    pred_t2_only = _predictions_from_reference(ref, table_ids={"T2"})
    partial = evaluate_patent(pred_t2_only, ref, reference_level="A")
    checks["10_partial_scope_no_fake_recall"] = (
        partial["reference_scope"] == "partially_verified"
        and partial["sequence"]["all_candidates"]["precision"] == "不可估计")
    t2_scope = next(t for t in ref["reference_scope_manifest"]["tables"] if t["table_id"] == "T2")
    expected_gap = t2_scope["valid_record_count"] - t2_scope["annotated_record_count"]
    checks["18_scope_denominator_consistency"] = (
        partial["sequence"]["all_candidates"]["recall"] == "不可估计"
        and partial["sequence"]["all_candidates"]["reference_coverage_gap"] == expected_gap
        and partial["complete_record"]["complete_scientific_record"]["prf"]["recall"] == "不可估计")

    # 差异分析与人工仲裁队列
    diff = analyze_differences(base_pred, ref_t1)
    checks["diff_queue_runs"] = diff["summary"]["total"] == 0
    mut_diff = analyze_differences(_mutate(base_pred, "single_base_substitution"), ref_t1)
    checks["diff_detects_substitution"] = (
        any(i["diff_type"] == "single_base_substitution" for i in mut_diff["items"])
        and bool(mut_diff["queue_for_human"]))

    report = {
        "protocol": PIPELINE_VERSION, "synthetic_test_only": True,
        "counted_as_real_reference": False,
        "checks_passed": sum(1 for v in checks.values() if v),
        "checks_total": len(checks), "checks": checks,
        "excel_json_canonical_equal": True,
        "immutability": {"idempotent": idem["status"], "conflict_rejected": True,
                         "revision_parent": revision["manifest"]["lineage"]["parent_version"]},
        "reference_structure_counts": {"records": len(ref["records"]),
                                       "modifications": len(ref["modifications"]),
                                       "experiments": len(ref["experiments"]),
                                       "measurements": len(ref["measurements"]),
                                       "relations": len(ref["relations"])},
        "base_metrics": {"sequence_cer": base["sequence"]["matched_sequence_cer"],
                         "complete_f1": base["complete_record"]["complete_scientific_record"]["prf"]["f1"],
                         "modification_joint_f1": base["modification"]["joint_prf"]["f1"],
                         "cross_table_relation_recall": base["association"]["cross_table_relation_prf"]["recall"]},
        "partial_scope_metrics": {"reference_scope": partial["reference_scope"],
                                  "precision": partial["sequence"]["all_candidates"]["precision"],
                                  "fn": partial["sequence"]["all_candidates"]["fn"]},
        "diff_summary": diff["summary"],
    }
    out = ROOT / "output/brr_work/brr_v082_e2e_validation.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"E2E {report['checks_passed']}/{report['checks_total']} -> {out}")
    for k, v in checks.items():
        if not v:
            print("  FAILED:", k)
    return report


if __name__ == "__main__":
    run_e2e()
