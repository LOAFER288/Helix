"""BR-R0.10：复现负责人指出的四项 P0 与两项 P1（基于 v0.8.1 冻结副本）。

只读取冻结副本 evaluation/brr/brr_gold_standard_v081_legacy.py，不修改真实金标准库。
输出：output/brr_work/brr_v082_defect_reproduction.json
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from openpyxl import Workbook, load_workbook

AGENT = Path(__file__).resolve().parents[2]
ROOT = AGENT.parent
sys.path.insert(0, str(AGENT))
sys.path.insert(0, str(AGENT / "evaluation/brr"))

import brr_gold_standard_v081_legacy as legacy  # noqa: E402


def _blank_wb(path: Path, *, catalog_rows=None, base_rows=None) -> None:
    wb = Workbook()
    wb.remove(wb.active)
    for name in legacy.REQUIRED_SHEETS:
        ws = wb.create_sheet(name)
        if name == "专利与表格清单":
            ws.append(["公开号", "表格ID", "物理页码", "原件SHA256", "截图SHA256"])
            for r in (catalog_rows or [("CN107365771B", "T2", "9", "a" * 64, "b" * 64)]):
                ws.append(list(r))
        elif name == "原始表格完整标注":
            ws.append(["稳定记录ID", "公开号", "表格ID", "化合物编号", "正义链序列", "反义链序列",
                       "靶基因", "标注人", "备注", "人工结论", "证据定位"])
            for r in (base_rows or []):
                ws.append(list(r))
        elif name == "化学修饰标注":
            ws.append(["稳定记录ID", "公开号", "父记录ID", "链身份", "坐标类型", "修饰位置",
                       "修饰类型", "证据定位", "标注人"])
        elif name == "实验条件标注":
            ws.append(["稳定记录ID", "公开号", "父记录ID", "实验编号", "浓度", "时间", "证据定位", "标注人"])
        elif name == "实验测量标注":
            ws.append(["稳定记录ID", "公开号", "父记录ID", "实验编号", "测量值", "测量单位", "证据定位", "标注人"])
        elif name == "正反义链与双链配对":
            ws.append(["稳定记录ID", "公开号", "正义链记录ID", "反义链记录ID", "标注人"])
        elif name == "跨表格关系标注":
            ws.append(["稳定记录ID", "公开号", "源表格ID", "目标表格ID", "标注人"])
        elif name == "歧义与争议记录":
            ws.append(["稳定记录ID", "公开号", "仲裁结论", "复核人"])
        elif name == "独立复核及仲裁记录":
            ws.append(["稳定记录ID", "公开号", "复核结论", "复核人", "复核日期"])
        else:
            ws.append(["项目", "内容"])
    wb.save(path)


def _filled_row(rid="CN107365771B|T2|R01", seq="AUGCUAGC", annotator="标注者X"):
    return [rid, "CN107365771B", "T2", "D1", seq, "GCUAGCAU", "CTNNB1",
            annotator, "仅备注", "confirmed_correct", "p9/T2/R1/C2"]


def main() -> None:
    findings = {}
    with tempfile.TemporaryDirectory(prefix="brr082_repro_") as td:
        root = Path(td)
        wb = root / "wb.xlsx"
        _blank_wb(wb, base_rows=[_filled_row()])

        # P0-1: 同版本不同内容静默覆盖
        out1 = root / "frozen_p01"
        a = legacy.import_annotation_workbook(wb, output_dir=out1, dataset_version="v1",
                                              is_independent_human=True, declared_grade="A")
        content1 = json.loads(Path(a["gold_path"]).read_text(encoding="utf-8"))
        wb2 = load_workbook(wb)
        wb2["原始表格完整标注"]["E2"] = "AUGCUGGC"
        wb2.save(wb)
        b = legacy.import_annotation_workbook(wb, output_dir=out1, dataset_version="v1",
                                              is_independent_human=True, declared_grade="A")
        content2 = json.loads(Path(b["gold_path"]).read_text(encoding="utf-8"))
        findings["P0-1_frozen_version_overwrite"] = {
            "first_hash": a["manifest"]["content_hash"],
            "second_hash": b["manifest"]["content_hash"],
            "same_path": a["gold_path"] == b["gold_path"],
            "overwritten": content1["content_hash"] != content2["content_hash"],
            "defect_reproduced": content1["content_hash"] != content2["content_hash"],
        }

        # P0-2: 仅填写备注/标注人被视为已填写并计入 A 级
        wb3 = root / "wb_p02.xlsx"
        _blank_wb(wb3, base_rows=[["CN107365771B|T2|R01", "CN107365771B", "T2", "", "", "", "",
                                   "标注者X", "仅备注", "", ""]])
        c = legacy.import_annotation_workbook(wb3, output_dir=root / "p02", dataset_version="v2",
                                              is_independent_human=True, declared_grade="A")
        findings["P0-2_manual_only_no_scientific_fields"] = {
            "status": c["status"], "A_level_record_count": c["A_level_record_count"],
            "defect_reproduced": c["A_level_record_count"] == 1,
        }
        d = legacy.import_annotation_workbook(wb3, output_dir=root / "p02b", dataset_version="v2b",
                                              is_independent_human=True, declared_grade="A")
        findings["P0-2_single_bool_promotes_A"] = {
            "declared_grade": "A", "is_independent_human": True,
            "A_level_record_count": d["A_level_record_count"],
            "defect_reproduced": d["A_level_record_count"] == 1,
        }

        # P0-3: 修改子表数据不影响 gold_to_reference 输出
        wb4 = root / "wb_p03.xlsx"
        _blank_wb(wb4, base_rows=[_filled_row()])
        base = "CN107365771B|T2|R01"
        wbw = load_workbook(wb4)
        wbw["化学修饰标注"].append([base, "CN107365771B", base, "antisense", "nucleotide", "2", "2OMe", "p9/T2/R1/C2", "标注者X"])
        wbw["实验条件标注"].append([base, "CN107365771B", base, "E1", "100 nM", "48 h", "p9/T2/R1/C2", "标注者X"])
        wbw["实验测量标注"].append([base, "CN107365771B", base, "E1", "88", "%", "p9/T2/R1/C2", "标注者X"])
        wbw["跨表格关系标注"].append([base, "CN107365771B", "T2", "T4", "标注者X"])
        wbw.save(wb4)
        e = legacy.import_annotation_workbook(wb4, output_dir=root / "p03", dataset_version="v3",
                                              is_independent_human=True, declared_grade="A")
        ref = legacy.gold_to_reference(json.loads(Path(e["gold_path"]).read_text(encoding="utf-8")),
                                       "CN107365771B")
        findings["P0-3_child_sheets_ignored"] = {
            "consumed_sheets": sorted(ref.keys()),
            "has_modifications": "modifications" in ref,
            "has_experiments": "experiments" in ref,
            "has_measurements": "measurements" in ref,
            "has_relations": "relations" in ref,
            "defect_reproduced": not any(k in ref for k in ("modifications", "experiments", "measurements", "relations")),
        }

        # P0-4: 指定 scoped_complete 但仅标注 10/100
        wb5 = root / "wb_p04.xlsx"
        rows = [[f"CN107365771B|T2|R{i:03d}", "CN107365771B", "T2", "D1", "AUGCUAGC",
                 "GCUAGCAU", "CTNNB1", "标注者X", "", "confirmed_correct", "p9/T2/R1/C2"]
                for i in range(1, 11)]
        _blank_wb(wb5, base_rows=rows)
        f = legacy.import_annotation_workbook(wb5, output_dir=root / "p04", dataset_version="v4",
                                              is_independent_human=True, declared_grade="A")
        from nucleic.br_eval import evaluate_patent  # 下游真实评测入口
        ref4 = legacy.gold_to_reference(json.loads(Path(f["gold_path"]).read_text(encoding="utf-8")),
                                        "CN107365771B", reference_scope="scoped_complete")
        ev4 = evaluate_patent({"publication": "CN107365771B", "records": ref4["records"]}, ref4,
                              reference_level="A")
        findings["P0-4_scope_not_verified"] = {
            "declared_scope": "scoped_complete", "annotated": 10, "valid_in_source": 100,
            "resulting_scope": ref4["reference_scope"], "reference_complete": ref4["reference_complete"],
            "downstream_precision_estimable": ev4["sequence"]["all_candidates"]["precision_estimable"],
            "downstream_recall_on_10_of_100": ev4["sequence"]["all_candidates"]["recall"],
            "defect_reproduced": (ref4["reference_scope"] == "scoped_complete"
                                  and ev4["sequence"]["all_candidates"]["precision_estimable"] is True),
        }

        # P1-1: 同一父记录合法多个修饰/测量被误判重复ID（当前按同键检查，合法子记录共存时若借用父ID即冲突）
        wb6 = root / "wb_p11.xlsx"
        _blank_wb(wb6, base_rows=[_filled_row()])
        w6 = load_workbook(wb6)
        w6["实验测量标注"].append(["CN107365771B|T2|R01", "CN107365771B", "CN107365771B|T2|R01",
                                   "E1", "88", "%", "p9/T2/R1/C2", "标注者X"])
        w6["实验测量标注"].append(["CN107365771B|T2|R01", "CN107365771B", "CN107365771B|T2|R01",
                                   "E1", "20", "%", "p9/T2/R1/C2", "标注者X"])
        w6.save(wb6)
        g = legacy.import_annotation_workbook(wb6, output_dir=root / "p11", dataset_version="v5")
        findings["P1-1_parent_child_key_collision"] = {
            "status": g["status"], "errors": g.get("errors"),
            "defect_reproduced": any("重复记录ID" in e for e in g.get("errors", [])),
        }

        # P1-2: 静态目录行因无人工结论列被过滤，catalog_ids 实际为空
        wb7 = root / "wb_p12.xlsx"
        _blank_wb(wb7, base_rows=[_filled_row()])
        h = legacy.import_annotation_workbook(wb7, output_dir=root / "p12", dataset_version="v6",
                                              is_independent_human=True, declared_grade="A")
        hgold = json.loads(Path(h["gold_path"]).read_text(encoding="utf-8"))
        findings["P1-2_static_catalog_filtered"] = {
            "catalog_rows_in_workbook": 1,
            "catalog_rows_imported": len(hgold["sheets"].get("专利与表格清单", [])),
            "defect_reproduced": len(hgold["sheets"].get("专利与表格清单", [])) == 0,
        }

    out = ROOT / "output/brr_work/brr_v082_defect_reproduction.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(findings, ensure_ascii=False, indent=2), encoding="utf-8")
    reproduced = sum(1 for v in findings.values() if v["defect_reproduced"])
    print(f"REPRODUCED {reproduced}/{len(findings)} defects -> {out}")
    for k, v in findings.items():
        print(f"  {k}: reproduced={v['defect_reproduced']}")


if __name__ == "__main__":
    main()
