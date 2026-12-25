"""BR-R1.5：A 级独立人工标注导入、校验、版本管理与冻结（不写入正式科研数据库）。

红线：
- 不自动修正人工标注内容；发现非法字符/冲突/重复时拒绝或列为待仲裁，不静默改写；
- 不把开发 Agent 辅助标注（C 级）、模拟审核或人工构造测试数据计入真实 A 级记录；
- 不调用 Store / 不写正式科研数据库或训练数据集；
- 冻结版本生成确定性内容哈希，保留原始工作簿与清单，支持历史版本复现。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

GOLD_PROTOCOL_VERSION = "brr-gold-v0.8.1"
GOLD_SCHEMA_VERSION = "brr-gold-schema-v0.8.1"
REQUIRED_SHEETS = (
    "使用说明", "标注字段字典", "专利与表格清单", "候选记录核验",
    "原始表格完整标注", "正反义链与双链配对", "化学修饰标注", "实验条件标注",
    "实验测量标注", "跨表格关系标注", "歧义与争议记录",
    "独立复核及仲裁记录", "标注进度统计",
)
MANUAL_CONCLUSION_COLUMNS = ("人工结论", "人工核验人", "核验日期", "备注",
                             "标注人", "复核人", "标注时间", "仲裁结论")
_NOT_FILLED = frozenset({"", "未填写", "待标注", "未报告", "不适用", "存在歧义"})
_STATUS_MARKERS = frozenset({"not_reported_in_source", "not_applicable", "ambiguous"})
_SEQ_RE = re.compile(r"^[ACGUTNacgunRYKMSWBDHVrykmswbdhv\d\s\-\(\)\[\]mfsd+*′'0-9]*$")
_POS_RE = re.compile(r"^(?:[1-9]\d*|link:[1-9]\d*-[1-9]\d*|5prime|3prime|conjugate:.+|abasic:\d+|unknown)$")
_NUM_RE = re.compile(r"^[-+]?\d+(?:\.\d+)?$")


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_sheet(ws) -> list[dict[str, str]]:
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [_s(h) for h in rows[0]]
    out = []
    for row in rows[1:]:
        if not any(_s(v) for v in row):
            continue
        out.append({headers[i]: _s(row[i]) for i in range(min(len(headers), len(row))) if headers[i]})
    return out


def _canonical_hash(payload: dict[str, Any]) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _validate_rows(sheet: str, rows: list[dict[str, str]], *, errors: list[str],
                   warnings: list[str]) -> list[dict[str, str]]:
    """校验并原样返回人工填写行；不修改任何字段值。"""
    filled = []
    seen_ids: set[tuple[str, str]] = set()
    for idx, row in enumerate(rows, start=2):
        if not any(_s(row.get(c)) and _s(row.get(c)) not in _NOT_FILLED
                   for c in MANUAL_CONCLUSION_COLUMNS):
            continue
        rid = _s(row.get("稳定记录ID") or row.get("record_id"))
        pub = _s(row.get("公开号") or row.get("publication"))
        if not rid or not pub:
            errors.append(f"{sheet}!{idx}: 缺少稳定记录ID或公开号")
            continue
        key = (pub, rid)
        if key in seen_ids:
            errors.append(f"{sheet}!{idx}: 重复记录ID {pub}/{rid}")
        seen_ids.add(key)
        for col in ("正义链序列", "反义链序列", "核苷酸序列", "sequence"):
            val = _s(row.get(col))
            if val and val not in _STATUS_MARKERS and not _SEQ_RE.fullmatch(val):
                errors.append(f"{sheet}!{idx}: {col} 含非法字符（不自动修正）")
        for col in ("修饰位置", "position"):
            val = _s(row.get(col))
            if val and val not in _STATUS_MARKERS and not _POS_RE.fullmatch(val):
                errors.append(f"{sheet}!{idx}: {col} 位置编号约定不合法")
        for col in ("测量值", "raw_value", "浓度", "时间"):
            val = _s(row.get(col))
            if val and val not in _STATUS_MARKERS and "±" not in val and "-" not in val \
                    and not _NUM_RE.fullmatch(val):
                warnings.append(f"{sheet}!{idx}: {col} 非纯数值，需人工确认区间/单位口径")
        filled.append(row)
    return filled


def import_annotation_workbook(xlsx_path: str | Path, *, output_dir: str | Path,
                               dataset_version: str,
                               protocol_version: str = GOLD_PROTOCOL_VERSION,
                               declared_grade: str = "A",
                               is_independent_human: bool = False,
                               expected_publications: set[str] | None = None,
                               expected_tables: set[str] | None = None) -> dict[str, Any]:
    """导入并校验标注工作簿，冻结为版本化金标准清单；不写正式科研数据库。"""
    xlsx_path = Path(xlsx_path)
    output_dir = Path(output_dir)
    if not xlsx_path.exists():
        raise FileNotFoundError(xlsx_path)
    if protocol_version != GOLD_PROTOCOL_VERSION:
        raise ValueError(f"unsupported gold protocol: {protocol_version}")
    wb = load_workbook(xlsx_path, read_only=True, data_only=True)
    missing = [s for s in REQUIRED_SHEETS if s not in wb.sheetnames]
    if missing:
        raise ValueError(f"missing required sheets: {missing}")
    sheets = {name: _read_sheet(wb[name]) for name in wb.sheetnames}
    wb.close()
    errors: list[str] = []
    warnings: list[str] = []
    filled_by_sheet: dict[str, list[dict[str, str]]] = {}
    for name in REQUIRED_SHEETS:
        filled_by_sheet[name] = _validate_rows(name, sheets[name], errors=errors, warnings=warnings)

    # 引用完整性：表格清单、链配对、修饰/条件/测量/关系引用的稳定记录 ID
    catalog = filled_by_sheet["专利与表格清单"]
    catalog_ids = {(_s(r.get("公开号")), _s(r.get("表格ID") or r.get("table_id"))) for r in catalog}
    base_ids = {(_s(r.get("公开号")), _s(r.get("稳定记录ID") or r.get("record_id")))
                for r in filled_by_sheet["原始表格完整标注"]}
    for name, ref_col in (("化学修饰标注", "稳定记录ID"), ("实验条件标注", "稳定记录ID"),
                          ("实验测量标注", "稳定记录ID"), ("跨表格关系标注", "稳定记录ID")):
        for row in filled_by_sheet[name]:
            pub = _s(row.get("公开号"))
            rid = _s(row.get(ref_col))
            if rid and (pub, rid) not in base_ids:
                errors.append(f"{name}: 引用不存在于原始表格完整标注的 record_id {pub}/{rid}")
    for row in filled_by_sheet["正反义链与双链配对"]:
        pub = _s(row.get("公开号"))
        for col in ("正义链记录ID", "反义链记录ID"):
            rid = _s(row.get(col))
            if rid and (pub, rid) not in base_ids:
                errors.append(f"正反义链与双链配对: {col} 引用不存在 {pub}/{rid}")
    for row in filled_by_sheet["歧义与争议记录"]:
        if _s(row.get("仲裁结论")) and not _s(row.get("复核人")):
            errors.append("歧义与争议记录: 有仲裁结论但缺少复核人")
    if expected_publications:
        actual = {_s(r.get("公开号")) for r in catalog}
        extra = actual - expected_publications
        if extra:
            errors.append(f"工作簿包含计划外公开号: {sorted(extra)}")
    if expected_tables:
        actual_t = {( _s(r.get("公开号")), _s(r.get("表格ID") or r.get("table_id"))) for r in catalog}
        extra_t = actual_t - expected_tables
        if extra_t:
            errors.append(f"工作簿包含计划外表格: {sorted(extra_t)}")
    if errors:
        return {"status": "validation_failed", "errors": errors, "warnings": warnings,
                "raw_workbook_sha256": _sha256_file(xlsx_path),
                "frozen": False, "A_level_record_count": 0}

    # 真实 A 级判定：必须由真实独立人工标注且声明为 A 级；本工具不负责判定真伪，只记录声明
    real_a = bool(is_independent_human and declared_grade == "A")
    payload = {
        "schema_version": GOLD_SCHEMA_VERSION, "protocol_version": protocol_version,
        "dataset_version": dataset_version, "declared_grade": declared_grade,
        "is_independent_human": real_a,
        "counted_as_real_A_level": real_a,
        "source_workbook": xlsx_path.name,
        "source_workbook_sha256": _sha256_file(xlsx_path),
        "sheets": {k: v for k, v in filled_by_sheet.items() if v},
        "row_counts": {k: len(v) for k, v in filled_by_sheet.items()},
        "warnings": warnings,
    }
    content_hash = _canonical_hash({k: v for k, v in payload.items() if k != "source_workbook_sha256"})
    payload["content_hash"] = content_hash
    manifest = {
        "manifest_version": "gold-manifest-v0.8.1",
        "dataset_version": dataset_version,
        "protocol_version": protocol_version,
        "content_hash": content_hash,
        "raw_workbook_sha256": payload["source_workbook_sha256"],
        "declared_grade": declared_grade,
        "is_independent_human": real_a,
        "counted_as_real_A_level": real_a,
        "A_level_record_count": len(filled_by_sheet["原始表格完整标注"]) if real_a else 0,
        "annotated_rows": sum(len(v) for v in filled_by_sheet.values()),
        "warnings": warnings,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "policy": "never_auto_write_to_formal_db_or_training_dataset",
        "frozen_artifact": f"gold_{dataset_version}.json",
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_copy = output_dir / f"raw_workbook_{dataset_version}_{payload['source_workbook_sha256'][:12]}.xlsx"
    if not raw_copy.exists():
        shutil.copy2(xlsx_path, raw_copy)
    gold_path = output_dir / manifest["frozen_artifact"]
    manifest_path = output_dir / f"gold_manifest_{dataset_version}.json"
    gold_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "frozen" if real_a else "frozen_not_counted_as_A",
            "frozen": True, "manifest": manifest, "errors": errors, "warnings": warnings,
            "gold_path": str(gold_path), "manifest_path": str(manifest_path),
            "raw_copy": str(raw_copy), "A_level_record_count": manifest["A_level_record_count"]}


def load_frozen_gold(manifest_path: str | Path) -> dict[str, Any]:
    """按冻结清单复现历史金标准版本，并校验内容哈希与原始工作簿哈希。"""
    manifest_path = Path(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    gold = json.loads((manifest_path.parent / manifest["frozen_artifact"]).read_text(encoding="utf-8"))
    recomputed = _canonical_hash({k: v for k, v in gold.items()
                                  if k not in ("content_hash", "source_workbook_sha256")})
    if recomputed != manifest["content_hash"]:
        raise ValueError("frozen gold content hash mismatch")
    raw_copy = manifest_path.parent / (
        f"raw_workbook_{manifest['dataset_version']}_{manifest['raw_workbook_sha256'][:12]}.xlsx")
    if not raw_copy.exists() or _sha256_file(raw_copy) != manifest["raw_workbook_sha256"]:
        raise ValueError("raw annotation workbook hash mismatch")
    return {"manifest": manifest, "gold": gold, "reproducible": True}


def gold_to_reference(gold: dict[str, Any], publication: str, *,
                      reference_scope: str = "scoped_complete") -> dict[str, Any]:
    """把冻结的人工标注转换成 br-eval-v0.8.1 参考结构（仅当 gold 为真实 A 级时调用）。"""
    if not gold.get("counted_as_real_A_level"):
        raise ValueError("refusing to treat non-independent-annotation as A-level reference")
    rows = gold.get("sheets", {}).get("原始表格完整标注", [])
    records = []
    for row in rows:
        if _s(row.get("公开号")) != publication:
            continue
        records.append({
            "record_id": _s(row.get("稳定记录ID")),
            "annotation_id": _s(row.get("稳定记录ID")),
            "publication": publication,
            "compound_id": _s(row.get("化合物编号")),
            "seq_id_no": _s(row.get("SEQ_ID")),
            "evidence": {"physical_page": _s(row.get("物理页码")),
                         "table_id": _s(row.get("表格ID")),
                         "table_row": _s(row.get("表格行")),
                         "table_col": _s(row.get("表格列"))},
            "sequence": {"sense": {"raw": _s(row.get("正义链序列")), "role": "sense"},
                         "antisense": {"raw": _s(row.get("反义链序列")), "role": "antisense"}},
            "target_gene": _s(row.get("靶基因")),
            "experiment": {"cell_line_raw": _s(row.get("细胞系")),
                           "concentration_raw": _s(row.get("浓度")),
                           "time_raw": _s(row.get("时间"))},
            "measurement": {"metric_type": _s(row.get("指标类型")),
                            "raw_value": _s(row.get("测量值")),
                            "raw_unit": _s(row.get("测量单位"))},
            "field_status": {"target_gene": _s(row.get("靶基因状态") or "reported")},
        })
    return {"publication": publication, "reference_level": "A",
            "reference_scope": reference_scope,
            "reference_complete": reference_scope == "complete_manual",
            "records": records}
