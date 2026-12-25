"""BR-R0.10 / BR-R1.5 / BR-R1.7：v0.8.2 金标准流水线、准入、范围与端到端闭环测试。

所有测试数据均标为 synthetic_test，不进入真实参考集。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from openpyxl import load_workbook

AGENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT / "evaluation/brr"))

from nucleic.br_eval import evaluate_patent  # noqa: E402
from nucleic.brr_diff_arbitration import analyze_differences  # noqa: E402
from nucleic.brr_gold_pipeline import (  # noqa: E402
    FrozenVersionConflict, GOLD_SCHEMA_VERSION, PIPELINE_VERSION, REQUIRED_SHEETS,
    _canonical_hash, gold_to_reference_v082, import_annotation,
    import_annotation_json, load_frozen_version, validate_version_name,
)
from evaluation.brr.brr2_e2e_validation import (  # noqa: E402
    PUB, SEQ_A, SEQ_S, _mutate, _predictions_from_reference,
    build_synthetic_json, build_synthetic_workbook,
)


def _grade_args(**overrides):
    base = dict(declared_grade="A1", declared_source="independent_human",
                declared_scope="scoped_complete", is_independent_human=True)
    base.update(overrides)
    return base


def _import(wb: Path, out: Path, version: str = "synth_v1", **overrides):
    return import_annotation(wb, output_dir=out, dataset_version=version, **_grade_args(**overrides))


def _canonical_of(gold: dict) -> str:
    return _canonical_hash({k: v for k, v in gold.items()
                            if k not in ("content_hash", "raw_file_sha256", "raw_file_name", "frozen_at")})


class TestBrrV082Immutability(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="brr082_imm_")
        self.root = Path(self.tmp.name)
        self.wb = build_synthetic_workbook(self.root / "wb.xlsx")
        self.out = self.root / "frozen"

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_version_same_content_idempotent(self):
        a = _import(self.wb, self.out)
        b = _import(self.wb, self.out)
        self.assertEqual(a["status"], "frozen")
        self.assertEqual(b["status"], "frozen_idempotent")
        self.assertEqual(a["manifest"]["content_hash"], b["manifest"]["content_hash"])

    def test_same_version_different_content_rejected(self):
        _import(self.wb, self.out)
        w = load_workbook(self.wb)
        w["原始表格完整标注"]["S2"] = "90"  # 修改测量值
        w.save(self.wb)
        with self.assertRaises(FrozenVersionConflict):
            _import(self.wb, self.out)

    def test_post_freeze_modification_of_measurement_modification_association(self):
        _import(self.wb, self.out)
        baseline = load_frozen_version(self.out / "synth_v1/manifest.json")["gold"]["content_hash"]
        for sheet, cell, value in (
            ("实验测量标注", "H2", "20"),      # 测量值 88 -> 20
            ("化学修饰标注", "F2", "9"),       # 修饰位置 2 -> 9
            ("跨表格关系标注", "D2", "T3"),    # 跨表格关系目标变化
        ):
            w = load_workbook(self.wb)
            w[sheet][cell] = value
            w.save(self.wb)
            with self.assertRaises(FrozenVersionConflict):
                _import(self.wb, self.out)
            self.assertEqual(load_frozen_version(self.out / "synth_v1/manifest.json")["gold"]["content_hash"],
                             baseline)

    def test_tamper_raw_workbook_manifest_content_detected(self):
        a = _import(self.wb, self.out)
        raw = self.out / "synth_v1/raw_workbook.xlsx"
        manifest = self.out / "synth_v1/manifest.json"
        content = self.out / "synth_v1/content.json"
        originals = {p: p.read_bytes() for p in (raw, manifest, content)}
        try:
            raw.write_bytes(originals[raw] + b"tampered")
            with self.assertRaises(ValueError):
                load_frozen_version(manifest)
            raw.write_bytes(originals[raw])
            m = json.loads(originals[manifest].decode("utf-8"))
            m["content_hash"] = "0" * 64
            manifest.write_text(json.dumps(m), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_frozen_version(manifest)
            manifest.write_bytes(originals[manifest])
            c = json.loads(originals[content].decode("utf-8"))
            c["sheets"]["原始表格完整标注"][0]["备注"] = "tampered"
            content.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_frozen_version(manifest)
        finally:
            for p, b in originals.items():
                p.write_bytes(b)
        self.assertTrue(load_frozen_version(manifest)["reproducible"])
        self.assertEqual(a["manifest"]["content_hash"], baseline_hash(a))

    def test_injected_write_exception_leaves_no_frozen_manifest(self):
        with self.assertRaises(RuntimeError):
            _import(self.wb, self.out, inject_exception_at="manifest")
        self.assertFalse((self.out / "synth_v1/manifest.json").exists())
        # 失败后可恢复重新冻结
        ok = _import(self.wb, self.out)
        self.assertTrue(ok["frozen"])

    def test_concurrent_freeze_requests(self):
        w2 = load_workbook(self.wb)
        w2["原始表格完整标注"]["S2"] = "90"
        w2.save(self.root / "wb2.xlsx")
        results = []
        errors = []

        def worker(path, version):
            try:
                results.append(_import(path, self.out, version))
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=(self.wb, "synth_v1"))
        t2 = threading.Thread(target=worker, args=(self.root / "wb2.xlsx", "synth_v1"))
        t1.start(); t2.start(); t1.join(); t2.join()
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], FrozenVersionConflict)
        self.assertTrue((self.out / "synth_v1/manifest.json").exists())

    def test_illegal_version_names_rejected(self):
        for bad in ("../escape", "a/b", "a\\b", "", "..", "CON", "x" * 70):
            with self.assertRaises(ValueError):
                validate_version_name(bad)
        self.assertEqual(validate_version_name("v0.8.2-rc1"), "v0.8.2-rc1")

    def test_revision_requires_parent_and_reason(self):
        _import(self.wb, self.out, "synth_v1")
        w = load_workbook(self.wb)
        w["原始表格完整标注"]["S2"] = "90"
        w.save(self.wb)
        with self.assertRaises(ValueError):
            _import(self.wb, self.out, "synth_v2")
        rev = _import(self.wb, self.out, "synth_v2", parent_version="synth_v1",
                      revision_reason="synthetic revision")
        self.assertEqual(rev["manifest"]["lineage"]["parent_version"], "synth_v1")
        self.assertEqual(next(r["测量值"] for r in load_frozen_version(
            self.out / "synth_v1/manifest.json")["gold"]["sheets"]["实验测量标注"]), "88")
        self.assertNotEqual(rev["manifest"]["content_hash"],
                            load_frozen_version(self.out / "synth_v1/manifest.json")["manifest"]["content_hash"])


def baseline_hash(out):
    return out["manifest"]["content_hash"]


class TestBrrV082AdmissionAndSheets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="brr082_adm_")
        self.root = Path(self.tmp.name)
        self.wb = build_synthetic_workbook(self.root / "wb.xlsx")
        self.out = self.root / "frozen"

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_annotator_or_remark_never_admitted(self):
        w = load_workbook(self.wb)
        ws = w["原始表格完整标注"]
        for col in range(1, ws.max_column + 1):
            if ws.cell(1, col).value not in ("稳定记录ID", "公开号", "物理页码", "表格ID",
                                             "表格行", "证据定位", "标注人", "备注"):
                ws.cell(2, col).value = None
        ws.cell(2, 24).value = "标注人X"
        ws.cell(2, 30).value = "仅备注"
        for name in ("正反义链与双链配对", "化学修饰标注", "实验条件标注",
                     "实验测量标注", "跨表格关系标注", "独立复核及仲裁记录"):
            w[name].delete_rows(2, w[name].max_row - 1)
        w.save(self.wb)
        out = _import(self.wb, self.out)
        admitted = load_frozen_version(out["manifest_path"])["gold"]["sheets"].get("原始表格完整标注", [])
        self.assertFalse(any(r["稳定记录ID"] == f"{PUB}|T1|R01" for r in admitted))

    def test_single_bool_cannot_promote_C1_to_A1(self):
        out = _import(self.wb, self.out, declared_grade="C1", declared_source="independent_ai",
                      is_independent_human=True)
        self.assertEqual(out["A1_count"], 0)
        self.assertEqual(out["A2_count"], 0)
        loaded = load_frozen_version(out["manifest_path"])
        self.assertFalse(loaded["manifest"]["counted_as_real_A_level"])
        with self.assertRaises(ValueError):
            gold_to_reference_v082(loaded["gold"], PUB, reference_level="A")

    def test_human_sampling_does_not_promote_all_records(self):
        # 仅对 T1|R01 有人工确认；R02 的确认字段清空
        w = load_workbook(self.wb)
        ws = w["原始表格完整标注"]
        for col in range(1, ws.max_column + 1):
            if ws.cell(1, col).value in ("人工确认人", "人工确认日期", "人工确认结论"):
                ws.cell(3, col).value = None
        w.save(self.wb)
        out = _import(self.wb, self.out)
        gold = load_frozen_version(out["manifest_path"])["gold"]
        admitted_ids = [r["稳定记录ID"] for r in gold["sheets"]["原始表格完整标注"]]
        self.assertIn(f"{PUB}|T1|R01", admitted_ids)
        self.assertNotIn(f"{PUB}|T1|R02", admitted_ids)
        self.assertFalse(any(r.get("父记录ID") == f"{PUB}|T1|R02"
                             for sheet, rows in gold["sheets"].items()
                             if sheet not in ("歧义与争议记录", "独立复核及仲裁记录") for r in rows))
        self.assertTrue(any("parent_record_not_human_confirmed" in str(e.get("reason", ""))
                            for e in gold["excluded_records"]))

    def test_all_annotation_sheets_consumed_by_evaluator(self):
        out = _import(self.wb, self.out)
        gold = load_frozen_version(out["manifest_path"])["gold"]
        ref = gold_to_reference_v082(gold, PUB)
        for key in ("modifications", "experiments", "measurements", "relations", "duplex_pairs",
                    "ambiguities", "reviews", "reference_scope_manifest"):
            self.assertTrue(ref[key], key)
        recs = ref["records"]
        self.assertEqual(len(recs), 16)
        r01 = next(r for r in recs if r["annotation_id"].startswith(f"{PUB}|T1|R01|E0|M0"))
        self.assertEqual(len(r01["sequence"]["sense"]["modifications"]), 2)
        self.assertEqual(r01["measurement"]["raw_value"], "88")
        self.assertEqual(r01["experiment"]["cell_line_raw"], "HeLa")
        pred = _predictions_from_reference(ref, table_ids={"T1"})
        ev = evaluate_patent(pred, ref, reference_level="A")
        self.assertEqual(ev["association"]["cross_table_relation_prf"]["recall"], 1.0)
        self.assertNotEqual(ev["association"]["cross_table_association_accuracy"],
                            ev["complete_record"]["single_field"]["field_evidence"]["accuracy"] if
                            isinstance(ev["complete_record"]["single_field"].get("field_evidence"), dict)
                            and "accuracy" in ev["complete_record"]["single_field"]["field_evidence"] else None)

    def test_parent_child_duplicates_and_references(self):
        # 合法一对多子记录共存
        w = load_workbook(self.wb)
        w["实验测量标注"].append(["SYNTHETIC_PATENT_A|Q5", PUB, "T1", f"{PUB}|T1|R01", "E1", "M_5",
                                  "inhibition_pct", "55", "%", "", "p1/T1/E1/Q5", "reported",
                                  "approved", "independent_human", "SYNTHETIC_TEST_CONFIRMER",
                                  "2026-12-25", "approved"])
        w.save(self.wb)
        out = _import(self.wb, self.out)
        self.assertTrue(out["frozen"], out.get("errors"))
        # 真重复子记录 ID 必须拒绝
        w2 = load_workbook(self.wb)
        row = [c.value for c in w2["实验测量标注"][2]]
        w2["实验测量标注"].append(row)
        w2.save(self.root / "dup.xlsx")
        dup = _import(self.root / "dup.xlsx", self.root / "dup_out")
        self.assertEqual(dup["status"], "validation_failed")
        self.assertTrue(any("重复记录ID" in e for e in dup["errors"]))
        # 不存在父记录、错误实验归属、跨专利引用、作用域冲突
        for sheet, cell, value, needle in (
            ("化学修饰标注", "D2", "NOT_EXISTS", "不存在的父记录"),
            ("实验测量标注", "E2", "E99", "错误实验归属"),
            ("化学修饰标注", "B2", "OTHER_PATENT", "非法跨专利引用"),
            ("化学修饰标注", "C2", "T9", "不在专利与表格清单中"),
        ):
            w3 = load_workbook(self.wb)
            w3[sheet][cell] = value
            path = self.root / f"bad_{needle}.xlsx"
            w3.save(path)
            res = _import(path, self.root / f"bad_{needle}")
            self.assertEqual(res["status"], "validation_failed")
            self.assertTrue(any(needle in e for e in res["errors"]), (needle, res["errors"]))

    def test_static_catalog_preserved_and_evidence_hash_checked(self):
        out = _import(self.wb, self.out)
        gold = load_frozen_version(out["manifest_path"])["gold"]
        self.assertEqual(len(gold["catalog"]), 2)
        src_manifest = {"items": [{"publication": PUB, "table_id": "T1",
                                   "pdf_sha256": "0" * 64, "screenshot_sha256": "a" * 64}]}
        bad = import_annotation(self.wb, output_dir=self.root / "hashbad", dataset_version="synth_hash",
                                **_grade_args(source_manifest=src_manifest))
        self.assertEqual(bad["status"], "validation_failed")
        self.assertTrue(any("原件证据清单不一致" in e for e in bad["errors"]))

    def test_reference_scope_10_of_100_and_true_complete_10(self):
        # 100 条有效记录仅标注 10 条：即使声明 scoped_complete 也必须降级
        w = load_workbook(self.wb)
        ws = w["原始表格完整标注"]
        catalog = w["专利与表格清单"]
        catalog["F3"] = "100"  # T2 原件有效记录数
        catalog["H3"] = ""     # 清除范围确认人
        # 删除 T2 R11/R12 以仅保留 10 条已标注，R10 歧义清除
        for row in range(ws.max_row, 1, -1):
            if ws.cell(row, 4).value == "T2" and ws.cell(row, 5).value not in [str(i) for i in range(1, 11)]:
                ws.delete_rows(row)
        w["歧义与争议记录"].delete_rows(2)
        w.save(self.root / "partial10.xlsx")
        out_p = _import(self.root / "partial10.xlsx", self.root / "p_out")
        gold_p = load_frozen_version(out_p["manifest_path"])["gold"]
        self.assertEqual(gold_p["reference_scope_manifest"]["derived_reference_scope"], "partially_verified")
        self.assertTrue(gold_p["reference_scope_manifest"]["scope_override_rejected"])
        with self.assertRaises(ValueError):
            gold_to_reference_v082(gold_p, PUB, reference_scope="scoped_complete")
        ref_p = gold_to_reference_v082(gold_p, PUB)
        pred_p = _predictions_from_reference(ref_p, table_ids={"T2"})
        ev_p = evaluate_patent(pred_p, ref_p, reference_level="A")
        self.assertEqual(ev_p["sequence"]["all_candidates"]["recall"], "不可估计")
        self.assertEqual(ev_p["sequence"]["all_candidates"]["reference_coverage_gap"], 90)

        # 真正完整的 10 条参考记录，Helix 提取 8 条 => 召回率 0.8
        w2 = load_workbook(self.wb)
        ws2 = w2["原始表格完整标注"]
        for row in range(ws2.max_row, 1, -1):
            if ws2.cell(row, 4).value == "T2" and ws2.cell(row, 5).value not in [str(i) for i in range(1, 11)]:
                ws2.delete_rows(row)
        w2["专利与表格清单"]["F3"] = "10"
        w2["专利与表格清单"]["H3"] = "SYNTHETIC_TEST_ONLY"
        w2["专利与表格清单"]["I3"] = "2026-12-25"
        w2["歧义与争议记录"].delete_rows(2)
        for row in range(2, ws2.max_row + 1):
            if ws2.cell(row, 4).value == "T2" and ws2.cell(row, 22).value == "review_pending":
                ws2.cell(row, 22).value = "approved"
                ws2.cell(row, 25).value = "SYNTHETIC_TEST_CONFIRMER"
                ws2.cell(row, 26).value = "2026-12-25"
                ws2.cell(row, 27).value = "approved"
                ws2.cell(row, 28).value = "SYNTHETIC_TEST_REVIEWER"
        w2.save(self.root / "complete10.xlsx")
        out_c = _import(self.root / "complete10.xlsx", self.root / "c_out")
        gold_c = load_frozen_version(out_c["manifest_path"])["gold"]
        self.assertEqual(gold_c["reference_scope_manifest"]["derived_reference_scope"], "scoped_complete")
        ref_c = gold_to_reference_v082(gold_c, PUB)
        pred_c = _predictions_from_reference(ref_c, table_ids={"T2"})
        pred_c["records"] = pred_c["records"][:8]
        ref_t2 = dict(ref_c, scope={"pages": ["2"], "tables": ["T2"]},
                      records=[r for r in ref_c["records"]
                               if (r.get("evidence") or {}).get("table_id") == "T2"])
        ev_c = evaluate_patent(pred_c, ref_t2, reference_level="A")
        self.assertEqual(ev_c["sequence"]["all_candidates"]["recall"], 0.8)

    def test_json_and_excel_same_canonical_content(self):
        js = build_synthetic_json(self.wb, self.root / "wb.json")
        a = _import(self.wb, self.root / "fx", "synth_v1")
        b = import_annotation_json(js, output_dir=self.root / "fj", dataset_version="synth_v1",
                                   **_grade_args())
        ga = load_frozen_version(a["manifest_path"])["gold"]
        gb = load_frozen_version(b["manifest_path"])["gold"]
        self.assertEqual(_canonical_of(ga), _canonical_of(gb))
        self.assertNotEqual(a["manifest"]["raw_file_sha256"], b["manifest"]["raw_file_sha256"])

    def test_e2e_all_18_requirements(self):
        from evaluation.brr.brr2_e2e_validation import run_e2e
        report = run_e2e()
        self.assertTrue(report["synthetic_test_only"])
        self.assertFalse(report["counted_as_real_reference"])
        self.assertEqual(report["checks_passed"], report["checks_total"], report["checks"])
        self.assertTrue(all(report["checks"].values()))


if __name__ == "__main__":
    unittest.main()
