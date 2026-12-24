"""从真实专利 CN107365771B 原文定位并生成候选金标准（辅助定位，需人工逐条核对）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nucleic.documents import extract_pdf_pages, parse_st25

DEFAULT_PDF = Path("E:/云端RAG智能体系统/output/milestone-b-pilot/patents/CN107365771B.pdf")
DEFAULT_OUT = Path(__file__).resolve().parent / "patent_gold.json"


def build(pdf_path: Path = DEFAULT_PDF) -> dict:
    pages = extract_pdf_pages(pdf_path)
    native = [p for p in pages["pages"] if p["confidence"] == "native"]
    joined = "\n".join(p["text"] for p in native)
    offsets: list[tuple[int, int, int]] = []
    cursor = 0
    for p in native:
        offsets.append((cursor, cursor + len(p["text"]), p["physical_page"]))
        cursor += len(p["text"]) + 1

    def page_of(offset: int) -> int | None:
        for a, b, pn in offsets:
            if a <= offset < b:
                return pn
        return None

    entries = parse_st25(joined, page_resolver=page_of)
    return {
        "source": "CN107365771B（广州市锐博生物科技有限公司，授权公告日 2020.11.10，PDF 文本层 + 内嵌 ST.25 序列表）",
        "verification": "依据 PDF 第 14-17 页序列表、第 2 页权利要求、第 9-10 页实施例与表4逐项核对；程序辅助定位，人工逐条核对原文",
        "gold_status": "developer_assisted_candidate_gold（未由独立第三人复核，不宣称为最终人工金标准）",
        "sequences": [
            {"seq_id_no": e["seq_id_no"], "sequence": e["sequence"], "moltype": e["moltype"],
             "declared_length": e["declared_length"], "physical_page": e["physical_page"]}
            for e in entries
        ],
        "duplex_pairs": [[1, 2], [3, 4], [5, 6], [7, 8], [9, 10], [11, 12], [13, 14]],
        "modification_rules": [
            {"scope": "sense_strand_7_nt_from_5_and_3_end", "standard_code": "2OMe",
             "position_rule": "1-7,19-25",
             "evidence": "说明书 [0078] mA/mU/mC/mG 为 2'-O-Me；[0105] SS 链 5' 端起 7 个与 3' 端起 7 个核苷酸经 2'-O-Me 修饰",
             "physical_page": 11,
             "status": "partial_rule_only（完整逐位修饰见第 8 页表2 图像，当前环境无本地 OCR）"}
        ],
        "measurements": [
            {"compound_id": cid, "raw_value": str(v), "numeric_value": v, "raw_unit": "%",
             "metric_type": "silencing_percent", "cell_line": "HeLa", "concentration": "100nM",
             "time": "48h",
             "assay_definition": "Real-Time PCR 抑制率 = (NC组mRNA相对水平 - siRNA组) / NC组mRNA相对水平",
             "physical_page": 10, "table_id": "表4", "table_col": i + 2}
            for i, (cid, v) in enumerate(zip(
                ["D1", "D2", "D3", "D4", "D5", "D6", "D7"], [88, 90, 90, 89, 87, 91, 62]))
        ],
        "cross_source_candidate_relations": [
            {"compound_id": f"D{i}", "seq_id_no_pair": [2 * i - 1, 2 * i],
             "basis": "CMsiRNAdb 官方 TSV 中 CN107365771B 的 D1-D7 与双链对应关系（交叉来源候选，非独立人工核对）"}
            for i in range(1, 8)
        ],
    }


if __name__ == "__main__":
    data = build()
    DEFAULT_OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {DEFAULT_OUT}: {len(data['sequences'])} sequences, {len(data['measurements'])} measurements")
