"""BR-R1.2/R1.3：准备原始表格盲法证据材料（真实 PDF/出版方 HTML 渲染，禁止生成式重建）。

用法（在 my_agent 目录）：python evaluation/brr/brr1_prepare_evidence.py
输出：../output/brr_work/evidence/ 与 ../output/brr_work/brr1_evidence_manifest.json
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

import pymupdf

AGENT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(AGENT))
ROOT = AGENT.parent
OUT = ROOT / "output/brr_work/evidence"
MANIFEST = ROOT / "output/brr_work/brr1_evidence_manifest.json"
SPLIT = ROOT / "output/br_work/br2_dataset_split.json"
DPI = 150

# (公开号, 物理页, 表格ID, 表类型标签, 标题/上下文线索, 抽样类型, 选择理由)
SELECTION = [
    ("CN107365771B", 9, "T2", ["native_text_table", "bitmap_embedded", "sequence_listing"],
     "表2为siRNA分子序列表", "control", "已知 B++ 专项整改成功对照，嵌入位图修饰表"),
    ("CN107365771B", 10, "T4", ["native_text_table", "experiment_table"],
     "表4所示，针对CTNNB1靶基因", "control", "已知可成功处理的实验抑制率表"),
    ("CN107365771B", 12, "T7", ["native_text_table", "experiment_table", "multi_condition"],
     "表7不同细胞系中RM-2的抑制率比较(％)", "control", "跨细胞系条件与测量表"),
    ("CN107365771B", 14, "TSEQ_1_4", ["sequence_listing", "cross_page"],
     "表 1/4 页", "control", "跨页序列表第 1 页（与 15–17 页构成逻辑表）"),
    ("CN107365771B", 15, "TSEQ_2_4", ["sequence_listing", "cross_page"],
     "表 2/4 页", "control", "跨页序列表第 2 页"),
    ("CN112020556A", 188, "SCAN_P188", ["fullpage_scan", "wireless", "experiment_table"],
     "多组脊椎动物基因的数千个不同siRNA设计的mRNA敲落的直接测量", "risk_oriented",
     "历史失败专利 CN112020556A 扫描页；BR-3 低成本筛查命中 nM/%"),
    ("CN112020556A", 212, "SCAN_P212", ["fullpage_scan", "wireless", "experiment_table", "multi_header"],
     "%食蟹猴信息残留 / 双链体名称 / 10nM与0.1nM的百分比", "risk_oriented",
     "历史 0 实验/0 测量专利；BR-4 局部 OCR 恢复 120 条读数候选（需盲法核对）"),
    ("CN112020556A", 236, "SCAN_P236", ["fullpage_scan", "wireless", "experiment_table"],
     "食蟹猴信息残留0.1nM的百分比（%）", "risk_oriented",
     "历史失败专利扫描测量表续页，检验跨列数值与单位"),
    ("WO2023003922A1", 200, "SCAN_P200", ["fullpage_scan", "sequence_listing"],
     "SEQID :ON CAAGAAUGAUAUUUCCUGUU", "risk_oriented",
     "514 页全扫描历史失败专利；OCR 曾出现 IGUCTITTAATIATUAAGTIIUAAIIG 等疑似字符"),
    ("WO2023003922A1", 396, "SCAN_P396", ["fullpage_scan", "wireless", "experiment_table", "multi_header"],
     "0.1 nM / 1 nM / 10 nM % remaining message STDEV Duplex Name", "risk_oriented",
     "历史 0 实验/0 测量专利的真实多列扫描测量表，含剩余表达率与标准偏差"),
    ("WO2023003922A1", 400, "SCAN_P400", ["fullpage_scan", "wireless", "experiment_table", "cross_page"],
     "0.1 nM / 10 nM / 1 nM % remaining STDEV Duplex Name", "risk_oriented",
     "与 p396 同结构的扫描测量表，检验跨页/多表混合"),
    ("WO2023138663A1", 104, "T4", ["fullpage_scan", "sequence_listing"],
     "表4.检测引物的序列参见如下", "random", "扫描专利中的SEQ ID序列表，含引物与序列"),
    ("WO2023138663A1", 106, "T7", ["fullpage_scan", "duplex_pair", "sequence_listing"],
     "表7.有义链和反义链的核酸序列的裸序列", "random", "双链配对与正反义链序列表"),
    ("WO2023138663A1", 108, "T10", ["fullpage_scan", "sequence_listing"],
     "表10.Taqman引物信息表", "random", "混合SEQ ID与引物序列的扫描表"),
    ("WO2024039776A3", 8, "T2", ["fullpage_scan", "sequence_listing"],
     "Table 2 / SEQ ID", "random", "验证集 10 页小扫描件的序列表"),
    ("WO2024187190A3", 5, "ISR_SEQ", ["fullpage_scan", "sequence_listing"],
     "SEQ ID / %", "random", "开发集小扫描件，国际检索报告序列表"),
]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _printed_page(text: str, physical: int) -> str:
    m = re.search(r"(\d+)\s*/\s*(\d+)\s*页|(\d+)/(\d+)页", text)
    if m:
        nums = [g for g in m.groups() if g]
        return f"{nums[0]}/{nums[1]}页" if len(nums) >= 2 else str(physical)
    return ""


def _context(text: str, clue: str) -> str:
    pos = text.find(clue)
    if pos < 0:
        return text[:300].replace("\n", " ")
    return text[max(0, pos - 120):pos + 260].replace("\n", " ")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    split = json.loads(SPLIT.read_text(encoding="utf-8"))
    by_pub = {it["publication"]: it for it in split["items"]}
    items = []
    for pub, page, tid, tags, clue, sampling, rationale in SELECTION:
        it = by_pub[pub]
        pdf = Path(it["pdf_path"])
        doc = pymupdf.open(pdf)
        pg = doc[page - 1]
        text = pg.get_text()
        png = OUT / f"{pub}_p{page:03d}_{tid}.png"
        pix = pg.get_pixmap(dpi=DPI, alpha=False)
        pix.save(png)
        doc.close()
        printed = _printed_page(text, page)
        items.append({
            "publication": pub, "physical_page": page, "printed_page": printed,
            "table_id": tid, "table_type_tags": tags, "sampling": sampling,
            "selection_rationale": rationale, "table_caption_or_context": clue,
            "page_context_excerpt": _context(text, clue)[:400],
            "source_url": it["source_url"], "pdf_sha256": it["pdf_sha256"],
            "screenshot_path": str(png.relative_to(ROOT)).replace("\\", "/"),
            "screenshot_sha256": _sha256(png), "screenshot_dpi": DPI,
            "evidence_origin": "real_pdf_page_render_no_generative_reconstruction",
            "blind_annotation": True,
            "system_prediction_included": False,
        })
        print(f"RENDER {pub} p{page} {tid} -> {png.name}", flush=True)

    # 出版方描述文本层代表表（US20240309370A1 desc_t14，真实 HTML 切片，不重建图像）
    from nucleic.description_html import parse_description_tables
    pub = "US20240309370A1"
    it = by_pub[pub]
    html_path = Path(it["html_aux"])
    if not html_path.is_absolute():
        html_path = ROOT / html_path
    html_text = html_path.read_text(encoding="utf-8", errors="replace")
    table = next(t for t in parse_description_tables(html_text)["tables"] if t["table_id"] == "desc_t14")
    slice_path = OUT / f"{pub}_desc_t14.html.txt"
    slice_path.write_text("\n".join(" | ".join(r) for r in table["rows"]), encoding="utf-8")
    items.append({
        "publication": pub, "physical_page": "", "printed_page": "",
        "table_id": "desc_t14", "table_type_tags": ["publisher_html_description", "wired", "modification_sequence"],
        "sampling": "random", "selection_rationale": "美专描述文本层含化学修饰的双链序列表（L1 候选来源）",
        "table_caption_or_context": "TABLE / (SEQ ID NO: 126) / cuuAcGcuGAGuAcuucGAdTsdT",
        "page_context_excerpt": " | ".join(table["rows"][0][:4])[:400],
        "source_url": it["source_url"], "pdf_sha256": it["pdf_sha256"],
        "screenshot_path": str(slice_path.relative_to(ROOT)).replace("\\", "/"),
        "screenshot_sha256": _sha256(slice_path), "screenshot_dpi": None,
        "evidence_origin": "publisher_html_description_excerpt_no_generative_reconstruction",
        "blind_annotation": True, "system_prediction_included": False,
    })
    manifest = {
        "protocol": "brr1-blind-evidence-v0.8.1",
        "table_count": len(items),
        "blind_annotation": True,
        "system_predictions_separated": True,
        "generative_reconstruction_used": False,
        "items": items,
    }
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"WROTE {MANIFEST} tables={len(items)}")


if __name__ == "__main__":
    main()
