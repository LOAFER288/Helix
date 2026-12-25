"""BR-R1.6：生成独立 ChatGPT 标注任务包、新版工作簿与 JSON Schema。

原则：
- 只使用真实原件 PDF 渲染（150 DPI 全页已在 v0.8.1 生成；此处为 Batch01 增加 400 DPI 表格区域局部渲染），
  禁止生成式重建；
- 任务包不得包含 Helix 的任何对应预测答案、候选置信度或系统结论；
- 新版工作簿与 JSON Schema 共用 nucleic.brr_gold_pipeline 的同一核心校验及准入规则；
- 真实 A1/A2/C1 参考数据数量不因生成任务包而增加（当前仍为 0）。

用法（在 my_agent 目录）：python evaluation/brr/brr2_build_annotation_package.py
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

import pymupdf
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

AGENT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(AGENT))
ROOT = AGENT.parent
EVIDENCE_MANIFEST = ROOT / "output/brr_work/brr1_evidence_manifest.json"
SPLIT = ROOT / "output/br_work/br2_dataset_split.json"
PKG = ROOT / "output/Helix_Independent_Annotation_Batch01_v0.8.2"
WORKBOOK = ROOT / "output/Helix_Independent_Annotation_Workbook_v0.8.2.xlsx"
SCHEMA = ROOT / "output/Helix_Annotation_Schema_v0.8.2.json"
OUT_EVIDENCE = PKG / "evidence"

# (公开号, 物理页, 表格ID, 400 DPI 区域裁剪相对框 (x0,y0,x1,y1), 选择依据, 质量说明)
BATCH01 = [
    ("CN107365771B", 9, "T2", (0.18, 0.31, 0.90, 0.67),
     "开发集成功对照：嵌入位图化学修饰序列表（SS/AS、mA/mU/mC/mG、D1–D7），检验细微碱基与修饰逐字判读",
     "150 DPI 全页可读，但嵌入位图序列字符小；400 DPI 表格区局部渲染用于逐字符核对"),
    ("CN107365771B", 10, "T4", (0.18, 0.70, 0.90, 0.80),
     "开发集成功对照：原生文本抑制率测量表（D1–D7、靶基因 CTNNB1、HeLa 48 h），与 T2 构成化合物-测量跨表关系",
     "150 DPI 全页文字清晰；400 DPI 局部渲染用于数值与列头精确核对"),
    ("CN112020556A", 212, "SCAN_P212", (0.17, 0.075, 0.90, 0.86),
     "开发集历史诊断：全页扫描、多列头 10 nM/0.1 nM 人类/食蟹猴信息残留百分比，检验跨列数值与单位归属",
     "全页扫描无文本层，150 DPI 可辨但密集；400 DPI 表格区局部渲染用于逐行核对"),
    ("WO2023003922A1", 396, "SCAN_P396", (0.11, 0.08, 0.84, 0.92),
     "开发集历史诊断：全页扫描、10/1/0.1 nM 三浓度 × 剩余表达率与 STDEV 多列测量表，检验指标类型与浓度绑定",
     "全页扫描无文本层，150 DPI 可辨但行列密集；400 DPI 表格区局部渲染用于逐行核对"),
    ("US20240309370A1", None, "desc_t14", None,
     "开发集出版方 HTML 描述节文本层：含化学修饰的 wired 双链序列，检验大小写修饰记法与 SEQ ID 对应",
     "出版方 HTML 原始切片 182 B，无图像清晰度问题；直接按文本切片判读"),
]

# 13 张必需工作表 + 1 张可选范围清单
SHEETS: list[tuple[str, list[str], list[str]]] = [
    # (表名, 表头, 下拉枚举列 -> 允许值)
    ("使用说明", ["项目", "内容"], []),
    ("标注字段字典", ["字段名", "所属表", "类型", "允许值/格式", "说明", "必填条件"], []),
    ("专利与表格清单", [
        "公开号", "来源链接", "原件SHA256", "物理页码", "印刷页码", "表格ID", "逻辑表格组ID",
        "表类型标签", "表格标题/上下文", "高清截图路径", "截图SHA256", "400DPI局部路径", "400DPI局部SHA256",
        "抽样类型", "选择理由", "数据集角色", "历史诊断标记", "原件有效记录数", "计数依据",
        "排除项及依据", "盲法标记", "系统预测是否展示", "范围确认人", "范围确认日期", "人工核验人", "核验日期"
    ], []),
    ("候选记录核验", [
        "稳定记录ID", "公开号", "表格ID", "证据定位", "原始证据哈希", "标识/SEQ ID", "原始值",
        "指标类型", "证据页码", "表ID", "行", "列", "证据原文", "自动等级", "证据完整性",
        "人工结论", "人工核验人", "核验日期", "标注来源", "参考等级", "字段验证状态", "备注"
    ], []),
    ("原始表格完整标注", [
        "稳定记录ID", "公开号", "物理页码", "印刷页码", "表格ID", "表格行", "表格列", "证据定位",
        "原始证据哈希", "化合物编号", "SEQ_ID", "链角色", "正义链序列", "反义链序列", "靶基因",
        "靶基因状态", "实验编号", "细胞系", "浓度", "时间", "指标类型", "测量值", "测量单位",
        "字段状态", "不确定性标记", "标注来源", "参考等级", "字段验证状态", "标注状态",
        "标注人", "复核人", "标注时间", "人工确认人", "人工确认日期", "人工确认结论", "备注"
    ], []),
    ("正反义链与双链配对", [
        "稳定记录ID", "父记录ID", "公开号", "表格ID", "化合物编号", "正义链记录ID", "反义链记录ID",
        "正义链序列", "反义链序列", "方向约定", "配对依据", "证据定位", "原始证据哈希",
        "字段状态", "不确定性标记", "标注来源", "参考等级", "字段验证状态", "标注状态",
        "标注人", "复核人", "标注时间", "人工确认人", "人工确认日期", "人工确认结论", "备注"
    ], []),
    ("化学修饰标注", [
        "稳定记录ID", "父记录ID", "公开号", "表格ID", "链身份", "坐标类型", "修饰位置", "修饰类型",
        "原始修饰记法", "解析状态", "证据定位", "原始证据哈希", "字段状态", "不确定性标记",
        "标注来源", "参考等级", "字段验证状态", "标注状态", "标注人", "复核人", "标注时间",
        "人工确认人", "人工确认日期", "人工确认结论", "备注"
    ], []),
    ("实验条件标注", [
        "稳定记录ID", "父记录ID", "公开号", "表格ID", "实验编号", "细胞系", "浓度", "时间",
        "实验方法/递送方式", "证据定位", "原始证据哈希", "字段状态", "不确定性标记",
        "标注来源", "参考等级", "字段验证状态", "标注状态", "标注人", "复核人", "标注时间",
        "人工确认人", "人工确认日期", "人工确认结论", "备注"
    ], []),
    ("实验测量标注", [
        "稳定记录ID", "父记录ID", "公开号", "表格ID", "实验编号", "测量编号", "指标类型", "测量值",
        "测量单位", "SD/SEM/n", "证据定位", "原始证据哈希", "字段状态", "不确定性标记",
        "标注来源", "参考等级", "字段验证状态", "标注状态", "标注人", "复核人", "标注时间",
        "人工确认人", "人工确认日期", "人工确认结论", "备注"
    ], []),
    ("跨表格关系标注", [
        "稳定记录ID", "父记录ID", "公开号", "源表格ID", "目标表格ID", "关系类型", "关联依据",
        "化合物归属证据", "证据定位", "原始证据哈希", "字段状态", "标注来源", "参考等级",
        "字段验证状态", "标注状态", "标注人", "复核人", "标注时间", "人工确认人",
        "人工确认日期", "人工确认结论", "备注"
    ], []),
    ("歧义与争议记录", [
        "稳定记录ID", "父记录ID", "公开号", "表格ID", "争议类型", "原文证据定位", "原始证据哈希",
        "模糊字符/争议内容", "候选解释", "标注人", "复核人", "标注时间", "仲裁结论", "备注"
    ], []),
    ("独立复核及仲裁记录", [
        "稳定记录ID", "父记录ID", "公开号", "复核轮次", "初标结论", "复核结论", "分歧原因",
        "仲裁依据", "复核人", "仲裁人", "复核日期", "仲裁结论", "备注"
    ], []),
    ("参考范围清单", [
        "公开号", "表格ID", "物理页码", "逻辑表格组ID", "原件SHA256", "标注行列范围",
        "原件有效记录数", "计数依据", "已标注记录数", "已复核记录数", "排除项及依据",
        "未解决歧义数", "完成状态", "范围确认人", "范围确认日期", "备注"
    ], []),
    ("标注进度统计", ["统计项", "当前值", "口径说明"], []),
]

ENUM_RULES = [
    ("字段状态", ["reported", "not_reported_in_source", "not_applicable", "ambiguous",
                "missing_extraction", "extraction_error"]),
    ("标注来源", ["independent_human", "ai_assisted_human_confirmed", "independent_ai",
                "ai_candidate_unverified"]),
    ("参考等级", ["A1", "A2", "B", "C1", "C2", "D"]),
    ("字段验证状态", ["independently_verified", "source_supported", "structurally_valid",
                  "model_agreement_only", "conflicting", "unverified", "ambiguous"]),
    ("标注状态", ["pending", "in_progress", "annotated", "validation_failed",
                "review_pending", "disputed", "reviewed", "approved", "frozen"]),
    ("链角色", ["sense", "antisense", "primer", "probe", "unknown", "not_applicable"]),
    ("指标类型", ["remaining_expression_pct", "inhibition_pct", "ic50_nM", "unknown_metric"]),
    ("靶基因状态", ["reported", "not_reported_in_source", "ambiguous", "not_applicable"]),
]

HEADER_FILL = PatternFill("solid", fgColor="DCE6F1")
HEADER_FONT = Font(bold=True)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _audit_evidence(manifest: dict) -> dict:
    """逐张核查 17 张 v0.8.1 原件证据的存在性、哈希、尺寸与盲法标记。"""
    rows = []
    for idx, it in enumerate(manifest["items"], start=1):
        p = ROOT / it["screenshot_path"]
        exists = p.exists()
        sha = _sha256(p) if exists else ""
        sha_ok = sha.lower() == it["screenshot_sha256"].lower()
        if exists and p.suffix.lower() == ".png":
            from PIL import Image
            with Image.open(p) as im:
                w, h = im.size
                fmt = im.format
            size_desc = f"{w}x{h} px @ {it['screenshot_dpi']} DPI"
            legibility = "清晰可辨" if w >= 1200 and h >= 1700 else "需放大核对"
        elif exists:
            size_desc = f"UTF-8 文本切片 {p.stat().st_size} B"
            legibility = "文本层直接可读"
        else:
            size_desc = ""
            legibility = "文件缺失"
        rows.append({
            "index": idx, "publication": it["publication"],
            "physical_page": it["physical_page"], "table_id": it["table_id"],
            "path": it["screenshot_path"], "exists": exists, "sha256_match": sha_ok,
            "size": size_desc, "legibility": legibility,
            "blind_annotation": bool(it.get("blind_annotation")),
            "system_prediction_included": bool(it.get("system_prediction_included")),
            "generative_reconstruction_used": (it.get("evidence_origin") or "").endswith(
                "no_generative_reconstruction"),
            "selection_rationale": it["selection_rationale"],
            "table_type_tags": it["table_type_tags"],
        })
    ok = all(r["exists"] and r["sha256_match"] and r["blind_annotation"]
             and not r["system_prediction_included"] for r in rows)
    return {"protocol": "brr-evidence-quality-audit-v0.8.2", "total": len(rows),
            "all_present_hash_blind_ok": ok, "items": rows}


def _render_crops(pdf_by_pub: dict[str, dict], batch_items: list[dict]) -> list[dict]:
    OUT_EVIDENCE.mkdir(parents=True, exist_ok=True)
    out = []
    for b in batch_items:
        pub, page, tid, box = b["publication"], b["physical_page"], b["table_id"], b["crop_box"]
        src = ROOT / b["screenshot_path"]
        dst = OUT_EVIDENCE / src.name
        shutil.copyfile(src, dst)
        assert _sha256(dst) == b["screenshot_sha256"], f"证据复制哈希不一致: {dst}"
        rec = {
            "publication": pub, "physical_page": page, "table_id": tid,
            "full_page_path": f"evidence/{src.name}", "full_page_sha256": b["screenshot_sha256"],
            "full_page_dpi": b["screenshot_dpi"],
            "high_res_path": "", "high_res_sha256": "", "high_res_dpi": None,
        }
        if box and page:
            pdf = Path(pdf_by_pub[pub]["pdf_path"])
            doc = pymupdf.open(pdf)
            assert _sha256(pdf) == b["pdf_sha256"], f"PDF 哈希不一致: {pdf}"
            pg = doc[page - 1]
            r = pg.rect
            clip = pymupdf.Rect(r.x0 + box[0] * r.width, r.y0 + box[1] * r.height,
                                r.x0 + box[2] * r.width, r.y0 + box[3] * r.height)
            pix = pg.get_pixmap(dpi=400, clip=clip, alpha=False)
            crop_name = f"{pub}_p{page:03d}_{tid}_400dpi.png"
            crop = OUT_EVIDENCE / crop_name
            pix.save(crop)
            doc.close()
            rec["high_res_path"] = f"evidence/{crop_name}"
            rec["high_res_sha256"] = _sha256(crop)
            rec["high_res_dpi"] = 400
            rec["crop_box_relative"] = list(box)
            rec["high_res_size_px"] = [pix.width, pix.height]
        out.append(rec)
    return out


def _write_workbook(catalog: list[dict], quality: dict) -> None:
    wb = Workbook()
    wb.remove(wb.active)
    headers_by_sheet = {name: cols for name, cols, _ in SHEETS}
    for name, cols, _ in SHEETS:
        ws = wb.create_sheet(title=name)
        ws.append(cols)
        for c in range(1, len(cols) + 1):
            cell = ws.cell(row=1, column=c)
            cell.fill = HEADER_FILL
            cell.font = HEADER_FONT
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.column_dimensions[get_column_letter(c)].width = 18
        ws.freeze_panes = "A2"
        for col_name, allowed in ENUM_RULES:
            if col_name in cols:
                dv = DataValidation(type="list", formula1='"' + ",".join(allowed) + '"', allow_blank=True)
                ws.add_data_validation(dv)
                col_letter = get_column_letter(cols.index(col_name) + 1)
                dv.add(f"{col_letter}2:{col_letter}500")

    # 使用说明
    ws = wb["使用说明"]
    notes = [
        ("工作簿名称", "Helix 独立 AI 标注工作簿 v0.8.2（Batch01 试标注）"),
        ("协议版本", "brr-gold-pipeline-v0.8.2 / brr-gold-schema-v0.8.2 / scope-manifest-v0.8.2"),
        ("标注方", "独立 ChatGPT 会话（非 Helix 开发会话）；真实人工金标准当前仍为 0 条"),
        ("任务范围", "仅标注「专利与表格清单」列出的 5 个表格/逻辑表格组；禁止扩展到其它表格"),
        ("盲法要求", "本工作簿与任务包不含任何系统侧提取结果、答案或置信度"),
        ("填写方式", "可直接填写本 Excel，或按 Helix_Annotation_Schema_v0.8.2.json 生成 JSON；"
                    "两者导入 Helix 时走同一核心校验与准入规则"),
        ("记录标识", "稳定记录ID 推荐 <公开号>|<表格ID>|R<两位序号>；子表须在「父记录ID」引用父记录稳定记录ID"),
        ("证据要求", "每一行实质科研标注必须给出字段级「证据定位」（页码/表格/行列/原文坐标）与「原始证据哈希」"),
        ("等级与准入", "独立 AI 标注默认 C1；C1 需 independent_ai 来源、可定位原件证据与字段级验证。"
                    "禁止自行填写 A1/A2 或人工确认字段，A 级只能由负责人真实人工确认"),
        ("字段状态", "report / not_reported_in_source / not_applicable / ambiguous / missing_extraction / "
                   "extraction_error 必须区分；不得用 0 或 unknown 代替缺失"),
        ("禁止事项", "不得猜测模糊碱基、不得强行标准化未知修饰、不得用公开数据库回填专利原文、"
                  "不得补写 Helix 或负责人未做的确认"),
        ("原件质量", f"17 张证据核查通过={quality['all_present_hash_blind_ok']}；"
                  "Batch01 中 4 张 PDF 表已提供 400 DPI 表格区域局部渲染"),
        ("导入命令示例", "from nucleic.brr_gold_pipeline import import_annotation; "
                     "import_annotation(xlsx_path='...', output_dir='...', dataset_version='...', "
                     "declared_grade='C1', declared_source='independent_ai', source_manifest=...)"),
    ]
    for k, v in notes:
        ws.append([k, v])
        ws.cell(row=ws.max_row, column=2).alignment = Alignment(wrap_text=True, vertical="top")

    # 标注字段字典
    ws = wb["标注字段字典"]
    dict_rows = [
        ("稳定记录ID", "全表", "文本", "<公开号>|<表格ID>|R<序>", "全表跨行唯一；父子表通过父记录ID关联", "必填"),
        ("父记录ID", "子表", "文本", "父表稳定记录ID", "一条父记录可合法对应多条修饰/条件/测量子记录", "子表引用父表时必填"),
        ("证据定位", "标注表", "文本", "p9|T2|R3|C2 或 HTML|desc_t14|row2", "字段级原件坐标，不得整页模糊引用", "必填"),
        ("原始证据哈希", "标注表", "SHA-256", "64位十六进制", "对应原件 PDF 或 HTML 切片 SHA-256，校验引用一致性", "必填（与目录一致）"),
        ("字段状态", "标注表", "枚举", "reported / not_reported_in_source / not_applicable / ambiguous / ...",
         "缺失不等于原文未提供，不得填 0 或 unknown 冒充", "必填"),
        ("标注来源", "标注表", "枚举", "independent_ai / independent_human / ai_assisted_human_confirmed / ...",
         "正交记录来源，不能仅凭布尔参数提升等级", "C1 必填 independent_ai"),
        ("参考等级", "标注表", "枚举", "A1 / A2 / B / C1 / C2 / D",
         "独立 AI 仅可声明 C1；A1/A2 须由负责人真实人工确认后填写", "默认 C1"),
        ("字段验证状态", "标注表", "枚举", "independently_verified / source_supported / structurally_valid / ...",
         "两个模型一致不等于科研正确；序列互补仅作辅助", "C1 至少 source_supported 等"),
        ("标注状态", "标注表", "枚举", "pending / annotated / review_pending / reviewed / approved / ...",
         "仅填标注人/备注不进入参考集；须有实质科研字段", "留空由导入器推导"),
        ("人工确认人/日期/结论", "标注表", "文本", "留空",
         "仅真实人工确认填写；独立 AI 禁止代填", "A1/A2 必填"),
        ("原件有效记录数", "专利与表格清单", "整数", "留空",
         "由标注方逐行计数并写明计数依据；范围完整性由实际覆盖决定", "声明完整范围前必填"),
        ("范围确认人/日期", "专利与表格清单", "文本", "留空",
         "仅实际完成全部有效记录标注后由负责人确认", "声明完整范围前必填"),
    ]
    for row in dict_rows:
        ws.append(list(row))

    # 专利与表格清单：仅 Batch01 的 5 行，哈希与 v0.8.1 原件证据清单一致
    ws = wb["专利与表格清单"]
    for c in catalog:
        ws.append([c.get(col, "") for col in headers_by_sheet["专利与表格清单"]])

    # 参考范围清单：仅目录预置，完成状态留空待标注方填写
    ws = wb["参考范围清单"]
    for c in catalog:
        ws.append([
            c["公开号"], c["表格ID"], c["物理页码"], c["逻辑表格组ID"], c["原件SHA256"],
            "", c["原件有效记录数"], c["计数依据"], "", "", c["排除项及依据"],
            "", "", "", "", ""
        ])

    # 标注进度统计：不伪造人工进度
    ws = wb["标注进度统计"]
    for k, v, desc in [
        ("选定原始表格数", "5", "Batch01 试标注：4 张 PDF 原件表格 + 1 份出版方 HTML 描述节切片"),
        ("原件证据核查通过数", f"{quality['total']}/{quality['total']}",
         "v0.8.1 17 张证据存在性、SHA-256、盲法标记逐张核查"),
        ("400 DPI 局部渲染数", "4", "Batch01 的 4 张 PDF 表格区域；无生成式重建"),
        ("真实 A1/A2/C1 参考数据", "0/0/0", "任务包尚未发出、独立标注尚未完成，当前全部为 0"),
        ("任务包是否包含 Helix 预测", "否", "盲法隔离已写入 batch01_manifest.json 与 ANNOTATION_PROMPT.md"),
    ]:
        ws.append([k, v, desc])

    # 所有单元格强制文本格式，避免长哈希/序列被 Excel 转换
    for ws in wb.worksheets:
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if cell.value is not None:
                    cell.number_format = "@"
    wb.save(WORKBOOK)
    # 读回断言
    check = load_workbook(WORKBOOK, read_only=True)
    assert check.sheetnames == [s[0] for s in SHEETS]
    assert check["专利与表格清单"].max_row == 6
    for s in ("原始表格完整标注", "化学修饰标注", "实验条件标注", "实验测量标注"):
        assert check[s].max_row == 1, f"{s} 必须留空"
    check.close()


def _write_schema() -> None:
    sheet_defs = {}
    for name, cols, _ in SHEETS:
        sheet_defs[name] = {
            "type": "array",
            "description": f"与 Excel 工作表「{name}」同名的行对象数组，字段值统一为字符串",
            "items": {
                "type": "object",
                "properties": {c: {"type": "string"} for c in cols},
                "additionalProperties": False,
            },
        }
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://github.com/LOAFER288/Helix/blob/main/docs/Helix_Annotation_Schema_v0.8.2.json",
        "title": "Helix Independent Annotation Schema v0.8.2",
        "description": ("独立 AI 标注 JSON 结构；与 Excel 工作簿共同接受 nucleic.brr_gold_pipeline."
                        "import_annotation_json / import_annotation 的同一核心校验与准入规则。"
                        "禁止在 JSON 中填写人工确认字段或声称 A1/A2 等级。"),
        "type": "object",
        "required": ["protocol_version", "schema_version", "batch_id", "annotation_source",
                     "declared_grade", "sheets"],
        "additionalProperties": False,
        "properties": {
            "protocol_version": {"const": "brr-gold-pipeline-v0.8.2"},
            "schema_version": {"const": "brr-gold-schema-v0.8.2"},
            "batch_id": {"const": "Helix_Independent_Annotation_Batch01_v0.8.2"},
            "annotation_source": {"const": "independent_ai"},
            "declared_grade": {"const": "C1"},
            "declared_scope": {"enum": ["partially_verified", "scoped_complete"]},
            "annotator_declaration": {"type": "string"},
            "sheets": {
                "type": "object",
                "required": [s[0] for s in SHEETS if s[0] not in ("使用说明", "标注字段字典", "标注进度统计")],
                "properties": sheet_defs,
                "additionalProperties": False,
            },
        },
    }
    SCHEMA.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")
    loaded = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert len(loaded["properties"]["sheets"]["properties"]) == len(SHEETS)


def _write_prompt() -> None:
    prompt = """# Helix 独立专利科研数据标注任务（Batch01 / v0.8.2）

你现在是**独立标注方**，与 Helix 系统开发完全隔离。请仅依据本任务包中的**真实专利原件证据**完成 siRNA 科研数据标注。

## 0. 绝对前提

- 本任务包**不包含**任何系统侧提取结果、答案或置信度；你也**不得**向开发会话索取或对照系统侧结论。
- 你产出的标注属于**独立 AI 参考数据（默认 C1 级）**，**不是**真实人工金标准（A1/A2）。
- 禁止代填任何「人工确认人 / 人工确认日期 / 人工确认结论」字段；禁止将参考等级写为 A1 或 A2。
- 禁止调用付费 API、禁止联网检索其它数据库回填专利原文（如 CMsiRNAdb）、禁止生成式重建表格图像。
- 真实 A 级金标准目前为 0 条；你的产出不会自动写入 Helix 正式科研数据库或训练数据集。

## 1. 输入材料

阅读 `evidence/` 目录中的 5 个表格/逻辑表格组（4 张 PDF 全页 150 DPI + 对应 400 DPI 表格区域局部渲染，1 份出版方 HTML 描述节原始文本切片），以及 `batch01_manifest.json` 中的页码、原件 SHA-256 与选择依据。若字符仍无法确认，按「存在歧义」记录，不得猜测。

| 序号 | 公开号 | 表格ID | 类型 | 建议先看 |
|---|---|---|---|---|
| 1 | CN107365771B | T2 | 嵌入位图修饰序列表 | 400 DPI 局部 |
| 2 | CN107365771B | T4 | 原生文本抑制率表 | 400 DPI 局部 |
| 3 | CN112020556A | SCAN_P212 | 全页扫描多列头残留百分比表 | 400 DPI 局部 |
| 4 | WO2023003922A1 | SCAN_P396 | 全页扫描三浓度剩余表达率与 STDEV 表 | 400 DPI 局部 |
| 5 | US20240309370A1 | desc_t14 | 出版方 HTML 描述节修饰双链 | HTML 文本切片 |

页码、原件哈希与证据路径以 `batch01_manifest.json` 为准。每张表的**有效记录数、计数依据、排除项**须由你逐行判读后填入，未逐行完成不得填写「范围确认人/日期」，也不得声明范围完整。

## 2. 输出格式（二选一）

1. **推荐 JSON**：严格遵循 `Helix_Annotation_Schema_v0.8.2.json`，顶层 `declared_grade` 固定 `"C1"`、`annotation_source` 固定 `"independent_ai"`、`sheets` 下为与 Excel 同名的行对象数组（所有字段值为字符串）。
2. **Excel**：填写 `Helix_Independent_Annotation_Workbook_v0.8.2.xlsx`，只标注 13 张标注/目录表中属于本批次的 5 个表格；所有人工确认列保持空白。

导入 Helix 时，Excel 与 JSON 共用 `nucleic.brr_gold_pipeline` 的同一校验与准入核心。

## 3. 标注规则（必须逐条遵守）

### 3.1 身份与父子关系
- 稳定记录ID 推荐 `<公开号>|<表格ID>|R<两位序号>`；一行父记录可合法对应**多条**化学修饰、实验条件、实验测量子记录，子记录用 `父记录ID` 指向父记录，不得强行合并为一行。
- 每一行实质科研标注必须填写字段级 `证据定位`（如 `p9|T2|R3|C2` 或 `HTML|desc_t14|row2`）与 `原始证据哈希`（填该表原件 PDF 或 HTML 切片的 SHA-256，见 `batch01_manifest.json`）。整页模糊引用不合格。

### 3.2 字段状态
`字段状态` 必须从以下枚举选择：`reported`、`not_reported_in_source`、`not_applicable`、`ambiguous`、`missing_extraction`、`extraction_error`。
- 原文未提供 ≠ 提取遗漏；不得用 `0`、`unknown`、`N/A` 冒充真实数值。
- 无法辨认的核苷酸写 `ambiguous` 并在「歧义与争议记录」登记候选解释，**不得猜测或自动纠正**；未知修饰记法按原文逐字记录，不得强行标准化为 2OMe 等。

### 3.3 序列、修饰与测量
- 序列按原件 5′→3′ 书写逐字抄录，保留原始大小写与修饰记法；链角色与方向按原文表头。序列互补性仅作辅助检查，**不得**据此改动悬垂端或错配。
- 化学修饰以 `记录身份 + 链身份 + 坐标类型 + 位置 + 修饰类型` 为单位；位置约定：核苷酸 `1..N`、连接 `link:k-k+1`、末端 `5prime`/`3prime`、偶联 `conjugate:<site>`、未知 `unknown`。
- 测量指标严格区分 `remaining_expression_pct`（剩余表达率）与 `inhibition_pct`（抑制率）及 `ic50_nM`，**不可互相折算**；浓度与时间保留原始数值与单位（如 `10 nM`、`48 h`），不要自行换算后覆盖原文。
- 一条双链可对应多个实验条件与多个测量；同一化合物在不同浓度/时间/细胞系下的测量须分别记录并绑定对应证据。

### 3.4 C1 级准入证据
- `标注来源` 填 `independent_ai`；`字段验证状态` 从 `independently_verified` / `source_supported` / `structurally_valid` / `model_agreement_only` / `conflicting` / `unverified` / `ambiguous` 中选择，C1 行至少达到 `source_supported` 或 `structurally_valid` 或 `independently_verified`。
- 两个 AI 给出相同答案**不等于**科研正确；序列校验通过**不自动**验证修饰与测量。

## 4. 完成后请交付

1. 机器可读标注 JSON（符合 Schema）或已填写的 Excel 工作簿；
2. 简短说明：每张表的有效记录计数依据、排除项、歧义清单、无法判读的位置；
3. 不要给出任何「人工确认」结论，也不要评价 Helix 的表现（你看不到 Helix 预测）。

## 5. 后续由负责人执行

负责人收到独立 AI 标注后，将使用 `nucleic.brr_gold_pipeline.import_annotation_json()` 或 `import_annotation()` 冻结为不可变版本（默认 `C1`、`partially_verified`），再与 Helix 预测做差异分析与人工仲裁；仅经负责人逐条真实人工确认与复核的记录才可能进入 A1/A2。
"""
    (PKG / "ANNOTATION_PROMPT.md").write_text(prompt, encoding="utf-8")


def main() -> None:
    manifest = json.loads(EVIDENCE_MANIFEST.read_text(encoding="utf-8"))
    split = json.loads(SPLIT.read_text(encoding="utf-8"))
    by_pub = {it["publication"]: it for it in split["items"]}
    by_key = {(it["publication"], str(it["physical_page"]), it["table_id"]): it for it in manifest["items"]}

    quality = _audit_evidence(manifest)
    assert quality["all_present_hash_blind_ok"], "17 张原件证据核查未通过"

    batch_items = []
    for pub, page, tid, box, rationale, qnote in BATCH01:
        key = (pub, "" if page is None else str(page), tid)
        assert key in by_key, f"证据清单缺少 {key}"
        ev = dict(by_key[key])
        ev["crop_box"] = box
        ev["selection_rationale_batch01"] = rationale
        ev["quality_note"] = qnote
        ev["dataset_role"] = by_pub[pub]["dataset_role"]
        ev["historical_diagnostic"] = by_pub[pub]["historical_diagnostic"]
        ev["family_key"] = by_pub[pub]["family_key"]
        batch_items.append(ev)

    if PKG.exists():
        shutil.rmtree(PKG)
    OUT_EVIDENCE.mkdir(parents=True, exist_ok=True)
    rendered = _render_crops(by_pub, batch_items)
    for ev, r in zip(batch_items, rendered):
        ev.update(r)

    _write_prompt()
    catalog = []
    for ev in batch_items:
        catalog.append({
            "公开号": ev["publication"],
            "来源链接": ev["source_url"],
            "原件SHA256": ev["pdf_sha256"],
            "物理页码": "" if ev["physical_page"] is None else str(ev["physical_page"]),
            "印刷页码": ev.get("printed_page", ""),
            "表格ID": ev["table_id"],
            "逻辑表格组ID": "",
            "表类型标签": ";".join(ev["table_type_tags"]),
            "表格标题/上下文": ev.get("table_caption_or_context", ""),
            "高清截图路径": ev["full_page_path"],
            "截图SHA256": ev["full_page_sha256"],
            "400DPI局部路径": ev["high_res_path"],
            "400DPI局部SHA256": ev["high_res_sha256"],
            "抽样类型": ev["sampling"],
            "选择理由": ev["selection_rationale_batch01"],
            "数据集角色": ev["dataset_role"],
            "历史诊断标记": "true" if ev["historical_diagnostic"] else "false",
            "原件有效记录数": "",
            "计数依据": "",
            "排除项及依据": "",
            "盲法标记": "true",
            "系统预测是否展示": "false",
            "范围确认人": "",
            "范围确认日期": "",
            "人工核验人": "",
            "核验日期": "",
        })
    _write_workbook(catalog, quality)
    _write_schema()

    from nucleic.brr_reference_grades import build_blind_package_check
    from openpyxl import load_workbook
    prompt_text = (PKG / "ANNOTATION_PROMPT.md").read_text(encoding="utf-8")
    _wb = load_workbook(WORKBOOK, read_only=True)
    workbook_text = "\n".join(
        " ".join(str(c) for c in row if c is not None)
        for ws in _wb.worksheets for row in ws.iter_rows(values_only=True))
    _wb.close()
    manifest_payload = {
        "protocol": "brr-independent-annotation-batch01-v0.8.2",
        "batch_id": "Helix_Independent_Annotation_Batch01_v0.8.2",
        "table_count": len(batch_items),
        "blind_annotation": True,
        "predictions_included": False,
        "generative_reconstruction_used": False,
        "source_manifest_sha256": _sha256(EVIDENCE_MANIFEST),
        "materials_provided_to_annotator": [
            "5 张真实原件证据（4 张 PDF 150 DPI 全页 + 400 DPI 表格区域局部渲染，1 份 HTML 描述节切片）",
            "batch01_manifest.json（页码、原件哈希与选择依据）",
            "ANNOTATION_PROMPT.md（标注规则与输出要求）",
            "Helix_Independent_Annotation_Workbook_v0.8.2.xlsx（空白标注模板）",
            "Helix_Annotation_Schema_v0.8.2.json（机器可读输出结构）",
        ],
        "expected_annotation_grade": "C1",
        "expected_annotation_source": "independent_ai",
        "real_A_level_gold_standard_count": 0,
        "items": batch_items,
    }
    (PKG / "batch01_manifest.json").write_text(
        json.dumps(manifest_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    blind = build_blind_package_check(manifest_payload,
                                      annotation_workbook=workbook_text,
                                      task_prompt=prompt_text)
    assert blind["blind_isolation_ok"], f"盲法核验失败: {blind}"
    (PKG / "blind_check.json").write_text(json.dumps(blind, ensure_ascii=False, indent=2), encoding="utf-8")
    (PKG / "evidence_quality_report.json").write_text(
        json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8")

    readme = """# Helix 独立 AI 标注任务包 Batch01（v0.8.2）

- `ANNOTATION_PROMPT.md`：可直接复制到独立 ChatGPT 会话的完整提示词（本包不含 Helix 预测答案）。
- `batch01_manifest.json`：5 个表格/逻辑表格组的原件 SHA-256、证据路径与选择依据。
- `evidence_quality_report.json`：v0.8.1 全部 17 张原件证据逐张核查结果。
- `evidence/`：150 DPI 全页原件渲染 + 4 张 400 DPI 表格区域局部渲染 + 1 份出版方 HTML 文本切片（均无生成式重建）。
- 配套交付（在 `output/` 根目录）：`Helix_Independent_Annotation_Workbook_v0.8.2.xlsx`、`Helix_Annotation_Schema_v0.8.2.json`。

本任务产出为独立 AI 参考数据（C1），**不是**真实人工金标准；真实 A1/A2/C1 参考数据当前均为 0 条。
"""
    (PKG / "README.md").write_text(readme, encoding="utf-8")

    print(f"EVIDENCE_AUDIT {quality['total']}/{quality['total']} ok")
    print(f"BATCH01 tables={len(batch_items)} crops={sum(1 for r in rendered if r['high_res_dpi'])}")
    print(f"WORKBOOK {WORKBOOK}")
    print(f"SCHEMA {SCHEMA}")
    print(f"PROMPT {PKG / 'ANNOTATION_PROMPT.md'}")


if __name__ == "__main__":
    main()
