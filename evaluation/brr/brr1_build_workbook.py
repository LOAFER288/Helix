"""BR-R1.4：生成 A 级独立人工金标准建设工作簿（13 表、全文本、人工列留空、盲法）。

用法（在 my_agent 目录）：python evaluation/brr/brr1_build_workbook.py
输出：../output/Helix_BR-R人工金标准建设工作簿_v0.8.1.xlsx
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

AGENT = Path(__file__).resolve().parents[2]
ROOT = AGENT.parent
sys.path.insert(0, str(AGENT))
from nucleic.brr_gold_standard import REQUIRED_SHEETS

OUT = ROOT / "output/Helix_BR-R人工金标准建设工作簿_v0.8.1.xlsx"
EVIDENCE = ROOT / "output/brr_work/brr1_evidence_manifest.json"
OLD_WB = ROOT / "output/Helix_B-Research人工核验工作簿_v0.8.0.xlsx"
SPLIT = ROOT / "output/br_work/br2_dataset_split.json"
HEAD_FILL = PatternFill("solid", fgColor="1F4E78")
HEAD_FONT = Font(color="FFFFFF", bold=True)
SUB_FILL = PatternFill("solid", fgColor="DDEBF7")

DV_OPTIONS = {
    "状态选项": '"reported,not_reported_in_source,not_applicable,ambiguous,missing_extraction,extraction_error"',
    "指标类型": '"inhibition_pct,remaining_expression_pct,ic50_nM,unknown_metric"',
    "坐标类型": '"nucleotide,internucleotide_linkage,terminal,conjugate,abasic,unknown"',
    "链角色": '"sense,antisense,unknown"',
    "抽样类型": '"random,risk_oriented,control"',
    "表类型": '"native_text_table,fullpage_scan,wired,wireless,cross_page,multi_header,sequence_listing,modification_table,experiment_table,duplex_pair,publisher_html_description"',
    "结论选项": '"confirmed_correct,confirmed_error,unverified_candidate,reference_coverage_gap,ambiguous"',
}


def style_sheet(ws, widths: dict[str, int] | None = None, *, freeze: str = "A2"):
    for cell in ws[1]:
        cell.fill = HEAD_FILL
        cell.font = HEAD_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    ws.freeze_panes = freeze
    for row in ws.iter_rows():
        for cell in row:
            cell.number_format = "@"
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    if widths:
        for col, w in widths.items():
            ws.column_dimensions[col].width = w
    ws.auto_filter.ref = f"A1:{get_column_letter(ws.max_column)}{ws.max_row}"


def add_dv(ws, col_letter: str, dv_name: str, last_row: int = 500):
    if last_row < 2:
        return
    dv = DataValidation(type="list", formula1=DV_OPTIONS[dv_name], allow_blank=True)
    dv.error = "请从下拉选项中选择，禁止自由改写字段状态"
    dv.errorTitle = "非法选项"
    ws.add_data_validation(dv)
    dv.add(f"{col_letter}2:{col_letter}{last_row}")


def main() -> None:
    ev = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    split = json.loads(SPLIT.read_text(encoding="utf-8"))
    by_pub = {it["publication"]: it for it in split["items"]}
    wb = Workbook()
    wb.remove(wb.active)

    # 1 使用说明
    ws = wb.create_sheet("使用说明")
    ws.append(["项目", "内容"])
    for k, v in [
        ("工作簿名称", "Helix BR-R 独立人工金标准建设工作簿 v0.8.1"),
        ("定位", "仅用于采集真实独立人工标注；当前 A 级独立人工金标准数量 = 0 条"),
        ("协议版本", "brr-gold-v0.8.1（见 docs/BRR1_GOLD_STANDARD_PROTOCOL.md、BRR1_ANNOTATION_GUIDE.md）"),
        ("任务 A", "「候选记录核验」：核验系统已提取候选是否正确；随机抽样与风险导向抽样分开标注，风险导向不得直接估计总体准确率"),
        ("任务 B", "「原始表格完整标注」：对 17 张选定真实表格/逻辑表格组范围内的全部有效科研记录逐行独立标注，用于建立召回率分母"),
        ("盲法要求", "「专利与表格清单」只提供原件链接、哈希、页码与真实高清截图路径；系统预测结果另存，不向标注人展示"),
        ("人工列留空", "所有「人工结论 / 人工核验人 / 核验日期 / 备注 / 标注人 / 复核人 / 标注时间 / 仲裁结论」列均留空，由独立标注人填写"),
        ("序列格式", "所有单元格为文本格式(@)，禁止 Excel 自动改写序列、化合物编号、SEQ ID；模糊字符保留不确定性标记，不自动猜测"),
        ("字段状态", "必须区分：reported / not_reported_in_source / not_applicable / ambiguous / missing_extraction / extraction_error；不得填 0 或 unknown 冒充正确"),
        ("单位与指标", "100 nM ≡ 0.1 μM、48 h ≡ 2 days；剩余表达率与抑制率不可等价；保留原始值与单位"),
        ("修饰位置", "核苷酸 1..N（5′→3′）、核苷间连接 link:k-k+1、末端 5prime/3prime；未知修饰不自动推断"),
        ("导入与冻结", "由 nucleic/brr_gold_standard.py 导入校验并生成确定性哈希；不自动写入正式科研数据库或训练数据集"),
        ("红线", "开发 Agent 的模拟审核与 C 级标注不得计入 A 级；责任人完成独立复核前，所有科研指标仍为「不可估计」"),
    ]:
        ws.append([k, v])
    style_sheet(ws, {"A": 22, "B": 118})

    # 2 标注字段字典
    ws = wb.create_sheet("标注字段字典")
    ws.append(["字段名", "所属表", "类型", "允许值/格式", "说明", "必填条件"])
    for row in [
        ("稳定记录ID", "全表", "文本", "<公开号>|<表格ID>|<行号>|R<序号>", "跨表唯一，用于身份匹配与引用完整性", "必填"),
        ("公开号", "全表", "文本", "如 CN112020556A", "必须与专利与表格清单一致", "必填"),
        ("表格ID", "全表", "文本", "如 SCAN_P212 / desc_t14", "物理页多表时必须区分", "必填"),
        ("证据定位", "全表", "文本", "物理页/印刷页/表ID/行/列/bbox", "逐字段原文证据坐标", "必填"),
        ("化合物编号", "原始表格完整标注", "文本", "原件原始写法", "不做别名归一，保留原文", "原文报告时必填"),
        ("SEQ_ID", "原始表格完整标注", "文本", "原件 SEQ ID NO", "文本格式，禁止自动编号", "条件必填"),
        ("正义链序列/反义链序列", "原始表格完整标注/双链配对", "文本", "原始字符（含修饰记法）", "按 5′→3′ 原文抄录；模糊字符标注不确定性", "原文报告时必填"),
        ("链角色", "双链配对", "下拉", "sense/antisense/unknown", "与原件角色一致，不按序列猜测", "必填"),
        ("坐标类型", "化学修饰标注", "下拉", "nucleotide/internucleotide_linkage/terminal/conjugate/abasic/unknown", "连接位置与核苷酸位置不可混用", "必填"),
        ("修饰位置", "化学修饰标注", "文本", "1..N / link:k-k+1 / 5prime / 3prime", "按坐标类型约定填写", "必填"),
        ("细胞系/浓度/时间", "实验条件标注", "文本", "保留原始值与单位", "100 nM 与 0.1 μM 等价；48 h 与 2 days 等价", "原文报告时必填"),
        ("指标类型", "实验测量标注", "下拉", "inhibition_pct/remaining_expression_pct/ic50_nM/unknown_metric", "剩余表达率与抑制率不可互推", "必填"),
        ("测量值/单位", "实验测量标注", "文本", "原始值、单位、SD/SEM/n", "区间与均值±误差按原文，不填 0", "必填"),
        ("字段状态", "全表", "下拉", "reported/not_reported_in_source/not_applicable/ambiguous/missing_extraction/extraction_error", "逐字段明确区分缺失原因", "必填"),
        ("人工结论", "候选记录核验", "下拉", "confirmed_correct/confirmed_error/unverified_candidate/reference_coverage_gap/ambiguous", "独立核验后填写", "人工填写"),
        ("仲裁结论", "歧义与争议/独立复核", "文本", "复核人 + 日期 + 依据", "必须附复核人，不允许自动仲裁", "争议时必填"),
    ]:
        ws.append(list(row))
    style_sheet(ws, {"A": 24, "B": 26, "C": 10, "D": 44, "E": 58, "F": 18})

    # 3 专利与表格清单（盲法，仅原件证据）
    ws = wb.create_sheet("专利与表格清单")
    ws.append(["公开号", "来源链接", "原件SHA256", "物理页码", "印刷页码", "表格ID", "表类型标签",
               "表格标题/上下文", "高清截图路径", "截图SHA256", "抽样类型", "选择理由",
               "数据集角色", "盲法标记", "系统预测是否展示", "人工核验人", "核验日期"])
    for it in ev["items"]:
        pub = it["publication"]
        ws.append([pub, it["source_url"], it["pdf_sha256"], str(it["physical_page"]),
                   it["printed_page"], it["table_id"], ";".join(it["table_type_tags"]),
                   it["table_caption_or_context"], it["screenshot_path"], it["screenshot_sha256"],
                   it["sampling"], it["selection_rationale"], by_pub[pub]["dataset_role"],
                   "blind_annotation", "否", "", ""])
    style_sheet(ws, {"A": 18, "B": 40, "C": 30, "D": 10, "E": 14, "F": 16, "G": 40,
                     "H": 46, "I": 52, "J": 30, "K": 15, "L": 50, "M": 14, "N": 18,
                     "O": 18, "P": 16, "Q": 14})
    add_dv(ws, "K", "抽样类型", ws.max_row)

    # 4 候选记录核验（保留 v0.8.0 的 80 条候选样本 + 抽样分层）
    ws = wb.create_sheet("候选记录核验")
    ws.append(["序号", "稳定记录ID", "公开号", "候选类型", "抽样类型", "标识/SEQ ID", "原始值",
               "指标类型", "证据页码", "表ID", "行", "列", "证据原文", "自动等级",
               "证据完整性", "人工结论", "人工核验人", "核验日期", "备注"])
    old = load_workbook(OLD_WB, read_only=True, data_only=True)["待人工核验候选"]
    old_rows = list(old.iter_rows(min_row=2, values_only=True))
    for idx, r in enumerate(old_rows[:80], start=1):
        seq_no, pub, ctype, ident, rawval, metric, page, tid, row, col, ev_text, grade = r[:12]
        rid = f"{pub}|{tid or 'NA'}|{row or 'NA'}|C{idx:03d}"
        # 风险导向：OCR 读数、含酶切/修饰风险、非法字符；其余随机
        risk = "risk_oriented" if ("ocr" in str(ctype).lower() or "scan" in str(pub)
                                   or any(ch in str(rawval) for ch in "I0O1")) else "random"
        completeness = "证据坐标齐全" if (page and tid and ev_text) else "证据坐标不完整"
        blank_cols = list(r[12:16]) if len(r) >= 16 else []
        manual = [""] * 4 if not any(str(x or "").strip() for x in blank_cols) else [str(x or "") for x in blank_cols]
        ws.append([str(seq_no), rid, str(pub or ""), str(ctype or ""), risk, str(ident or ""),
                   str(rawval or ""), str(metric or ""), str(page or ""), str(tid or ""),
                   str(row or ""), str(col or ""), str(ev_text or "")[:500], str(grade or ""),
                   completeness] + manual)
    style_sheet(ws, {"A": 8, "B": 30, "C": 18, "D": 22, "E": 15, "F": 18, "G": 28,
                     "H": 22, "I": 10, "J": 16, "K": 7, "L": 7, "M": 70, "N": 26,
                     "O": 18, "P": 22, "Q": 16, "R": 14, "S": 28})
    add_dv(ws, "E", "抽样类型", ws.max_row)
    add_dv(ws, "P", "结论选项", ws.max_row)

    # 5 原始表格完整标注（任务 B：按选定表格范围逐行新增，预置空白行）
    ws = wb.create_sheet("原始表格完整标注")
    ws.append(["稳定记录ID", "公开号", "物理页码", "印刷页码", "表格ID", "表格行", "表格列",
               "证据定位", "化合物编号", "SEQ_ID", "链角色", "正义链序列", "反义链序列",
               "靶基因", "靶基因状态", "实验编号", "细胞系", "浓度", "时间", "指标类型",
               "测量值", "测量单位", "字段状态", "不确定性标记", "标注人", "复核人", "标注时间", "备注"])
    rid_n = 0
    for it in ev["items"]:
        for row_no in range(1, 11):
            rid_n += 1
            rid = f"{it['publication']}|{it['table_id']}|R{row_no:02d}"
            ws.append([rid, it["publication"], str(it["physical_page"]), it["printed_page"],
                       it["table_id"], str(row_no), "", "", "", "", "", "", "", "", "",
                       "", "", "", "", "", "", "", "", "", "", "", "", ""])
    style_sheet(ws, {"A": 32, "B": 18, "C": 10, "D": 14, "E": 16, "F": 8, "G": 8,
                     "H": 36, "I": 20, "J": 14, "K": 14, "L": 32, "M": 32, "N": 16,
                     "O": 22, "P": 14, "Q": 18, "R": 16, "S": 14, "T": 24, "U": 16,
                     "V": 12, "W": 28, "X": 24, "Y": 14, "Z": 14, "AA": 16, "AB": 26})
    add_dv(ws, "K", "链角色", ws.max_row)
    add_dv(ws, "O", "状态选项", ws.max_row)
    add_dv(ws, "T", "指标类型", ws.max_row)
    add_dv(ws, "W", "状态选项", ws.max_row)

    # 6 正反义链与双链配对
    ws = wb.create_sheet("正反义链与双链配对")
    ws.append(["稳定记录ID", "公开号", "表格ID", "化合物编号", "正义链记录ID", "反义链记录ID",
               "正义链序列", "反义链序列", "方向约定", "配对依据", "字段状态", "不确定性标记",
               "标注人", "复核人", "标注时间", "备注"])
    for i in range(1, 121):
        ws.append([f"PAIR_{i:03d}", "", "", "", "", "", "", "", "5to3", "", "", "", "", "", "", ""])
    style_sheet(ws, {"A": 16, "B": 18, "C": 16, "D": 18, "E": 32, "F": 32, "G": 32,
                     "H": 32, "I": 14, "J": 36, "K": 24, "L": 24, "M": 14, "N": 14, "O": 16, "P": 28})
    add_dv(ws, "K", "状态选项", ws.max_row)

    # 7 化学修饰标注
    ws = wb.create_sheet("化学修饰标注")
    ws.append(["稳定记录ID", "公开号", "表格ID", "链身份", "坐标类型", "修饰位置", "修饰类型",
               "原始修饰记法", "解析状态", "证据定位", "字段状态", "不确定性标记",
               "标注人", "复核人", "标注时间", "备注"])
    for i in range(1, 181):
        ws.append([f"MOD_{i:03d}", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""])
    style_sheet(ws, {"A": 16, "B": 18, "C": 16, "D": 16, "E": 26, "F": 18, "G": 20,
                     "H": 28, "I": 18, "J": 36, "K": 24, "L": 24, "M": 14, "N": 14, "O": 16, "P": 28})
    add_dv(ws, "E", "坐标类型", ws.max_row)
    add_dv(ws, "K", "状态选项", ws.max_row)

    # 8 实验条件标注
    ws = wb.create_sheet("实验条件标注")
    ws.append(["稳定记录ID", "公开号", "表格ID", "实验编号", "细胞系", "浓度", "时间",
               "实验方法/递送方式", "证据定位", "字段状态", "不确定性标记",
               "标注人", "复核人", "标注时间", "备注"])
    for i in range(1, 121):
        ws.append([f"COND_{i:03d}", "", "", "", "", "", "", "", "", "", "", "", "", "", ""])
    style_sheet(ws, {"A": 16, "B": 18, "C": 16, "D": 16, "E": 20, "F": 18, "G": 16,
                     "H": 30, "I": 36, "J": 24, "K": 24, "L": 14, "M": 14, "N": 16, "O": 28})
    add_dv(ws, "J", "状态选项", ws.max_row)

    # 9 实验测量标注
    ws = wb.create_sheet("实验测量标注")
    ws.append(["稳定记录ID", "公开号", "表格ID", "测量编号", "指标类型", "测量值", "测量单位",
               "SD/SEM/n", "证据定位", "字段状态", "不确定性标记",
               "标注人", "复核人", "标注时间", "备注"])
    for i in range(1, 181):
        ws.append([f"MEAS_{i:03d}", "", "", "", "", "", "", "", "", "", "", "", "", "", ""])
    style_sheet(ws, {"A": 16, "B": 18, "C": 16, "D": 16, "E": 26, "F": 16, "G": 14,
                     "H": 18, "I": 36, "J": 24, "K": 24, "L": 14, "M": 14, "N": 16, "O": 28})
    add_dv(ws, "E", "指标类型", ws.max_row)
    add_dv(ws, "J", "状态选项", ws.max_row)

    # 10 跨表格关系标注
    ws = wb.create_sheet("跨表格关系标注")
    ws.append(["稳定记录ID", "公开号", "源表格ID", "目标表格ID", "关系类型", "关联依据",
               "化合物归属证据", "证据定位", "字段状态", "标注人", "复核人", "标注时间", "备注"])
    for i in range(1, 121):
        ws.append([f"REL_{i:03d}", "", "", "", "", "", "", "", "", "", "", "", ""])
    style_sheet(ws, {"A": 16, "B": 18, "C": 16, "D": 16, "E": 24, "F": 36, "G": 32,
                     "H": 36, "I": 24, "J": 14, "K": 14, "L": 16, "M": 28})
    add_dv(ws, "I", "状态选项", ws.max_row)

    # 11 歧义与争议记录
    ws = wb.create_sheet("歧义与争议记录")
    ws.append(["稳定记录ID", "公开号", "表格ID", "争议类型", "原文证据定位", "模糊字符/争议内容",
               "候选解释", "标注人", "复核人", "标注时间", "仲裁结论", "备注"])
    for i in range(1, 61):
        ws.append([f"AMB_{i:03d}", "", "", "", "", "", "", "", "", "", "", ""])
    style_sheet(ws, {"A": 16, "B": 18, "C": 16, "D": 22, "E": 36, "F": 36, "G": 36,
                     "H": 14, "I": 14, "J": 16, "K": 36, "L": 28})

    # 12 独立复核及仲裁记录
    ws = wb.create_sheet("独立复核及仲裁记录")
    ws.append(["稳定记录ID", "公开号", "复核轮次", "初标结论", "复核结论", "分歧原因",
               "仲裁依据", "复核人", "仲裁人", "复核日期", "仲裁结论", "备注"])
    for i in range(1, 61):
        ws.append([f"REV_{i:03d}", "", "", "", "", "", "", "", "", "", "", ""])
    style_sheet(ws, {"A": 16, "B": 18, "C": 12, "D": 24, "E": 24, "F": 30, "G": 36,
                     "H": 14, "I": 14, "J": 14, "K": 36, "L": 28})

    # 13 标注进度统计
    ws = wb.create_sheet("标注进度统计")
    ws.append(["统计项", "当前值", "口径说明"])
    for k, v, note in [
        ("选定原始表格数", str(len(ev["items"])), "见「专利与表格清单」，全部为真实原件截图/描述节切片"),
        ("任务 A 候选核验样本数", str(len(old_rows[:80])), "保留 v0.8.0 的 80 条候选；随机与风险导向分列"),
        ("已填写人工结论数", "0", "当前全部留空，由独立标注人填写"),
        ("真实 A 级独立人工金标准记录数", "0", "必须经独立人工标注与复核冻结后方可计入"),
        ("标注协议版本", "brr-gold-v0.8.1", "见 docs/BRR1_GOLD_STANDARD_PROTOCOL.md"),
        ("盲法状态", "系统预测结果与原件证据分开保存", "标注阶段不展示 Helix 自动提取结果"),
        ("导入冻结工具", "python -m nucleic.brr_gold_standard", "导入校验后生成确定性哈希，不写正式库"),
    ]:
        ws.append([k, v, note])
    style_sheet(ws, {"A": 36, "B": 36, "C": 80})

    assert tuple(wb.sheetnames) == REQUIRED_SHEETS, wb.sheetnames
    wb.save(OUT)
    rb = load_workbook(OUT, read_only=True, data_only=True)
    assert tuple(rb.sheetnames) == REQUIRED_SHEETS
    manual_cols = {"人工结论", "人工核验人", "核验日期", "备注", "标注人", "复核人", "标注时间", "仲裁结论"}
    for name in ("候选记录核验", "原始表格完整标注", "正反义链与双链配对"):
        s = rb[name]
        hdr = [c for c in next(s.iter_rows(values_only=True))]
        for col in manual_cols & set(hdr):
            ci = hdr.index(col)
            for row in s.iter_rows(min_row=2, values_only=True):
                assert str(row[ci] or "").strip() == "", f"non-blank manual cell in {name}.{col}"
    assert all(c.number_format == "@" for c in rb["候选记录核验"][1])
    print(f"WROTE {OUT} sheets={len(rb.sheetnames)} "
          f"tables={len(ev['items'])} taskA={len(old_rows[:80])} "
          f"taskB_rows={rb['原始表格完整标注'].max_row - 1}")


if __name__ == "__main__":
    main()
