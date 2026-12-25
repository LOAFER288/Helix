"""BR-R1.6：独立标注任务包、新版工作簿与 JSON Schema 兼容性测试。"""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

from nucleic.brr_gold_pipeline import (
    REQUIRED_SHEETS, _load_sheets_from_xlsx, _validate_rows,
    import_annotation, import_annotation_json, load_frozen_version,
)
from nucleic.brr_reference_grades import build_blind_package_check

AGENT = Path(__file__).resolve().parents[1]
ROOT = AGENT.parent
PKG = ROOT / "output/Helix_Independent_Annotation_Batch01_v0.8.2"
WORKBOOK = ROOT / "output/Helix_Independent_Annotation_Workbook_v0.8.2.xlsx"
SCHEMA = ROOT / "output/Helix_Annotation_Schema_v0.8.2.json"
EVIDENCE_MANIFEST = ROOT / "output/brr_work/brr1_evidence_manifest.json"


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class TestBRR082AnnotationPackage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads((PKG / "batch01_manifest.json").read_text(encoding="utf-8"))
        cls.evidence = json.loads(EVIDENCE_MANIFEST.read_text(encoding="utf-8"))
        cls.schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        cls.sheets = _load_sheets_from_xlsx(WORKBOOK)
        cls.expected_pubs = {it["publication"] for it in cls.manifest["items"]}
        cls.expected_tables = {(it["publication"], it["table_id"]) for it in cls.manifest["items"]}

    def test_01_schema_covers_all_sheets_and_c1_only(self):
        self.assertEqual(self.schema["properties"]["protocol_version"]["const"], "brr-gold-pipeline-v0.8.2")
        self.assertEqual(self.schema["properties"]["declared_grade"]["const"], "C1")
        self.assertEqual(self.schema["properties"]["annotation_source"]["const"], "independent_ai")
        defined = self.schema["properties"]["sheets"]["properties"]
        self.assertEqual(set(defined), set(self.sheets))
        wb = load_workbook(WORKBOOK, read_only=True)
        try:
            for sheet in REQUIRED_SHEETS:
                self.assertIn(sheet, defined)
                headers = [str(c) for c in next(wb[sheet].iter_rows(values_only=True)) if c]
                self.assertEqual(set(defined[sheet]["items"]["properties"]), set(headers))
        finally:
            wb.close()

    def test_02_evidence_quality_17_and_blind_isolation(self):
        quality = json.loads((PKG / "evidence_quality_report.json").read_text(encoding="utf-8"))
        self.assertEqual(quality["total"], 17)
        self.assertTrue(quality["all_present_hash_blind_ok"])
        blind = json.loads((PKG / "blind_check.json").read_text(encoding="utf-8"))
        self.assertTrue(blind["blind_isolation_ok"])
        self.assertEqual(blind["forbidden_content_hits"], [])
        self.assertTrue(self.manifest["blind_annotation"])
        self.assertFalse(self.manifest["generative_reconstruction_used"])
        self.assertEqual(self.manifest["real_A_level_gold_standard_count"], 0)

    def test_03_batch01_crops_and_hashes(self):
        self.assertEqual(self.manifest["table_count"], 5)
        crops = 0
        for it in self.manifest["items"]:
            full = PKG / it["full_page_path"]
            self.assertTrue(full.exists())
            self.assertEqual(_sha256(full), it["full_page_sha256"])
            src = next(x for x in self.evidence["items"]
                       if x["publication"] == it["publication"] and x["table_id"] == it["table_id"])
            self.assertEqual(it["pdf_sha256"], src["pdf_sha256"])
            self.assertEqual(it["screenshot_sha256"], src["screenshot_sha256"])
            if it["high_res_path"]:
                crops += 1
                crop = PKG / it["high_res_path"]
                self.assertTrue(crop.exists())
                self.assertEqual(_sha256(crop), it["high_res_sha256"])
                self.assertEqual(it["high_res_dpi"], 400)
        self.assertEqual(crops, 4)

    def test_04_blank_workbook_passes_validation_and_yields_zero_real_reference(self):
        checked = _validate_rows(self.sheets, expected_publications=self.expected_pubs,
                                 expected_tables=self.expected_tables,
                                 source_manifest=self.evidence,
                                 declared_source="independent_ai", declared_grade="C1")
        self.assertEqual(checked["errors"], [])
        self.assertEqual(checked["warnings"], [])
        with tempfile.TemporaryDirectory() as td:
            res = import_annotation(xlsx_path=WORKBOOK, output_dir=td,
                                    dataset_version="blank_template_check",
                                    declared_grade="C1", declared_source="independent_ai",
                                    source_manifest=self.evidence,
                                    expected_publications=self.expected_pubs,
                                    expected_tables=self.expected_tables)
            self.assertEqual(res["status"], "frozen_not_counted_as_A")
            self.assertTrue(res["frozen"])
            self.assertEqual(res["A1_count"], 0)
            self.assertEqual(res["A2_count"], 0)
            self.assertEqual(res["C1_count"], 0)
            self.assertFalse(res["counted_as_real_A_level"])
            self.assertEqual(res["manifest"]["reference_scope"], "partially_verified")

    def test_05_excel_and_json_share_same_core_validation_and_freeze(self):
        """同一份 C1 标注分别经 Excel 与 JSON 导入，规范化内容哈希必须一致。"""
        catalog = self.sheets["专利与表格清单"]
        first = catalog[0]
        columns = {name: list(self.schema["properties"]["sheets"]["properties"][name]["items"]["properties"])
                   for name in self.sheets}

        def blank_row(sheet: str, **overrides):
            return {c: "" for c in columns[sheet]} | overrides

        base_id = "CN107365771B|T2|R01"
        base = blank_row(
            "原始表格完整标注",
            稳定记录ID=base_id, 公开号="CN107365771B", 物理页码="9", 表格ID="T2", 表格行="1",
            证据定位="p9|T2|R1|C1-C4", 原始证据哈希=first["原件SHA256"],
            化合物编号="D1", 正义链序列="mCmAmGmUmUmAmUGGUCCAUCA", 反义链序列="UUAGAAAGCUGAUGGACCAUAACUG",
            字段状态="reported", 标注来源="independent_ai", 参考等级="C1",
            字段验证状态="source_supported",
        )
        meas = blank_row(
            "实验测量标注",
            稳定记录ID="CN107365771B|T2|R01|MEAS01", 父记录ID=base_id,
            公开号="CN107365771B", 表格ID="T2", 测量编号="M01",
            指标类型="inhibition_pct", 测量值="88", 测量单位="%",
            证据定位="p10|T4|R1|C2", 原始证据哈希=first["原件SHA256"],
            字段状态="reported", 标注来源="independent_ai", 参考等级="C1",
            字段验证状态="source_supported",
        )
        rows = {name: [] for name in self.sheets}
        rows["专利与表格清单"] = catalog
        rows["原始表格完整标注"] = [base]
        rows["实验测量标注"] = [meas]

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            json_path = tmp / "annotation.json"
            json_path.write_text(json.dumps({
                "protocol_version": "brr-gold-pipeline-v0.8.2",
                "schema_version": "brr-gold-schema-v0.8.2",
                "batch_id": "Helix_Independent_Annotation_Batch01_v0.8.2",
                "annotation_source": "independent_ai",
                "declared_grade": "C1",
                "sheets": rows,
            }, ensure_ascii=False), encoding="utf-8")

            xlsx_path = tmp / "annotation.xlsx"
            wb = Workbook()
            wb.remove(wb.active)
            for name, cols in columns.items():
                ws = wb.create_sheet(name)
                ws.append(cols)
                for r in rows[name]:
                    ws.append([r.get(c, "") for c in cols])
            wb.save(xlsx_path)

            common = dict(dataset_version="same_content_v082", declared_grade="C1",
                          declared_source="independent_ai", source_manifest=self.evidence,
                          expected_publications=self.expected_pubs, expected_tables=self.expected_tables)
            rj = import_annotation_json(json_path, output_dir=tmp / "frozen_json", **common)
            rx = import_annotation(xlsx_path=xlsx_path, output_dir=tmp / "frozen_xlsx", **common)
            self.assertEqual(rj["status"], "frozen_not_counted_as_A")
            self.assertEqual(rx["status"], "frozen_not_counted_as_A")
            self.assertEqual(rj["manifest"]["content_hash"], rx["manifest"]["content_hash"])
            self.assertEqual(rj["C1_count"], 2)
            self.assertEqual(rx["C1_count"], 2)
            self.assertEqual(rj["A1_count"], 0)
            self.assertEqual(rj["A2_count"], 0)
            self.assertFalse(rj["counted_as_real_A_level"])
            loaded = load_frozen_version(rj["manifest_path"])
            self.assertEqual(loaded["manifest"]["content_hash"], rj["manifest"]["content_hash"])


if __name__ == "__main__":
    unittest.main()
