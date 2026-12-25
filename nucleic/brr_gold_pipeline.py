"""BR-R0.10 / BR-R1.5：不可变金标准导入、记录级准入、13 分表完整转换与参考范围验证。

版本：brr-gold-pipeline-v0.8.2（确定性、无付费 API、不写正式科研数据库）。

设计要点：
- P0-1 冻结不可变：按版本独立目录、原子写入（manifest 最后落地）、进程内/跨进程文件锁、
  原始文件哈希与规范化科研内容哈希分离、同版本同内容幂等、同版本异内容拒绝、修订需父版本与原因；
- P0-2 记录级标注状态与准入：仅填写标注人/备注/结论不能视为标注完成；按分表校验必要科研字段与
  字段证据；区分标注来源与人工确认，禁止单一布尔参数把 C 级提升为 A1/A2；
- P0-3 13 表完整消费：原始表格、双链配对、化学修饰、实验条件、实验测量、跨表格关系、
  歧义争议、复核仲裁、字段级证据、参考范围清单均转换到 br-eval-v0.8.1 可消费的参考结构；
- P0-4 参考范围完整性：由实际标注覆盖与原件有效记录数决定范围，不允许调用参数覆盖；
- P1-1 父子记录复合唯一键：支持合法一对多，拒绝真重复、缺失父记录、错误链/实验归属与作用域冲突；
- P1-2 静态目录与引用校验：区分静态/目录/标注/关联/复核工作表；校验计划外公开号、表格、
  证据定位与原件/截图 SHA-256 一致性（文件存在不等同内容正确）。

程序只能检查声明、流程、证据与哈希是否满足准入规则，不能仅凭程序证明标注者确为真人。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook

PIPELINE_VERSION = "brr-gold-pipeline-v0.8.2"
GOLD_SCHEMA_VERSION = "brr-gold-schema-v0.8.2"
MANIFEST_VERSION = "gold-manifest-v0.8.2"

REQUIRED_SHEETS = (
    "使用说明", "标注字段字典", "专利与表格清单", "候选记录核验",
    "原始表格完整标注", "正反义链与双链配对", "化学修饰标注", "实验条件标注",
    "实验测量标注", "跨表格关系标注", "歧义与争议记录",
    "独立复核及仲裁记录", "标注进度统计",
)
OPTIONAL_SHEETS = ("参考范围清单",)

STATIC_SHEETS = frozenset({"使用说明", "标注字段字典", "标注进度统计"})
CATALOG_SHEETS = frozenset({"专利与表格清单"})
ANNOTATION_SHEETS = frozenset({"原始表格完整标注", "候选记录核验"})
RELATION_SHEETS = frozenset({"正反义链与双链配对", "化学修饰标注", "实验条件标注",
                             "实验测量标注", "跨表格关系标注"})
REVIEW_SHEETS = frozenset({"歧义与争议记录", "独立复核及仲裁记录"})
SCOPE_SHEETS = frozenset({"参考范围清单"})

RECORD_STATES = ("pending", "in_progress", "annotated", "validation_failed",
                 "review_pending", "disputed", "reviewed", "approved", "frozen")
REFERENCE_GRADES = ("A1", "A2", "B", "C1", "C2", "D")
ANNOTATION_SOURCES = ("independent_human", "ai_assisted_human_confirmed",
                      "independent_ai", "ai_candidate_unverified",
                      "synthetic_test", "simulated_approval")
FIELD_VERIFICATION_STATES = ("independently_verified", "source_supported",
                             "structurally_valid", "model_agreement_only",
                             "conflicting", "unverified", "ambiguous")
GRADE_TO_LEVEL = {"A1": "A", "A2": "A", "B": "B", "C1": "C", "C2": "C", "D": "D"}
REFERENCE_SCOPES = ("complete_manual", "scoped_complete", "partial_public_db",
                    "partially_verified", "none")

META_COLUMNS = frozenset({
    "稳定记录ID", "record_id", "公开号", "publication", "表格ID", "table_id",
    "物理页码", "印刷页码", "表格行", "表格列", "证据定位", "字段状态", "不确定性标记",
    "标注人", "复核人", "标注时间", "复核日期", "备注", "人工结论", "人工核验人",
    "核验日期", "仲裁结论", "标注状态", "标注来源", "标注方式", "模型或工具声明",
    "人工确认人", "人工确认日期", "人工确认结论", "字段验证状态", "原始证据哈希",
    "父记录ID", "父记录引用ID", "链记录ID",
})
_NOT_FILLED = frozenset({"", "未填写", "待标注", "未报告", "不适用", "存在歧义"})
_STATUS_MARKERS = frozenset({"not_reported_in_source", "not_applicable", "ambiguous"})
_FIELD_STATUS_ALLOWED = frozenset({"reported", "not_reported_in_source", "not_applicable",
                                   "ambiguous", "missing_extraction", "extraction_error"})
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SEQ_RE = re.compile(r"^[ACGUTNacgunRYKMSWBDHVrykmswbdhv\d\s\-\(\)\[\]mfsd+*′'0-9]*$")
_POS_RE = re.compile(r"^(?:[1-9]\d*|link:[1-9]\d*-[1-9]\d*|5prime|3prime|conjugate:.+|abasic:\d+|unknown)$")
_NUM_RE = re.compile(r"^[-+]?\d+(?:\.\d+)?$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")

# 每个标注/关联/复核分表的实质科研字段与必填字段（P0-2 / P1-2）
SHEET_SCIENTIFIC_FIELDS: dict[str, tuple[str, ...]] = {
    "原始表格完整标注": ("化合物编号", "SEQ_ID", "正义链序列", "反义链序列", "靶基因",
                   "实验编号", "细胞系", "浓度", "时间", "指标类型", "测量值", "测量单位"),
    "候选记录核验": ("人工结论", "证据原文", "原始值"),
    "正反义链与双链配对": ("正义链记录ID", "反义链记录ID", "正义链序列", "反义链序列", "配对依据"),
    "化学修饰标注": ("链身份", "坐标类型", "修饰位置", "修饰类型", "原始修饰记法"),
    "实验条件标注": ("实验编号", "细胞系", "浓度", "时间", "实验方法/递送方式"),
    "实验测量标注": ("实验编号", "指标类型", "测量值", "测量单位", "SD/SEM/n"),
    "跨表格关系标注": ("源表格ID", "目标表格ID", "关系类型", "关联依据", "化合物归属证据"),
    "歧义与争议记录": ("争议类型", "模糊字符/争议内容", "候选解释", "仲裁结论"),
    "独立复核及仲裁记录": ("初标结论", "复核结论", "分歧原因", "仲裁依据", "仲裁结论"),
}
SHEET_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "原始表格完整标注": ("稳定记录ID", "公开号", "表格ID", "证据定位"),
    "候选记录核验": ("稳定记录ID", "公开号", "人工结论", "人工核验人", "核验日期"),
    "正反义链与双链配对": ("稳定记录ID", "公开号", "证据定位"),
    "化学修饰标注": ("稳定记录ID", "公开号", "链身份", "坐标类型", "修饰位置", "修饰类型", "证据定位"),
    "实验条件标注": ("稳定记录ID", "公开号", "证据定位"),
    "实验测量标注": ("稳定记录ID", "公开号", "指标类型", "测量值", "测量单位", "证据定位"),
    "跨表格关系标注": ("稳定记录ID", "公开号", "源表格ID", "目标表格ID", "关系类型", "证据定位"),
    "歧义与争议记录": ("稳定记录ID", "公开号", "争议类型", "原文证据定位"),
    "独立复核及仲裁记录": ("稳定记录ID", "公开号", "复核结论", "复核人", "复核日期"),
}
SHEET_CHILD_PARENT = {
    "正反义链与双链配对": "父记录ID",
    "化学修饰标注": "父记录ID",
    "实验条件标注": "父记录ID",
    "实验测量标注": "父记录ID",
    "跨表格关系标注": "父记录ID",
    "歧义与争议记录": "父记录ID",
    "独立复核及仲裁记录": "父记录ID",
}


class FrozenVersionConflict(ValueError):
    """相同版本已冻结但科研内容或原始文件不同，拒绝覆盖。"""


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _filled(v: Any) -> bool:
    return _s(v) not in _NOT_FILLED


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _canonical_hash(payload: dict[str, Any]) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_version_name(version: str) -> str:
    """拒绝路径穿越、绝对路径、保留名与非法字符。"""
    v = _s(version)
    if not v or not _VERSION_RE.fullmatch(v) or ".." in v or v in (".", "..", "CON", "PRN", "AUX", "NUL"):
        raise ValueError(f"非法版本名称（仅允许字母数字与 . _ -，禁止路径穿越）: {version!r}")
    return v


def _read_sheet(ws) -> list[dict[str, str]]:
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [_s(h) for h in rows[0]]
    return [{headers[i]: _s(row[i]) for i in range(min(len(headers), len(row))) if headers[i]}
            for row in rows[1:] if any(_s(v) for v in row)]


def _load_sheets_from_xlsx(xlsx_path: Path) -> dict[str, list[dict[str, str]]]:
    wb = load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        missing = [s for s in REQUIRED_SHEETS if s not in wb.sheetnames]
        if missing:
            raise ValueError(f"missing required sheets: {missing}")
        return {name: _read_sheet(wb[name]) for name in wb.sheetnames}
    finally:
        wb.close()


def _record_id(row: dict[str, str]) -> str:
    return _s(row.get("稳定记录ID") or row.get("record_id"))


def _pub(row: dict[str, str]) -> str:
    return _s(row.get("公开号") or row.get("publication"))


def _table(row: dict[str, str]) -> str:
    return _s(row.get("表格ID") or row.get("table_id"))


def _normalize_expected_tables(expected: set[Any] | None) -> set[tuple[str, str]] | None:
    if expected is None:
        return None
    out: set[tuple[str, str]] = set()
    for item in expected:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            out.add((_s(item[0]), _s(item[1])))
        else:
            s = _s(item)
            if "|" in s:
                a, b = s.split("|", 1)
                out.add((a, b))
            else:
                out.add(("", s))
    return out


def _normalize_expected_publications(expected: set[str] | None) -> set[str] | None:
    return {_s(x) for x in expected} if expected is not None else None


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(key, threading.Lock())


class _VersionLock:
    """跨平台线程锁 + 文件锁；锁文件不视为冻结成功标志。"""

    def __init__(self, path: Path, *, timeout_s: float = 8.0):
        self.path = path
        self.timeout_s = timeout_s
        self.fh = None
        self._thread_lock = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._thread_lock = _thread_lock_for(self.path)
        self._thread_lock.acquire(blocking=True, timeout=self.timeout_s)
        try:
            self.fh = self.path.open("a+b")
            deadline = time.monotonic() + self.timeout_s
            while True:
                try:
                    self.fh.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return self
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("冻结并发锁等待超时") from None
                    time.sleep(0.02)
        except Exception:
            self.fh.close() if self.fh else None
            self._thread_lock.release()
            raise

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.fh:
                self.fh.seek(0)
                try:
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            if self.fh:
                self.fh.close()
            if self._thread_lock:
                self._thread_lock.release()


def _validate_field_syntax(sheet: str, rows: list[dict[str, str]], idx: int,
                           row: dict[str, str], errors: list[str], warnings: list[str]) -> None:
    st = row.get("字段状态", "")
    if st and st not in _FIELD_STATUS_ALLOWED:
        errors.append(f"{sheet}!{idx}: 非法字段状态 {st}")
    for col in ("正义链序列", "反义链序列", "核苷酸序列", "sequence"):
        val = _s(row.get(col))
        if val and val not in _STATUS_MARKERS and not _SEQ_RE.fullmatch(val):
            errors.append(f"{sheet}!{idx}: {col} 含非法字符（禁止自动修正）")
    for col in ("修饰位置", "position"):
        val = _s(row.get(col))
        if val and val not in _STATUS_MARKERS and not _POS_RE.fullmatch(val):
            errors.append(f"{sheet}!{idx}: {col} 位置编号约定不合法")
    for col in ("测量值", "raw_value", "浓度", "时间"):
        val = _s(row.get(col))
        if val and val not in _STATUS_MARKERS and "±" not in val and "-" not in val \
                and not _NUM_RE.fullmatch(val):
            warnings.append(f"{sheet}!{idx}: {col} 非纯数值，需人工确认区间/单位口径")
    for col in ("原件SHA256", "截图SHA256", "原始证据哈希", "pdf_sha256", "screenshot_sha256"):
        val = _s(row.get(col))
        if val and not _SHA_RE.fullmatch(val):
            errors.append(f"{sheet}!{idx}: {col} 不是 SHA-256 十六进制值")


def _derive_record_state(sheet: str, row: dict[str, str], *, errors_at_row: bool) -> tuple[str, list[str]]:
    """记录级标注状态：仅填写标注人/备注/人工结论不算完成。"""
    reasons: list[str] = []
    sci = SHEET_SCIENTIFIC_FIELDS.get(sheet, ())
    req = SHEET_REQUIRED_FIELDS.get(sheet, ())
    substantive = {c for c in sci if _filled(row.get(c))}
    # 候选记录核验：人工结论为实质字段，但必须同时有核验人与日期
    if sheet == "候选记录核验":
        substantive = {c for c in substantive if c != "人工结论"}
    missing_req = [c for c in req if not _filled(row.get(c))]
    if errors_at_row:
        return "validation_failed", ["本行存在校验错误"]
    explicit = _s(row.get("标注状态"))
    if explicit:
        if explicit not in RECORD_STATES:
            return "validation_failed", [f"非法标注状态 {explicit}"]
        if explicit in ("annotated", "review_pending", "reviewed", "approved", "frozen") \
                and (not substantive or missing_req):
            return "in_progress", ["声明完成但缺少实质科研字段或必填字段"]
        return explicit, []
    if not substantive:
        return "pending", ["仅元数据/备注/标注人，无实质科研字段"]
    if missing_req:
        return "in_progress", [f"缺少必填字段: {','.join(missing_req)}"]
    if sheet == "候选记录核验":
        return "annotated", []
    return "review_pending", ["待独立复核确认"]


def _review_index(review_rows: list[dict[str, str]]) -> dict[tuple[str, str], list[dict[str, str]]]:
    out: dict[tuple[str, str], list[dict[str, str]]] = {}
    for r in review_rows:
        key = (_pub(r), _record_id(r))
        out.setdefault(key, []).append(r)
    return out


def _ambiguity_index(amb_rows: list[dict[str, str]]) -> set[tuple[str, str]]:
    return {(_pub(r), _s(r.get("父记录ID") or r.get("稳定记录ID"))) for r in amb_rows
            if _filled(r.get("模糊字符/争议内容")) and not _filled(r.get("仲裁结论"))}


def _validate_rows(sheets: dict[str, list[dict[str, str]]], *,
                   expected_publications: set[str] | None,
                   expected_tables: set[tuple[str, str]] | None,
                   source_manifest: dict[str, Any] | None,
                   declared_source: str,
                   declared_grade: str) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    states: dict[str, list[dict[str, str]]] = {}
    rows_by_sheet: dict[str, list[dict[str, str]]] = {}
    errors_by_row: dict[tuple[str, int], list[str]] = {}

    def err(sheet: str, idx: int, msg: str) -> None:
        errors.append(f"{sheet}!{idx}: {msg}")
        errors_by_row.setdefault((sheet, idx), []).append(msg)

    # 1) 静态与目录表：保留全部行，不按人工结论过滤
    for name in STATIC_SHEETS | CATALOG_SHEETS | SCOPE_SHEETS:
        rows_by_sheet[name] = list(sheets.get(name) or [])
        states[name] = []

    catalog_rows = rows_by_sheet["专利与表格清单"]
    catalog_ids: set[tuple[str, str]] = set()
    catalog_by_table: dict[tuple[str, str], dict[str, str]] = {}
    for idx, row in enumerate(catalog_rows, start=2):
        key = (_pub(row), _table(row))
        if not key[0] or not key[1]:
            err("专利与表格清单", idx, "缺少公开号或表格ID")
            continue
        if key in catalog_by_table:
            err("专利与表格清单", idx, f"重复目录项 {key}")
        catalog_ids.add(key)
        catalog_by_table[key] = row
        for col in ("原件SHA256", "截图SHA256"):
            val = _s(row.get(col))
            if val and not _SHA_RE.fullmatch(val):
                err("专利与表格清单", idx, f"{col} 非 SHA-256")
        # 与原件证据清单交叉校验（存在不等于内容正确，必须哈希一致）
        if source_manifest:
            item = next((it for it in source_manifest.get("items", [])
                         if _s(it.get("publication")) == key[0] and _s(it.get("table_id")) == key[1]), None)
            if item:
                for col, mc in (("原件SHA256", "pdf_sha256"), ("截图SHA256", "screenshot_sha256")):
                    v = _s(row.get(col))
                    mv = _s(item.get(mc))
                    if v and mv and v.lower() != mv.lower():
                        err("专利与表格清单", idx, f"{col} 与原件证据清单不一致")

    if expected_publications is not None:
        actual_pubs = {k[0] for k in catalog_ids}
        extra = actual_pubs - expected_publications
        if extra:
            errors.append(f"工作簿包含计划外公开号: {sorted(extra)}")
    if expected_tables is not None:
        extra_t = catalog_ids - expected_tables
        if extra_t:
            errors.append(f"工作簿包含计划外表格: {sorted(extra_t)}")

    # 2) 标注/关联/复核表：逐行检查实质字段、唯一键、父子引用与证据
    all_annotation_pubs: set[str] = set()
    all_annotation_tables: set[tuple[str, str]] = set()
    for name in sorted(set(REQUIRED_SHEETS) - STATIC_SHEETS - CATALOG_SHEETS - SCOPE_SHEETS):
        kept: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for idx, row in enumerate(sheets.get(name) or [], start=2):
            sci = SHEET_SCIENTIFIC_FIELDS.get(name, ())
            substantive = any(_filled(row.get(c)) for c in sci)
            if not substantive and not any(_filled(row.get(c)) for c in META_COLUMNS):
                continue
            rid, pub, tbl = _record_id(row), _pub(row), _table(row)
            if pub:
                all_annotation_pubs.add(pub)
            if pub and tbl:
                all_annotation_tables.add((pub, tbl))
            row_errs = errors_by_row.get((name, idx), [])
            before = len(errors)
            if not rid or not pub:
                err(name, idx, "缺少稳定记录ID或公开号")
            else:
                key = (pub, rid)
                if key in seen:
                    err(name, idx, f"重复记录ID {pub}/{rid}")
                seen.add(key)
            if expected_publications is not None and pub and pub not in expected_publications:
                err(name, idx, f"计划外公开号 {pub}")
            if pub and tbl and (pub, tbl) not in catalog_ids:
                err(name, idx, f"表格 {pub}/{tbl} 不在专利与表格清单中")
            _validate_field_syntax(name, [row], idx, row, errors, warnings)
            # 证据定位必须包含可定位坐标（页码/表格/行列/原文坐标）
            if name not in ("独立复核及仲裁记录",):
                ev = _s(row.get("证据定位") or row.get("原文证据定位"))
                if not ev:
                    err(name, idx, "缺少字段级原文证据定位")
                elif not any(tok in ev.lower() for tok in ("p", "page", "t", "r", "c", "表", "页", "行", "列", "bbox")):
                    warnings.append(f"{name}!{idx}: 证据定位缺少页码/表格/行列信息")
            state, reasons = _derive_record_state(name, row, errors_at_row=len(errors) > before)
            row = dict(row)
            row["__record_state__"] = state
            row["__state_reasons__"] = ";".join(reasons)
            row["__sheet_row__"] = str(idx)
            kept.append(row)
            if any(s in ("validation_failed", "pending", "in_progress") for s in (state,)):
                if state == "validation_failed":
                    warnings.append(f"{name}!{idx}: 记录未进入参考集（{state}）")
        rows_by_sheet[name] = kept

    # 3) 父子引用、链归属、实验归属、作用域冲突
    base_ids = {(_pub(r), _record_id(r)): r for r in rows_by_sheet["原始表格完整标注"]}
    for name in sorted(RELATION_SHEETS | REVIEW_SHEETS):
        for idx, row in enumerate(rows_by_sheet[name], start=2):
            pub = _pub(row)
            parent_col = SHEET_CHILD_PARENT[name]
            parent_id = _s(row.get(parent_col) or row.get("父记录引用ID"))
            if parent_id:
                if "|" in parent_id and parent_id.split("|", 1)[0] != pub:
                    err(name, idx, f"非法跨专利引用 {parent_id}")
                if (pub, parent_id) not in base_ids:
                    err(name, idx, f"不存在的父记录 {pub}/{parent_id}")
                else:
                    parent = base_ids[(pub, parent_id)]
                    pt = _table(parent)
                    ct = _table(row)
                    if pt and ct and pt != ct:
                        err(name, idx, f"作用域冲突：父记录表格 {pt} != 子记录表格 {ct}")
                    if name == "化学修饰标注":
                        strand = _s(row.get("链身份")).lower()
                        sense_id = _s(parent.get("正义链记录ID") or parent.get("SEQ_ID"))
                        anti_id = _s(parent.get("反义链记录ID"))
                        anchor = _s(row.get("链记录ID"))
                        if strand in ("sense", "antisense", "正义链", "反义链"):
                            if strand in ("antisense", "反义链") and not _filled(parent.get("反义链序列")) \
                                    and not anti_id:
                                err(name, idx, "错误链归属：父记录未提供反义链")
                            if strand in ("sense", "正义链") and not _filled(parent.get("正义链序列")) \
                                    and not sense_id:
                                err(name, idx, "错误链归属：父记录未提供正义链")
                            if anchor and ((strand in ("sense", "正义链") and sense_id and anchor != sense_id)
                                           or (strand in ("antisense", "反义链") and anti_id and anchor != anti_id)):
                                err(name, idx, "错误链归属：链记录ID 与父记录链角色不一致")
                        pos = _s(row.get("修饰位置"))
                        seq_len = max(len(_s(parent.get("正义链序列"))), len(_s(parent.get("反义链序列"))))
                        if pos.isdigit() and seq_len and int(pos) > seq_len:
                            err(name, idx, f"修饰位置 {pos} 超出链长 {seq_len}")
            if name == "正反义链与双链配对":
                for col in ("正义链记录ID", "反义链记录ID"):
                    v = _s(row.get(col))
                    if v and (pub, v) not in base_ids:
                        err(name, idx, f"{col} 引用不存在 {pub}/{v}")
            if name == "实验测量标注":
                eid = _s(row.get("实验编号"))
                cond_eids = {_s(c.get("实验编号")) for c in rows_by_sheet["实验条件标注"]
                             if _pub(c) == pub and _s(c.get("父记录ID") or c.get("父记录引用ID")) == parent_id}
                if eid and cond_eids and eid not in cond_eids:
                    err(name, idx, f"错误实验归属：实验编号 {eid} 无对应实验条件记录")

    for idx, row in enumerate(rows_by_sheet["歧义与争议记录"], start=2):
        if _filled(row.get("仲裁结论")) and not _filled(row.get("复核人")):
            err("歧义与争议记录", idx, "有仲裁结论但缺少复核人")

    # 静态目录不可被计划外标注绕过
    if expected_publications is not None:
        extra_pubs = all_annotation_pubs - expected_publications
        if extra_pubs:
            errors.append(f"标注记录包含计划外公开号: {sorted(extra_pubs)}")
    if expected_tables is not None:
        extra_tb = all_annotation_tables - expected_tables
        if extra_tb:
            errors.append(f"标注记录包含计划外表格: {sorted(extra_tb)}")

    if declared_source not in ANNOTATION_SOURCES:
        errors.append(f"非法标注来源声明 {declared_source}")
    if declared_grade not in REFERENCE_GRADES:
        errors.append(f"非法参考等级声明 {declared_grade}")

    # 复核状态与歧义状态回写
    reviews = _review_index(rows_by_sheet["独立复核及仲裁记录"])
    unresolved_amb = _ambiguity_index(rows_by_sheet["歧义与争议记录"])
    for name in sorted(ANNOTATION_SHEETS | RELATION_SHEETS):
        for row in rows_by_sheet[name]:
            key = (_pub(row), _record_id(row))
            if row["__record_state__"] in ("annotated", "review_pending"):
                if key in unresolved_amb:
                    row["__record_state__"] = "disputed"
                elif key in reviews:
                    rv = reviews[key][-1]
                    concl = _s(rv.get("复核结论") or rv.get("仲裁结论"))
                    if concl in ("approved", "confirmed_correct", "确认"):
                        row["__record_state__"] = "approved"
                    elif concl:
                        row["__record_state__"] = "reviewed"
            row["__annotation_source__"] = _s(row.get("标注来源") or declared_source)
            row["__field_verification__"] = _s(row.get("字段验证状态") or "unverified")

    return {"errors": errors, "warnings": warnings, "rows_by_sheet": rows_by_sheet,
            "catalog_ids": catalog_ids, "catalog_by_table": catalog_by_table,
            "states": states, "reviews": reviews, "unresolved_ambiguities": unresolved_amb}


def _admission(rows_by_sheet: dict[str, list[dict[str, str]]], *,
               declared_grade: str, declared_source: str,
               is_independent_human: bool) -> dict[str, Any]:
    """记录级 A1/A2/B/C1/C2/D 准入判定（不自动制造人工身份或确认）。"""
    admitted: dict[str, list[dict[str, str]]] = {}
    excluded: list[dict[str, str]] = []
    allowed = {"annotated", "review_pending", "reviewed", "approved", "disputed"}
    # 父记录人工确认集合：子记录不得在父记录缺少人工确认时越级进入 A1/A2
    base_confirmed = {
        (_pub(r), _record_id(r)) for r in rows_by_sheet.get("原始表格完整标注", [])
        if _filled(r.get("人工确认人")) and _filled(r.get("人工确认日期"))
        and _filled(r.get("人工确认结论")) and r["__record_state__"] == "approved"
    }
    # 流程/歧义/复核表作为溯源证据完整保留，不作为参考等级提升对象
    for name in sorted(REVIEW_SHEETS):
        if rows_by_sheet.get(name):
            admitted[name] = [dict(r, __admitted_grade__="process") for r in rows_by_sheet[name]]
    for name in sorted(ANNOTATION_SHEETS | RELATION_SHEETS):
        for row in rows_by_sheet.get(name, []):
            st = row["__record_state__"]
            if st not in allowed:
                excluded.append({"sheet": name, "record_id": _record_id(row),
                                 "reason": f"record_state_{st}"})
                continue
            src = row["__annotation_source__"]
            grade = declared_grade
            row_grade = _s(row.get("参考等级"))
            if row_grade:
                grade = row_grade
            if grade not in REFERENCE_GRADES:
                excluded.append({"sheet": name, "record_id": _record_id(row),
                                 "reason": "invalid_grade"})
                continue
            reasons: list[str] = []
            if grade in ("A1", "A2"):
                parent_id = _s(row.get("父记录ID") or row.get("父记录引用ID"))
                if name in RELATION_SHEETS and parent_id and (_pub(row), parent_id) not in base_confirmed:
                    reasons.append("parent_record_not_human_confirmed")
                if not (is_independent_human or src in ("independent_human", "ai_assisted_human_confirmed")):
                    reasons.append("A_requires_human_or_ai_assisted_source")
                if grade == "A1" and src != "independent_human":
                    reasons.append("A1_requires_independent_human_source")
                if grade == "A2" and src != "ai_assisted_human_confirmed":
                    reasons.append("A2_requires_ai_assisted_human_confirmed")
                if st != "approved":
                    reasons.append("A_requires_approved_review_state")
                if not (_filled(row.get("人工确认人")) and _filled(row.get("人工确认日期"))
                        and _filled(row.get("人工确认结论"))):
                    reasons.append("A_requires_per_record_human_confirmation")
                if not _filled(row.get("复核人")) and not _filled(row.get("人工确认人")):
                    reasons.append("A_requires_reviewer_identity")
            if grade == "C1":
                if src not in ("independent_ai", "ai_assisted_human_confirmed"):
                    reasons.append("C1_requires_independent_ai_source")
                if not _filled(row.get("证据定位") or row.get("原文证据定位")):
                    reasons.append("C1_requires_locatable_source_evidence")
                ver = row["__field_verification__"]
                if ver not in ("independently_verified", "source_supported", "structurally_valid"):
                    reasons.append("C1_requires_independent_field_verification")
            if reasons:
                excluded.append({"sheet": name, "record_id": _record_id(row), "reason": ";".join(reasons)})
                continue
            row = dict(row)
            row["__admitted_grade__"] = grade
            admitted.setdefault(name, []).append(row)
    real_a = any(r.get("__admitted_grade__") in ("A1", "A2")
                 for rows in admitted.values() for r in rows)
    return {"admitted": admitted, "excluded": excluded, "counted_as_real_A_level": real_a,
            "A1_count": sum(1 for rows in admitted.values() for r in rows if r.get("__admitted_grade__") == "A1"),
            "A2_count": sum(1 for rows in admitted.values() for r in rows if r.get("__admitted_grade__") == "A2"),
            "C1_count": sum(1 for rows in admitted.values() for r in rows if r.get("__admitted_grade__") == "C1"),
            "C2_count": sum(1 for rows in admitted.values() for r in rows if r.get("__admitted_grade__") == "C2")}


def _build_scope_manifest(rows_by_sheet: dict[str, list[dict[str, str]]],
                          catalog_by_table: dict[tuple[str, str], dict[str, str]],
                          declared_scope: str,
                          scope_overrides: dict[tuple[str, str], dict[str, Any]] | None) -> dict[str, Any]:
    """由实际标注覆盖决定参考范围，禁止以声明覆盖实际覆盖。"""
    base = rows_by_sheet.get("原始表格完整标注", [])
    reviews = _review_index(rows_by_sheet.get("独立复核及仲裁记录", []))
    amb = _ambiguity_index(rows_by_sheet.get("歧义与争议记录", []))
    overrides = scope_overrides or {}
    by_table: dict[tuple[str, str], list[dict[str, str]]] = {}
    for r in base:
        key = (_pub(r), _table(r))
        if key[0] and key[1]:
            by_table.setdefault(key, []).append(r)
    items = []
    for key in sorted(set(catalog_by_table) | set(by_table)):
        pub, tid = key
        cat = catalog_by_table.get(key, {})
        ov = overrides.get(key, {})
        rows = by_table.get(key, [])
        annotated = [r for r in rows if r["__record_state__"] in
                     ("annotated", "review_pending", "reviewed", "approved", "disputed")]
        reviewed = [r for r in annotated if (_pub(r), _record_id(r)) in reviews]
        valid_raw = _s(ov.get("valid_record_count") or cat.get("原件有效记录数"))
        valid_count = int(valid_raw) if valid_raw.isdigit() else None
        counting_basis = _s(ov.get("counting_basis") or cat.get("计数依据"))
        exclusions = _s(ov.get("exclusions") or cat.get("排除项及依据"))
        unresolved = sum(1 for r in annotated if (_pub(r), _record_id(r)) in amb)
        row_nums = [int(r["表格行"]) for r in annotated if _s(r.get("表格行")).isdigit()]
        complete = bool(
            valid_count is not None and len(annotated) >= valid_count
            and unresolved == 0 and _filled(ov.get("scope_confirmed_by") or cat.get("范围确认人"))
            and _filled(ov.get("scope_confirmed_date") or cat.get("范围确认日期"))
        )
        items.append({
            "publication": pub, "table_id": tid,
            "pdf_sha256": _s(cat.get("原件SHA256")),
            "physical_page": _s(cat.get("物理页码")),
            "logical_table_group_id": _s(cat.get("逻辑表格组ID")),
            "annotated_row_range": f"{min(row_nums)}-{max(row_nums)}" if row_nums else "",
            "valid_record_count": valid_count, "counting_basis": counting_basis,
            "annotated_record_count": len(annotated), "reviewed_record_count": len(reviewed),
            "exclusions": exclusions, "unresolved_ambiguity_count": unresolved,
            "scope_complete": complete,
            "scope_confirmed_by": _s(ov.get("scope_confirmed_by") or cat.get("范围确认人")),
            "scope_confirmed_date": _s(ov.get("scope_confirmed_date") or cat.get("范围确认日期")),
        })
    all_complete = bool(items) and all(it["scope_complete"] for it in items)
    if all_complete and declared_scope in ("complete_manual", "scoped_complete"):
        derived = declared_scope
    else:
        derived = "partially_verified"
    return {"protocol": "scope-manifest-v0.8.2", "tables": items,
            "declared_scope": declared_scope, "derived_reference_scope": derived,
            "reference_complete": derived in ("complete_manual", "scoped_complete"),
            "scope_override_rejected": (declared_scope in ("complete_manual", "scoped_complete")
                                        and derived != declared_scope),
            "note": "完整范围只能评价对应表格范围；部分标注不得声明完整参考或输出整篇召回率"}


def _write_frozen_version(output_dir: Path, version: str, payload: dict[str, Any],
                          manifest: dict[str, Any], raw_source: Path | None,
                          *, parent_version: str | None = None,
                          revision_reason: str | None = None,
                          inject_exception_at: str | None = None) -> dict[str, Any]:
    version_dir = output_dir / version
    version_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = version_dir / "manifest.json"
    content_path = version_dir / "content.json"
    raw_name = "raw_workbook.xlsx" if (raw_source and raw_source.suffix.lower() == ".xlsx") \
        else (f"raw_source{raw_source.suffix.lower()}" if raw_source else "")
    raw_path = version_dir / raw_name if raw_name else None
    created: list[Path] = []
    try:
        if inject_exception_at == "raw_copy":
            raise RuntimeError("injected write failure at raw_copy")
        if raw_source is not None and raw_path is not None and not raw_path.exists():
            shutil.copy2(raw_source, raw_path)
            created.append(raw_path)
        if inject_exception_at == "content":
            raise RuntimeError("injected write failure at content")
        content_text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        _atomic_write(content_path, content_text)
        created.append(content_path)
        if inject_exception_at == "manifest":
            raise RuntimeError("injected write failure at manifest")
        if parent_version:
            parent_manifest = output_dir / parent_version / "manifest.json"
            if not parent_manifest.exists():
                raise ValueError(f"父版本不存在或未冻结: {parent_version}")
            if not _s(revision_reason):
                raise ValueError("修订必须提供 revision_reason")
            manifest["lineage"] = {
                "parent_version": parent_version,
                "parent_content_hash": json.loads(parent_manifest.read_text(encoding="utf-8"))["content_hash"],
                "revision_reason": _s(revision_reason),
            }
        manifest["content_sha256"] = hashlib.sha256(content_text.encode("utf-8")).hexdigest()
        _atomic_write(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True))
        created.append(manifest_path)
        return {"content_path": content_path, "manifest_path": manifest_path, "raw_path": raw_path}
    except Exception:
        for p in created:
            try:
                p.unlink()
            except OSError:
                pass
        raise


def import_annotation(xlsx_path: str | Path | None = None, *, output_dir: str | Path,
                      dataset_version: str, json_path: str | Path | None = None,
                      protocol_version: str = PIPELINE_VERSION,
                      declared_grade: str = "C1",
                      declared_source: str = "independent_ai",
                      declared_scope: str = "partially_verified",
                      is_independent_human: bool = False,
                      source_manifest: dict[str, Any] | None = None,
                      expected_publications: set[str] | None = None,
                      expected_tables: set[Any] | None = None,
                      scope_overrides: dict[tuple[str, str], dict[str, Any]] | None = None,
                      parent_version: str | None = None,
                      revision_reason: str | None = None,
                      new_lineage: bool = False,
                      inject_exception_at: str | None = None) -> dict[str, Any]:
    """导入 Excel 或 JSON 标注并冻结为不可变版本（同一核心校验与准入规则）。"""
    version = validate_version_name(dataset_version)
    if protocol_version != PIPELINE_VERSION:
        raise ValueError(f"unsupported pipeline protocol: {protocol_version}")
    if bool(xlsx_path) == bool(json_path):
        raise ValueError("必须且只能提供 xlsx_path 或 json_path 之一")
    source_path = Path(xlsx_path or json_path)
    if not source_path.exists():
        raise FileNotFoundError(source_path)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_sha = _sha256_file(source_path)
    if xlsx_path:
        sheets = _load_sheets_from_xlsx(source_path)
    else:
        raw = json.loads(source_path.read_text(encoding="utf-8"))
        sheets = {k: v for k, v in raw.get("sheets", {}).items() if isinstance(v, list)}
        missing = [s for s in REQUIRED_SHEETS if s not in sheets]
        if missing:
            raise ValueError(f"missing required sheets in JSON: {missing}")

    exp_pub = _normalize_expected_publications(expected_publications)
    exp_tab = _normalize_expected_tables(expected_tables)
    checked = _validate_rows(sheets, expected_publications=exp_pub, expected_tables=exp_tab,
                             source_manifest=source_manifest, declared_source=declared_source,
                             declared_grade=declared_grade)
    if checked["errors"]:
        return {"status": "validation_failed", "errors": checked["errors"],
                "warnings": checked["warnings"], "frozen": False,
                "raw_workbook_sha256": raw_sha, "dataset_version": version,
                "A1_count": 0, "A2_count": 0, "C1_count": 0, "C2_count": 0}

    admission = _admission(checked["rows_by_sheet"], declared_grade=declared_grade,
                           declared_source=declared_source, is_independent_human=is_independent_human)
    scope = _build_scope_manifest(checked["rows_by_sheet"], checked["catalog_by_table"],
                                  declared_scope, scope_overrides)

    canonical: dict[str, Any] = {
        "schema_version": GOLD_SCHEMA_VERSION, "protocol_version": protocol_version,
        "dataset_version": version, "declared_grade": declared_grade,
        "declared_source": declared_source, "is_independent_human": bool(is_independent_human),
        "sheets": {k: v for k, v in admission["admitted"].items() if v},
        "catalog": checked["rows_by_sheet"]["专利与表格清单"],
        "excluded_records": admission["excluded"],
        "reference_scope_manifest": scope,
        "warnings": checked["warnings"],
        "counts": {k: admission[k] for k in ("A1_count", "A2_count", "C1_count", "C2_count")},
    }
    content_hash = _canonical_hash(canonical)
    canonical["content_hash"] = content_hash
    canonical["raw_file_sha256"] = raw_sha
    canonical["raw_file_name"] = source_path.name
    canonical["frozen_at"] = _utc_now()

    manifest = {
        "manifest_version": MANIFEST_VERSION, "dataset_version": version,
        "protocol_version": protocol_version, "content_hash": content_hash,
        "raw_file_sha256": raw_sha, "raw_file_name": source_path.name,
        "declared_grade": declared_grade, "declared_source": declared_source,
        "counted_as_real_A_level": admission["counted_as_real_A_level"],
        **canonical["counts"],
        "reference_scope": scope["derived_reference_scope"],
        "reference_complete": scope["reference_complete"],
        "policy": "never_auto_write_to_formal_db_or_training_dataset",
    }

    with _VersionLock(output_dir / f".{version}.freeze.lock"):
        manifest_path = output_dir / version / "manifest.json"
        if manifest_path.exists():
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
            existing_content = json.loads((output_dir / version / "content.json").read_text(encoding="utf-8"))
            if existing.get("content_hash") == content_hash and existing.get("raw_file_sha256") == raw_sha \
                    and _canonical_hash({k: v for k, v in existing_content.items()
                                         if k not in ("content_hash", "raw_file_sha256", "raw_file_name", "frozen_at")}) == content_hash:
                return {"status": "frozen_idempotent", "frozen": True,
                        "manifest_path": str(manifest_path),
                        "content_path": str(output_dir / version / "content.json"),
                        "manifest": existing, "errors": [], "warnings": checked["warnings"],
                        "A1_count": existing.get("A1_count", 0), "A2_count": existing.get("A2_count", 0),
                        "C1_count": existing.get("C1_count", 0), "C2_count": existing.get("C2_count", 0),
                        "counted_as_real_A_level": existing.get("counted_as_real_A_level", False)}
            raise FrozenVersionConflict(
                f"版本 {version} 已冻结且内容不同（existing={existing.get('content_hash')} new={content_hash}），"
                "必须生成新版本并提供 parent_version 与 revision_reason")
        existing_versions = [p.parent.name for p in output_dir.glob("*/manifest.json")
                             if p.parent.name != version and _VERSION_RE.fullmatch(p.parent.name)]
        if existing_versions and not parent_version and not new_lineage:
            raise ValueError(
                f"目录已存在冻结版本 {sorted(existing_versions)}，新版本必须提供 parent_version 与 "
                "revision_reason，或显式声明 new_lineage=True")
        written = _write_frozen_version(output_dir, version, canonical, manifest,
                                        source_path,
                                        parent_version=parent_version,
                                        revision_reason=revision_reason,
                                        inject_exception_at=inject_exception_at)
        return {"status": "frozen_not_counted_as_A" if not admission["counted_as_real_A_level"] else "frozen",
                "frozen": True, "manifest_path": str(written["manifest_path"]),
                "content_path": str(written["content_path"]),
                "raw_copy": str(written["raw_path"]) if written["raw_path"] and written["raw_path"].exists() else "",
                "manifest": json.loads(written["manifest_path"].read_text(encoding="utf-8")),
                "errors": [], "warnings": checked["warnings"], **canonical["counts"],
                "counted_as_real_A_level": admission["counted_as_real_A_level"]}


def load_frozen_version(manifest_path: str | Path) -> dict[str, Any]:
    """核查清单、内容、原始工作簿三者一致性；任何篡改均拒绝加载。"""
    mp = Path(manifest_path)
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    validate_version_name(manifest["dataset_version"])
    cp = mp.parent / "content.json"
    content_text = cp.read_text(encoding="utf-8")
    content = json.loads(content_text)
    if hashlib.sha256(content_text.encode("utf-8")).hexdigest() != manifest.get("content_sha256"):
        raise ValueError("冻结内容文件哈希与清单不一致")
    recomputed = _canonical_hash({k: v for k, v in content.items()
                                  if k not in ("content_hash", "raw_file_sha256",
                                               "raw_file_name", "frozen_at")})
    if recomputed != manifest["content_hash"] or content["content_hash"] != manifest["content_hash"]:
        raise ValueError("冻结科研内容哈希与清单不一致")
    candidates = [mp.parent / "raw_workbook.xlsx",
                  mp.parent / f"raw_source{Path(content.get('raw_file_name', '')).suffix.lower()}"]
    raw_path = next((p for p in candidates if p.exists()), None)
    if raw_path is None or not raw_path.exists() or _sha256_file(raw_path) != manifest["raw_file_sha256"]:
        raise ValueError("原始工作簿哈希与清单不一致")
    if content.get("raw_file_sha256") != manifest["raw_file_sha256"]:
        raise ValueError("内容与清单的原始文件哈希不一致")
    return {"manifest": manifest, "gold": content, "reproducible": True}


def _evidence_of(row: dict[str, str]) -> dict[str, str]:
    ev = _s(row.get("证据定位") or row.get("原文证据定位"))
    return {"location": ev, "physical_page": _s(row.get("物理页码")),
            "table_id": _table(row), "table_row": _s(row.get("表格行")),
            "table_col": _s(row.get("表格列")), "raw_evidence_sha256": _s(row.get("原始证据哈希"))}


def _field_status(row: dict[str, str], key: str) -> str:
    val = _s(row.get(key))
    if val in _FIELD_STATUS_ALLOWED:
        return val
    st = _s(row.get("字段状态"))
    return st if st in _FIELD_STATUS_ALLOWED else ("reported" if _filled(val) else "not_reported_in_source")


def gold_to_reference_v082(gold: dict[str, Any], publication: str, *,
                           reference_scope: str | None = None,
                           reference_level: str | None = None) -> dict[str, Any]:
    """将已冻结的 v0.8.2 标注完整转换为 br-eval-v0.8.1 可消费的参考结构。"""
    if gold.get("protocol_version") != PIPELINE_VERSION:
        raise ValueError("gold_to_reference_v082 requires brr-gold-pipeline-v0.8.2 content")
    admitted = gold.get("sheets", {})
    scope_manifest = gold.get("reference_scope_manifest") or {}
    derived_scope = scope_manifest.get("derived_reference_scope") or "partially_verified"
    if reference_scope in ("complete_manual", "scoped_complete") and derived_scope != reference_scope:
        raise ValueError("参考范围完整性不足，禁止声明为完整参考")
    eff_scope = reference_scope or derived_scope
    grades = {r.get("__admitted_grade__") for rows in admitted.values() for r in rows
              if r.get("__admitted_grade__") in REFERENCE_GRADES}
    if reference_level is None:
        if gold.get("counted_as_real_A_level"):
            reference_level = "A"
        elif "B" in grades:
            reference_level = "B"
        elif "C" in grades or grades & {"C1", "C2"}:
            reference_level = "C"
        elif "D" in grades:
            reference_level = "D"
        else:
            reference_level = "C"
    if reference_level == "A" and not gold.get("counted_as_real_A_level"):
        raise ValueError("refusing to treat non-A1/A2 gold as A-level reference")

    def rows_of(sheet: str) -> list[dict[str, str]]:
        return [r for r in admitted.get(sheet, []) if _pub(r) == publication]

    base = rows_of("原始表格完整标注")
    pairs = rows_of("正反义链与双链配对")
    mods = rows_of("化学修饰标注")
    conds = rows_of("实验条件标注")
    meas = rows_of("实验测量标注")
    rels = rows_of("跨表格关系标注")
    ambs = rows_of("歧义与争议记录")
    revs = rows_of("独立复核及仲裁记录")
    scope_rows = [it for it in scope_manifest.get("tables", []) if it["publication"] == publication]
    tables = {it["table_id"] for it in scope_rows} or {_table(r) for r in base if _table(r)}
    pages = {it["physical_page"] for it in scope_rows if it.get("physical_page")} \
            or {_s(r.get("物理页码")) for r in base if _s(r.get("物理页码"))}

    mods_by_parent: dict[str, list[dict[str, Any]]] = {}
    for m in mods:
        pid = _s(m.get("父记录ID") or m.get("父记录引用ID"))
        mods_by_parent.setdefault(pid, []).append({
            "record_id": _record_id(m), "parent_record_id": pid,
            "strand_id": _s(m.get("链身份")), "strand_role": _s(m.get("链身份")),
            "coordinate_type": _s(m.get("坐标类型")), "position": _s(m.get("修饰位置")),
            "mod_type": _s(m.get("修饰类型")), "category": _s(m.get("坐标类型")),
            "raw_notation": _s(m.get("原始修饰记法")), "parse_status": _s(m.get("解析状态")),
            "evidence": _evidence_of(m), "field_status": _s(m.get("字段状态") or "reported"),
            "verification_status": _s(m.get("字段验证状态") or "unverified"),
            "admitted_grade": m.get("__admitted_grade__"),
        })
    conds_by_parent: dict[str, list[dict[str, str]]] = {}
    for c in conds:
        conds_by_parent.setdefault(_s(c.get("父记录ID") or c.get("父记录引用ID")), []).append(c)
    meas_by_parent: dict[str, list[dict[str, str]]] = {}
    for m in meas:
        meas_by_parent.setdefault(_s(m.get("父记录ID") or c_parent(m)), []).append(m)
    pairs_by_parent: dict[str, dict[str, str]] = {}
    for p in pairs:
        pairs_by_parent[_s(p.get("父记录ID") or p.get("父记录引用ID"))] = p

    records: list[dict[str, Any]] = []
    for r in base:
        rid = _record_id(r)
        sense = {"raw": _s(r.get("正义链序列")), "normalized": _s(r.get("正义链序列")).upper(),
                 "role": "sense", "direction": "5to3",
                 "modifications": [m for m in mods_by_parent.get(rid, [])
                                   if m["strand_id"] in ("sense", "正义链", "")]}
        anti = {"raw": _s(r.get("反义链序列")), "normalized": _s(r.get("反义链序列")).upper(),
                "role": "antisense", "direction": "5to3",
                "modifications": [m for m in mods_by_parent.get(rid, [])
                                  if m["strand_id"] in ("antisense", "反义链", "")]}
        seq_block: dict[str, Any] = {}
        if sense["raw"]:
            seq_block["sense"] = sense
        if anti["raw"]:
            seq_block["antisense"] = anti
        pair = pairs_by_parent.get(rid, {})
        if pair:
            seq_block["duplex_pair"] = _s(pair.get("配对依据") or rid)
        fstatus = {
            "compound_id": _field_status(r, "化合物编号"),
            "target_gene": _field_status(r, "靶基因"),
            "cell_line_raw": _field_status(r, "细胞系"),
            "concentration_raw": _field_status(r, "浓度"),
            "time_raw": _field_status(r, "时间"),
            "metric_type": _field_status(r, "指标类型"),
            "raw_value": _field_status(r, "测量值"),
            "raw_unit": _field_status(r, "测量单位"),
            "sense_sequence": _field_status(r, "正义链序列"),
            "antisense_sequence": _field_status(r, "反义链序列"),
            "field_evidence": "reported" if _filled(r.get("证据定位")) else "missing_extraction",
        }
        shared = {
            "annotation_id": rid, "publication": publication,
            "compound_id": _s(r.get("化合物编号")), "seq_id_no": _s(r.get("SEQ_ID")),
            "evidence": _evidence_of(r), "sequence": seq_block,
            "target_gene": _s(r.get("靶基因")),
            "field_status": fstatus,
            "modification_status": "reported" if mods_by_parent.get(rid) else "not_reported",
            "admitted_grade": r.get("__admitted_grade__"),
            "verification_status": _s(r.get("字段验证状态") or "unverified"),
            "field_evidence": {_s(r.get("证据定位") or "location"): _evidence_of(r)},
        }
        cs = conds_by_parent.get(rid) or [{}]
        ms = meas_by_parent.get(rid) or [{}]
        for ci, c in enumerate(cs):
            for mi, m in enumerate(ms):
                eid = _s(c.get("实验编号") or m.get("实验编号") or r.get("实验编号"))
                exp = {"experiment_id": eid, "cell_line_raw": _s(c.get("细胞系") or r.get("细胞系")),
                       "concentration_raw": _s(c.get("浓度") or r.get("浓度")),
                       "time_raw": _s(c.get("时间") or r.get("时间")),
                       "delivery": _s(c.get("实验方法/递送方式"))}
                meas_block = {"measurement_id": _s(m.get("测量编号")),
                              "metric_type": _s(m.get("指标类型") or r.get("指标类型")),
                              "raw_value": _s(m.get("测量值") or r.get("测量值")),
                              "raw_unit": _s(m.get("测量单位") or r.get("测量单位")),
                              "sd_sem_n": _s(m.get("SD/SEM/n"))}
                row_status = dict(fstatus)
                for k, col in (("cell_line_raw", "细胞系"), ("concentration_raw", "浓度"),
                               ("time_raw", "时间"), ("metric_type", "指标类型"),
                               ("raw_value", "测量值"), ("raw_unit", "测量单位")):
                    if k in ("cell_line_raw", "concentration_raw", "time_raw") and c:
                        row_status[k] = _field_status(c, col)
                    elif k in ("metric_type", "raw_value", "raw_unit") and m:
                        row_status[k] = _field_status(m, col)
                rec = dict(shared)
                rec["record_id"] = f"{rid}|E{ci}|M{mi}" if (len(cs) > 1 or len(ms) > 1) else rid
                rec["annotation_id"] = rec["record_id"]
                rec["parent_annotation_id"] = rid
                rec["experiment"] = exp
                rec["measurement"] = meas_block
                rec["experiment_id"] = eid
                rec["measurement_id"] = meas_block["measurement_id"]
                rec["field_status"] = row_status
                rec["association"] = {"status": "confirmed" if (
                    _filled(rid) and _filled(eid)) else "unverified",
                    "experiment_id": eid, "sequence_id": rid}
                records.append(rec)

    relation_records = [{
        "record_id": _record_id(rel), "publication": publication,
        "source_table_id": _s(rel.get("源表格ID")), "target_table_id": _s(rel.get("目标表格ID")),
        "relation_type": _s(rel.get("关系类型")), "basis": _s(rel.get("关联依据")),
        "sequence": _s(rel.get("父记录ID") or rel.get("父记录引用ID")),
        "experiment_id": _s(rel.get("实验编号")),
        "compound_id": _s(rel.get("化合物编号")),
        "evidence": _evidence_of(rel), "admitted_grade": rel.get("__admitted_grade__"),
    } for rel in rels]
    return {
        "publication": publication, "reference_level": reference_level,
        "reference_grade": ",".join(sorted(grades)) or "C2",
        "reference_scope": eff_scope,
        "reference_complete": eff_scope in ("complete_manual", "scoped_complete"),
        "evaluation_scope": ("table_scope" if eff_scope in ("scoped_complete", "partially_verified")
                             else "patent"),
        "scope": {"pages": sorted(pages), "tables": sorted(tables)},
        "reference_scope_manifest": scope_manifest,
        "records": records, "relations": relation_records,
        "modifications": [m for ms in mods_by_parent.values() for m in ms],
        "experiments": [c for cs in conds_by_parent.values() for c in cs],
        "measurements": [m for ms in meas_by_parent.values() for m in ms],
        "duplex_pairs": pairs, "ambiguities": ambs, "reviews": revs,
        "excluded_records": gold.get("excluded_records", []),
        "field_verification_summary": {},
    }


def c_parent(m: dict[str, str]) -> str:
    return _s(m.get("父记录引用ID"))


def import_annotation_json(json_path: str | Path, **kwargs: Any) -> dict[str, Any]:
    """JSON 与 Excel 共用同一导入、校验、准入与冻结核心。"""
    return import_annotation(json_path=json_path, **kwargs)
