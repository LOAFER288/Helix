"""BR-R1.5：人工标注导入、校验与冻结工具测试（不写正式科研数据库）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

from nucleic.brr_gold_standard import (GOLD_PROTOCOL_VERSION, REQUIRED_SHEETS,
                                       gold_to_reference, import_annotation_workbook,
                                       load_frozen_gold)


def _blank_workbook(path: Path) -> None:
    wb = Workbook()
    wb.remove(wb.active)
    for name in REQUIRED_SHEETS:
        ws = wb.create_sheet(name)
        if name == "专利与表格清单":
            ws.append(["公开号", "表格ID", "物理页码"])
            ws.append(["CN107365771B", "T2", "9"])
        elif name == "原始表格完整标注":
            ws.append(["稳定记录ID", "公开号", "表格ID", "化合物编号", "正义链序列",
                       "反义链序列", "靶基因", "靶基因状态", "人工结论", "人工核验人", "核验日期", "备注"])
            ws.append(["CN107365771B|T2|R01", "CN107365771B", "T2", "D1", "", "", "", "", "", "", "", ""])
        elif name == "化学修饰标注":
            ws.append(["稳定记录ID", "公开号", "修饰位置", "人工结论"])
            ws.append(["MOD_001", "CN107365771B", "", ""])
        elif name == "实验条件标注":
            ws.append(["稳定记录ID", "公开号", "浓度", "人工结论"])
            ws.append(["COND_001", "CN107365771B", "", ""])
        elif name == "实验测量标注":
            ws.append(["稳定记录ID", "公开号", "测量值", "人工结论"])
            ws.append(["MEAS_001", "CN107365771B", "", ""])
        elif name == "正反义链与双链配对":
            ws.append(["稳定记录ID", "公开号", "正义链记录ID", "反义链记录ID", "人工结论"])
            ws.append(["PAIR_001", "CN107365771B", "", "", ""])
        elif name == "跨表格关系标注":
            ws.append(["稳定记录ID", "公开号", "人工结论"])
            ws.append(["REL_001", "CN107365771B", ""])
        elif name == "歧义与争议记录":
            ws.append(["稳定记录ID", "公开号", "仲裁结论", "复核人"])
            ws.append(["AMB_001", "CN107365771B", "", ""])
        elif name == "独立复核及仲裁记录":
            ws.append(["稳定记录ID", "公开号", "仲裁结论"])
        else:
            ws.append(["项目", "内容"])
    wb.save(path)


def _fill_one(path: Path) -> None:
    wb = load_workbook(path)
    ws = wb["原始表格完整标注"]
    ws["E2"] = "AUGCUAGC"
    ws["F2"] = "GCUAGCAU"
    ws["G2"] = "CTNNB1"
    ws["H2"] = "reported"
    ws["I2"] = "confirmed_correct"
    ws["J2"] = "独立核验人A"
    ws["K2"] = "2026-12-25"
    wb.save(path)


class TestBrrGoldStandard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="brr_gold_")
        self.root = Path(self.tmp.name)
        self.wb = self.root / "blank.xlsx"
        _blank_workbook(self.wb)

    def tearDown(self):
        self.tmp.cleanup()

    def test_blank_workbook_not_counted_as_A(self):
        out = import_annotation_workbook(self.wb, output_dir=self.root / "frozen",
                                         dataset_version="v0-test-blank")
        self.assertEqual(out["status"], "frozen_not_counted_as_A")
        self.assertEqual(out["A_level_record_count"], 0)
        self.assertFalse(list((self.root / "frozen").glob("*.sqlite3")))

    def test_real_independent_A_freeze_and_reproduce(self):
        _fill_one(self.wb)
        out = import_annotation_workbook(self.wb, output_dir=self.root / "frozen",
                                         dataset_version="v0-test-A",
                                         is_independent_human=True, declared_grade="A")
        self.assertEqual(out["status"], "frozen")
        self.assertEqual(out["A_level_record_count"], 1)
        loaded = load_frozen_gold(out["manifest_path"])
        self.assertTrue(loaded["reproducible"])
        self.assertEqual(loaded["gold"]["content_hash"], out["manifest"]["content_hash"])
        ref = gold_to_reference(loaded["gold"], "CN107365771B")
        self.assertEqual(ref["reference_level"], "A")
        self.assertEqual(len(ref["records"]), 1)
        self.assertEqual(ref["records"][0]["sequence"]["sense"]["raw"], "AUGCUAGC")

    def test_C_level_and_simulated_never_count_as_A(self):
        _fill_one(self.wb)
        out_c = import_annotation_workbook(self.wb, output_dir=self.root / "c",
                                           dataset_version="v0-test-C",
                                           is_independent_human=True, declared_grade="C")
        self.assertEqual(out_c["A_level_record_count"], 0)
        gold = load_frozen_gold(out_c["manifest_path"])["gold"]
        with self.assertRaises(ValueError):
            gold_to_reference(gold, "CN107365771B")
        out_sim = import_annotation_workbook(self.wb, output_dir=self.root / "sim",
                                             dataset_version="v0-test-sim",
                                             is_independent_human=False, declared_grade="A")
        self.assertEqual(out_sim["A_level_record_count"], 0)

    def test_illegal_sequence_character_rejected_without_autocorrect(self):
        _fill_one(self.wb)
        wb = load_workbook(self.wb)
        wb["原始表格完整标注"]["E2"] = "AUGCUAGI"  # 非法 I，禁止自动改写
        wb.save(self.wb)
        out = import_annotation_workbook(self.wb, output_dir=self.root / "bad",
                                         dataset_version="v0-test-bad")
        self.assertEqual(out["status"], "validation_failed")
        self.assertTrue(any("非法字符" in e for e in out["errors"]))
        self.assertEqual(load_workbook(self.wb)["原始表格完整标注"]["E2"].value, "AUGCUAGI")

    def test_duplicate_id_and_reference_integrity(self):
        _fill_one(self.wb)
        wb = load_workbook(self.wb)
        ws = wb["原始表格完整标注"]
        ws.append(["CN107365771B|T2|R01", "CN107365771B", "T2", "D1", "", "", "", "",
                   "confirmed_error", "独立核验人A", "2026-12-25", ""])
        wb.save(self.wb)
        out = import_annotation_workbook(self.wb, output_dir=self.root / "dup",
                                         dataset_version="v0-test-dup")
        self.assertEqual(out["status"], "validation_failed")
        self.assertTrue(any("重复记录ID" in e for e in out["errors"]))

        # 引用不存在的稳定记录 ID
        _blank_workbook(self.wb)
        wb = load_workbook(self.wb)
        wb["化学修饰标注"]["A2"] = "NOT_EXISTS"
        wb["化学修饰标注"]["D2"] = "confirmed_correct"
        wb.save(self.wb)
        out2 = import_annotation_workbook(self.wb, output_dir=self.root / "ref",
                                          dataset_version="v0-test-ref")
        self.assertEqual(out2["status"], "validation_failed")
        self.assertTrue(any("引用不存在" in e for e in out2["errors"]))

    def test_arbitration_requires_reviewer(self):
        _fill_one(self.wb)
        wb = load_workbook(self.wb)
        wb["歧义与争议记录"]["C2"] = "按原件采纳 AUG"
        wb.save(self.wb)
        out = import_annotation_workbook(self.wb, output_dir=self.root / "arb",
                                         dataset_version="v0-test-arb")
        self.assertEqual(out["status"], "validation_failed")
        self.assertTrue(any("缺少复核人" in e for e in out["errors"]))


if __name__ == "__main__":
    unittest.main()
