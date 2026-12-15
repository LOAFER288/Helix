#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把抓取与清洗产物幂等装载进 SQLite。

用法（在仓库根目录）：
    python scripts/load_data.py [--db PATH] [--data-dir PATH]

默认 `--data-dir` 为仓库根目录下的 `data`；默认 `--db` 遵循 `database.py`
的规则（优先环境变量 SIRNA_DB_PATH，否则仓库根目录 `system_logs.db`）。
脚本开始时会调用 `database.init_database()` 确保 8 张表存在。

一、trials.json（JSON 数组）→ trials 表（INSERT OR REPLACE，主键 nct_id）
    源键与映射：
    - `nct_id` → nct_id；缺失或为空串的记录会被跳过并计入 skipped。
    - `title` → title；缺失时退回 `official_title`，仍为空则写空串（满足 NOT NULL）。
    - `status` → status，`why_stopped` → why_stopped，`phase` → phase。
    - `conditions`（list）→ 各元素转文本后用 " | " 连接。
    - `interventions`（list of {name, type, description}）→ 每项按
      f"{type}: {name}".strip(": ") 格式化，再用 " | " 连接；description 不入表。
    - `sponsor` → sponsor。
    - `enrollment`（int|null）→ enrollment；空串或无法转成整数时存 NULL。
    - `start_date` → start_date，`completion_date` → completion_date，`url` → url。
    - `summary` → summary：优先取记录里的 `summary`（抓取时来自 ClinicalTrials.gov
      的 BriefSummary，已去 HTML 并压缩空白）；缺失时为空串 ""。
    - `official_title`、`primary_completion_date`、`study_type`、`query_sources`
      在 trials 表中没有对应列，直接忽略（official_title 仅当 title 缺失时作为
      title 的兜底）。
    trials.json 不存在时打印提示并按 0 条处理；JSON 非法或顶层不是数组时抛
    ValueError（带文件路径），避免把坏数据静默当成空数据。

二、literature/*.md、regulatory/*.md（带 YAML front matter 的 Markdown）→ documents 表
    （INSERT OR REPLACE，主键 doc_id）
    - 解析文件开头由 `---` 包起来的 YAML front matter（yaml.safe_load）。
    - 需要的键：doc_id、title、source_type、year、pmid、doi、url、license。
    - 正文为第二个 `---` 之后的内容，统一换行后 strip，按
      hashlib.sha256(text.encode("utf-8")).hexdigest() 计算 content_hash。
    - ingested_at 为 UTC 时间的 ISO 8601 字符串（精确到秒）。
    - 兜底规则（每次兜底计入 missing_fields）：
      * title、source_type、pmid、doi、url、license 缺失（键不存在、值为 None
        或空白字符串）→ 存空串 "";
      * year 缺失、空白或无法解析成整数 → 存 NULL；
      * doc_id 缺失或空白 → 退回文件名主干（path.stem）并计数，避免多篇文档
        以空串主键互相覆盖、破坏幂等；
      * 文件没有合法 front matter 时按“全部键缺失”处理，正文为整个文件内容。
    - YAML 语法错误或文件读取失败的文档会被跳过（计入 skipped、打印警告），
      其余文档继续装载；YAML 解析错误不向外抛。
    - 目录不存在时打印提示并按 0 篇处理。

三、pipeline.csv → pipeline 表（INSERT OR REPLACE，主键 drug_name）
    表头为：drug_name、target_gene、indications、delivery_system、company、
    highest_phase、status、approved_year、nct_ids、source_url。
    - drug_name 缺失或空白的行跳过并计入 skipped；
    - approved_year 为空或无法转成整数时存 NULL，其余字段统一转文本（缺失存空串）；
    - 其余未列出的列忽略；pipeline.csv 不存在时打印提示并按 0 条处理；
      CSV 无法读取（如缺少表头）时抛 ValueError（带文件路径）。
    - 人工核对口径与字段说明见 docs/管线表说明.md。

幂等性：trials 以 nct_id、documents 以 doc_id、pipeline 以 drug_name 为主键使用
INSERT OR REPLACE，重复运行只覆盖同一主键的行，不产生重复行（documents 的
ingested_at 会刷新，content_hash 不变）。

可导入的核心函数：`load_trials(conn, trials)`、`load_documents(conn, paths)`、
`load_pipeline(conn, rows)`、`load_all(data_dir, db_path=None)`；`main(argv)` 只
负责命令行参数解析、调用与打印。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import database  # noqa: E402  （需先把仓库根加入 sys.path 才能导入）

# ---------------------------------------------------------------------------
# 通用结构
# ---------------------------------------------------------------------------


@dataclass
class LoadResult:
    """一次装载的结果统计。"""

    loaded: int = 0  # 实际写入（含 OR REPLACE 覆盖）的条数
    skipped: int = 0  # 因缺主键、读取失败或 YAML 非法而跳过的条数
    missing_fields: Counter = field(default_factory=Counter)  # 字段名 -> 兜底次数


def _to_text(value: Any) -> str:
    """把源值转成文本：None → 空串，字符串原样返回，其他类型 str()。"""
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


# ---------------------------------------------------------------------------
# trials.json → trials 表
# ---------------------------------------------------------------------------

_TRIALS_COLUMNS = (
    "nct_id",
    "title",
    "status",
    "why_stopped",
    "phase",
    "conditions",
    "interventions",
    "sponsor",
    "enrollment",
    "start_date",
    "completion_date",
    "url",
    "summary",
)

_TRIALS_INSERT_SQL = (
    f"INSERT OR REPLACE INTO trials({', '.join(_TRIALS_COLUMNS)}) "
    f"VALUES ({', '.join(['?'] * len(_TRIALS_COLUMNS))})"
)


def _join_conditions(value: Any) -> str:
    """conditions：list → 各元素文本用 " | " 连接；None → 空串；字符串原样返回。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, Iterable):
        return " | ".join(_to_text(item) for item in value)
    return _to_text(value)


def _format_interventions(value: Any) -> str:
    """interventions：list of {name, type, description} → "type: name"，再用 " | " 连接。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if not isinstance(value, Iterable):
        return _to_text(value)
    parts = []
    for item in value:
        if isinstance(item, Mapping):
            item_type = _to_text(item.get("type"))
            item_name = _to_text(item.get("name"))
            parts.append(f"{item_type}: {item_name}".strip(": "))
        else:
            parts.append(_to_text(item))
    return " | ".join(parts)


def _to_int_or_none(value: Any) -> Optional[int]:
    """把 enrollment / year 之类的值转成 int；缺失、空串或非法值返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            try:
                number = float(text)
            except ValueError:
                return None
            return int(number) if number.is_integer() else None
    return None


def _trial_to_row(record: Mapping) -> tuple:
    """按 trials 表列顺序，把一条 trials.json 记录映射成待写入的行元组。"""
    nct_id = _to_text(record.get("nct_id")).strip()
    title = _to_text(record.get("title")).strip() or _to_text(record.get("official_title")).strip()
    return (
        nct_id,
        title,
        _to_text(record.get("status")),
        _to_text(record.get("why_stopped")),
        _to_text(record.get("phase")),
        _join_conditions(record.get("conditions")),
        _format_interventions(record.get("interventions")),
        _to_text(record.get("sponsor")),
        _to_int_or_none(record.get("enrollment")),
        _to_text(record.get("start_date")),
        _to_text(record.get("completion_date")),
        _to_text(record.get("url")),
        _to_text(record.get("summary")),
    )


def load_trials(conn: sqlite3.Connection, trials: Iterable[Mapping]) -> LoadResult:
    """把 trials 记录幂等写入 trials 表（INSERT OR REPLACE，主键 nct_id）。

    参数：
        conn: 已打开的读写连接（由调用方关闭）。
        trials: 记录字典的可迭代对象（通常来自 read_trials_json）。
    返回：
        LoadResult：loaded 为写入条数；skipped 为缺少 nct_id（或非映射）的条数。
    函数结束时已 commit，异常（如磁盘错误）向上抛。
    """
    result = LoadResult()
    for record in trials:
        if not isinstance(record, Mapping):
            result.skipped += 1
            continue
        row = _trial_to_row(record)
        if not row[0]:
            result.skipped += 1
            print(
                f"警告：trials.json 中有记录缺少 nct_id，已跳过（title={record.get('title', '')!r}）",
                file=sys.stderr,
            )
            continue
        conn.execute(_TRIALS_INSERT_SQL, row)
        result.loaded += 1
    conn.commit()
    return result


def read_trials_json(path: Path) -> list:
    """读取 trials.json 并返回记录列表。

    - 文件不存在：打印提示并返回空列表（按 0 条处理）。
    - JSON 非法或顶层不是数组（null 视为空数组）：抛 ValueError（带文件路径）。
    """
    json_path = Path(path)
    if not json_path.exists():
        print(f"提示：未找到 {json_path}，trials 按 0 条处理")
        return []
    try:
        with json_path.open("r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise ValueError(f"trials.json 不是合法的 JSON：{json_path}（{exc}）") from exc
    if data is None:
        return []
    if not isinstance(data, list):
        raise ValueError(f"trials.json 顶层应为 JSON 数组，实际是 {type(data).__name__}：{json_path}")
    return data


# ---------------------------------------------------------------------------
# Markdown（front matter）→ documents 表
# ---------------------------------------------------------------------------

_DOC_TEXT_KEYS = ("doc_id", "title", "source_type", "pmid", "doi", "url", "license")

_DOCUMENTS_INSERT_SQL = """
    INSERT OR REPLACE INTO documents(
        doc_id, title, source_type, year, pmid, doi, url, license, content_hash, ingested_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def parse_front_matter(text: str) -> tuple[dict, str]:
    """拆分 Markdown 的 YAML front matter 与正文。

    front matter 必须位于文件开头并由两行 `---` 包起来。返回 (meta, body)：
    meta 为 front matter 解析出的字典（缺失或不是映射时为空字典），body 为
    第二个 `---` 之后的正文（统一换行为 \\n 后 strip）。没有合法 front matter
    时返回 ({}, 全文 strip 后的文本)。

    注意：front matter 不是合法 YAML 时，`yaml.safe_load` 抛 `yaml.YAMLError`，
    由 load_documents 捕获并跳过该文档。
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    first_line = lines[0].lstrip("\ufeff").strip() if lines else ""
    if first_line != "---":
        return {}, normalized.strip()

    closing_index = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            closing_index = index
            break
    if closing_index is None:
        return {}, normalized.strip()

    yaml_block = "\n".join(lines[1:closing_index])
    body = "\n".join(lines[closing_index + 1:]).strip()
    meta = yaml.safe_load(yaml_block) if yaml_block.strip() else {}
    if not isinstance(meta, dict):
        meta = {}
    return meta, body


def load_documents(conn: sqlite3.Connection, paths: Iterable) -> LoadResult:
    """把带 YAML front matter 的 Markdown 文档幂等写入 documents 表。

    参数：
        conn: 已打开的读写连接（由调用方关闭）。
        paths: .md 文件路径的可迭代对象（如 data/literature/*.md）。
    返回：
        LoadResult：loaded 为写入篇数；skipped 为读取失败或 YAML 非法的篇数；
        missing_fields 为各字段兜底次数（doc_id、title、source_type、year、
        pmid、doi、url、license）。
    content_hash 为 strip 后正文的 SHA-256 十六进制字符串；doc_id 缺失时退回
    文件名主干（path.stem）。函数结束时已 commit，数据库写入异常向上抛。
    """
    result = LoadResult()
    for raw_path in paths:
        path = Path(raw_path)
        try:
            raw_text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            result.skipped += 1
            print(f"警告：读取文档失败，已跳过 {path}：{exc}", file=sys.stderr)
            continue
        try:
            meta, body = parse_front_matter(raw_text)
        except yaml.YAMLError as exc:
            result.skipped += 1
            print(f"警告：front matter 不是合法 YAML，已跳过 {path}：{exc}", file=sys.stderr)
            continue

        missing: Counter = Counter()
        values = {}
        for key in _DOC_TEXT_KEYS:
            text_value = _to_text(meta.get(key))
            if key == "doc_id":
                text_value = text_value.strip()
                if not text_value:
                    # 主键兜底：用文件名主干，保证重复装载仍落在同一行
                    text_value = path.stem
                    missing[key] += 1
            elif not text_value.strip():
                text_value = ""
                missing[key] += 1
            values[key] = text_value

        year_value = _to_int_or_none(meta.get("year"))
        if year_value is None:
            missing["year"] += 1

        content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
        ingested_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

        conn.execute(
            _DOCUMENTS_INSERT_SQL,
            (
                values["doc_id"],
                values["title"],
                values["source_type"],
                year_value,
                values["pmid"],
                values["doi"],
                values["url"],
                values["license"],
                content_hash,
                ingested_at,
            ),
        )
        result.loaded += 1
        result.missing_fields.update(missing)

    conn.commit()
    return result


def iter_markdown_files(directory: Path) -> list:
    """返回目录下 `*.md` 文件（按文件名排序）；目录不存在时打印提示并返回空列表。"""
    dir_path = Path(directory)
    if not dir_path.is_dir():
        print(f"提示：目录不存在 {dir_path}，按 0 篇处理")
        return []
    return sorted(p for p in dir_path.glob("*.md") if p.is_file())


# ---------------------------------------------------------------------------
# pipeline.csv → pipeline 表
# ---------------------------------------------------------------------------

_PIPELINE_COLUMNS = (
    "drug_name",
    "target_gene",
    "indications",
    "delivery_system",
    "company",
    "highest_phase",
    "status",
    "approved_year",
    "nct_ids",
    "source_url",
)

_PIPELINE_INSERT_SQL = (
    f"INSERT OR REPLACE INTO pipeline({', '.join(_PIPELINE_COLUMNS)}) "
    f"VALUES ({', '.join(['?'] * len(_PIPELINE_COLUMNS))})"
)


def read_pipeline_csv(path: Path) -> list[dict]:
    """读取 pipeline.csv 并返回记录字典列表。

    - 文件不存在：打印提示并返回空列表（按 0 条处理）。
    - 表头缺少必需列（如缺 drug_name 或文件为空）时抛 ValueError（带文件路径）。
    """
    csv_path = Path(path)
    if not csv_path.exists():
        print(f"提示：未找到 {csv_path}，pipeline 按 0 条处理")
        return []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fieldnames = reader.fieldnames or []
        missing = [col for col in _PIPELINE_COLUMNS if col not in fieldnames]
        if missing:
            raise ValueError(
                f"pipeline.csv 表头缺少列 {missing}：{csv_path}（实际表头：{fieldnames}）"
            )
        return [dict(row) for row in reader]


def load_pipeline(conn: sqlite3.Connection, rows: Iterable[Mapping]) -> LoadResult:
    """把管线记录幂等写入 pipeline 表（INSERT OR REPLACE，主键 drug_name）。

    approved_year 为空或非法时写 NULL；其余字段统一转文本（缺失写空串）。
    返回 LoadResult：loaded 为写入条数，skipped 为 drug_name 为空或非映射的条数。
    函数结束时已 commit，异常向上抛。
    """
    result = LoadResult()
    for record in rows:
        if not isinstance(record, Mapping):
            result.skipped += 1
            continue
        drug_name = _to_text(record.get("drug_name")).strip()
        if not drug_name:
            result.skipped += 1
            print("警告：pipeline.csv 中有记录缺少 drug_name，已跳过", file=sys.stderr)
            continue
        conn.execute(
            _PIPELINE_INSERT_SQL,
            (
                drug_name,
                _to_text(record.get("target_gene")).strip(),
                _to_text(record.get("indications")).strip(),
                _to_text(record.get("delivery_system")).strip(),
                _to_text(record.get("company")).strip(),
                _to_text(record.get("highest_phase")).strip(),
                _to_text(record.get("status")).strip(),
                _to_int_or_none(record.get("approved_year")),
                _to_text(record.get("nct_ids")).strip(),
                _to_text(record.get("source_url")).strip(),
            ),
        )
        result.loaded += 1
    conn.commit()
    return result


# ---------------------------------------------------------------------------
# 总装载入口
# ---------------------------------------------------------------------------


def load_all(data_dir: Optional[Path] = None, db_path: Optional[str] = None) -> dict:
    """确保数据库就绪，并把 data_dir 下的 trials、Markdown 文档与 pipeline 幂等装载入库。

    参数：
        data_dir: 数据目录，默认仓库根目录下 `data`；可为相对/绝对路径（支持中文）。
        db_path: 数据库路径，默认遵循 database.py 的规则。
    返回统计字典，键：
        db_path、data_dir、trials_loaded、trials_skipped、literature_loaded、
        regulatory_loaded、documents_skipped、missing_fields、documents_total、
        trials_total、pipeline_loaded、pipeline_skipped、pipeline_total
        （total 为装载后从库里 SELECT COUNT(*) 查得）。
    """
    data_root = Path(data_dir) if data_dir is not None and str(data_dir) != "" else REPO_ROOT / "data"
    database.init_database(db_path)

    trials_json = data_root / "trials.json"
    literature_dir = data_root / "literature"
    regulatory_dir = data_root / "regulatory"
    pipeline_csv = data_root / "pipeline.csv"

    conn = database.connect(db_path)
    try:
        trials_result = load_trials(conn, read_trials_json(trials_json))
        literature_result = load_documents(conn, iter_markdown_files(literature_dir))
        regulatory_result = load_documents(conn, iter_markdown_files(regulatory_dir))
        pipeline_result = load_pipeline(conn, read_pipeline_csv(pipeline_csv))

        documents_total = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        trials_total = conn.execute("SELECT COUNT(*) FROM trials").fetchone()[0]
        pipeline_total = conn.execute("SELECT COUNT(*) FROM pipeline").fetchone()[0]
    finally:
        conn.close()

    missing_fields: Counter = Counter(literature_result.missing_fields)
    missing_fields.update(regulatory_result.missing_fields)

    return {
        "db_path": database.resolve_db_path(db_path),
        "data_dir": str(data_root.resolve()),
        "trials_loaded": trials_result.loaded,
        "trials_skipped": trials_result.skipped,
        "literature_loaded": literature_result.loaded,
        "regulatory_loaded": regulatory_result.loaded,
        "documents_skipped": literature_result.skipped + regulatory_result.skipped,
        "missing_fields": dict(missing_fields),
        "documents_total": documents_total,
        "trials_total": trials_total,
        "pipeline_loaded": pipeline_result.loaded,
        "pipeline_skipped": pipeline_result.skipped,
        "pipeline_total": pipeline_total,
    }


def _format_summary(summary: Mapping) -> list:
    """把 load_all 的统计字典整理成命令行输出行。"""
    lines = [
        f"数据库：{summary['db_path']}",
        f"数据目录：{summary['data_dir']}",
    ]
    trials_line = f"trials 装载条数：{summary['trials_loaded']}"
    if summary["trials_skipped"]:
        trials_line += f"（跳过 {summary['trials_skipped']} 条）"
    lines.extend(
        [
            trials_line,
            f"文献 documents 条数：{summary['literature_loaded']}",
            f"监管 documents 条数：{summary['regulatory_loaded']}",
            f"documents 总行数：{summary['documents_total']}",
            f"trials 总行数：{summary['trials_total']}",
            (
                f"pipeline 装载条数：{summary['pipeline_loaded']}"
                + (f"（跳过 {summary['pipeline_skipped']} 条）" if summary["pipeline_skipped"] else "")
            ),
            f"pipeline 总行数：{summary['pipeline_total']}",
        ]
    )
    missing = summary["missing_fields"]
    if missing:
        detail = "，".join(f"{key}={count}" for key, count in sorted(missing.items()))
        lines.append(f"front matter 缺失字段兜底：{sum(missing.values())} 处（{detail}）")
    else:
        lines.append("front matter 缺失字段兜底：0 处")
    if summary["documents_skipped"]:
        lines.append(f"跳过 documents：{summary['documents_skipped']} 篇")
    return lines


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="把抓取产物（trials.json、literature/*.md、regulatory/*.md）幂等装载进 SQLite。"
    )
    parser.add_argument(
        "--db",
        default=None,
        help="数据库文件路径；默认取环境变量 SIRNA_DB_PATH，未设置时为仓库根目录下 system_logs.db",
    )
    parser.add_argument(
        "--data-dir",
        default=str(REPO_ROOT / "data"),
        help="数据目录（默认：仓库根目录下 data）",
    )
    args = parser.parse_args(argv)

    summary = load_all(args.data_dir, args.db)
    for line in _format_summary(summary):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
