#!/usr/bin/env python3
"""从 openFDA drug label 接口抓取已获批 siRNA 药物的 FDA 说明书并清洗为 Markdown。

用法:
    cd my_agent && python crawler/fetch_labels.py

输出:
    crawler/raw/openfda/{generic}.json   原始响应（完整保留）
    data/regulatory/{generic}.md         清洗后的 Markdown（YAML front matter + 正文）
    data/cleaning_labels.json            抓取与清洗统计
"""

from __future__ import annotations

import json
import re
import socket
import sys
import time
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
RAW_DIR = SCRIPT_DIR / "raw" / "openfda"
OUT_DIR = ROOT / "data" / "regulatory"
STATS_PATH = ROOT / "data" / "cleaning_labels.json"

ENDPOINT = "https://api.fda.gov/drug/label.json"
USER_AGENT = "sirna-rag-course/0.1"
TIMEOUT = 40
MAX_RETRIES = 3          # 首次请求失败后最多重试 3 次
BACKOFF_BASE = 1.0       # 指数退避基数（秒）：1s, 2s, 4s
MIN_INTERVAL = 0.5       # 相邻两次 HTTP 请求的最小间隔（秒）
MAX_RETRY_AFTER = 60.0   # Retry-After 上限（秒）

CANDIDATES = [
    "patisiran",
    "givosiran",
    "lumasiran",
    "inclisiran",
    "vutrisiran",
    "nedosiran",
    "fitusiran",
    "plozasiran",
]

# (小节标题, 候选字段（依次尝试，取第一个非空）, 是否必需)
SECTION_SPECS = [
    ("Indications and usage", ("indications_and_usage",), True),
    ("Dosage and administration", ("dosage_and_administration",), True),
    ("Warnings and cautions", ("warnings_and_cautions", "warnings"), False),
    ("Boxed warning", ("boxed_warning",), False),
    ("Adverse reactions", ("adverse_reactions",), False),
    ("Description", ("description",), False),
]

_last_request_at = 0.0


def build_search_url(generic: str) -> str:
    search = f'openfda.generic_name:"{generic}"'
    return f"{ENDPOINT}?{urlencode({'search': search, 'limit': 1})}"


def _wait_for_interval() -> None:
    """保证两次实际 HTTP 请求之间至少间隔 MIN_INTERVAL 秒。"""
    global _last_request_at
    wait = MIN_INTERVAL - (time.monotonic() - _last_request_at)
    if wait > 0:
        time.sleep(wait)
    _last_request_at = time.monotonic()


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    if seconds < 0:
        return None
    return min(seconds, MAX_RETRY_AFTER)


def fetch_label(generic: str) -> dict:
    """请求 openFDA。

    返回 status:
      - "found":     HTTP 200 且拿到合法 JSON（附带 raw_bytes / data / url）
      - "not_found": HTTP 404（无匹配，不重试）
      - "error":     重试耗尽或不可重试的 HTTP 错误
    """
    url = build_search_url(generic)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    last_reason = "unknown error"
    retry_after: float | None = None

    for attempt in range(MAX_RETRIES + 1):  # 首次请求 + 最多 3 次重试
        if attempt > 0:
            backoff = BACKOFF_BASE * (2 ** (attempt - 1))
            if retry_after is not None:
                backoff = max(backoff, retry_after)
            print(
                f"[retry] {generic}: 第 {attempt}/{MAX_RETRIES} 次重试，"
                f"等待 {backoff:.1f}s（原因: {last_reason}）",
                flush=True,
            )
            time.sleep(backoff)
        retry_after = None
        _wait_for_interval()
        request = Request(url, headers=headers, method="GET")
        try:
            with urlopen(request, timeout=TIMEOUT) as response:
                raw_bytes = response.read()
                charset = response.headers.get_content_charset() or "utf-8"
                raw_text = raw_bytes.decode(charset, errors="replace")
            data = json.loads(raw_text)
            if not isinstance(data, dict):
                raise ValueError("响应 JSON 顶层不是对象")
            return {
                "status": "found",
                "url": url,
                "raw_bytes": raw_bytes,
                "data": data,
            }
        except HTTPError as exc:
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                err_body = ""
            if exc.code == 404:
                print(f"[not_found] {generic}: HTTP 404（openFDA 无匹配）", flush=True)
                return {"status": "not_found", "code": 404, "body": err_body, "url": url}
            last_reason = f"HTTP {exc.code}"
            if exc.code == 429 or 500 <= exc.code < 600:
                retry_after = _parse_retry_after(
                    exc.headers.get("Retry-After") if exc.headers else None
                )
                print(f"[warn] {generic}: {last_reason}", flush=True)
                continue
            # 其他 4xx 不重试
            return {"status": "error", "reason": last_reason, "body": err_body, "url": url}
        except (
            URLError,
            TimeoutError,
            socket.timeout,
            ConnectionError,
            OSError,
            HTTPException,
            json.JSONDecodeError,
            ValueError,
        ) as exc:
            last_reason = f"{type(exc).__name__}: {exc}"
            print(f"[warn] {generic}: {last_reason}", flush=True)

    return {"status": "error", "reason": last_reason, "url": url}


def first_str(value) -> str:
    """把字段值（字符串或字符串列表）规整为去掉首尾空白的第一个非空字符串。"""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        for item in value:
            text = first_str(item)
            if text:
                return text
        return ""
    return str(value).strip()


def value_to_text(value) -> str:
    """字段值可能是字符串或列表：统一转字符串，多个元素用空行连接。"""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            text = value_to_text(item)
            if text:
                parts.append(text)
        return "\n\n".join(parts)
    return str(value)


def clean_text(value) -> str:
    """去 HTML 标签，规整空白与空行。

    只移除真正的 HTML 标签（以字母开头的 </?tag ...>），避免把说明书里的
    数学不等式（如 <60% ... >35%）误当成标签删掉；这类不等式在部分 siRNA
    药物说明书的剂量/警告章节中真实存在。
    """
    text = value_to_text(value)
    if not text.strip():
        return ""
    text = re.sub(r"</?[A-Za-z][A-Za-z0-9]*(?:\s[^<>]*)?/?>", " ", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in text.split("\n")]
    cleaned: list[str] = []
    for line in lines:
        if line:
            cleaned.append(line)
        elif cleaned and cleaned[-1] != "":
            cleaned.append("")  # 多个连续空行压成一个
    while cleaned and cleaned[-1] == "":
        cleaned.pop()
    return "\n".join(cleaned).strip()


def extract_sections(result: dict) -> tuple[list[tuple[str, str]], list[str]]:
    """返回 (小节列表[(标题, 清洗后正文)], 缺失的必需字段列表)。"""
    sections: list[tuple[str, str]] = []
    missing_required: list[str] = []
    for heading, keys, required in SECTION_SPECS:
        text = ""
        for key in keys:
            text = clean_text(result.get(key))
            if text:
                break
        if text:
            sections.append((heading, text))
        elif required:
            missing_required.append(keys[0])
    return sections, missing_required


def format_effective_date(effective_time: str) -> str:
    digits = effective_time.strip()
    if len(digits) >= 8 and digits[:8].isdigit():
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return ""


def build_document(
    generic: str, result: dict, sections: list[tuple[str, str]]
) -> tuple[str, str, dict]:
    """生成 Markdown 全文、正文（front matter 之后）与元数据。"""
    openfda = result.get("openfda")
    if not isinstance(openfda, dict):
        openfda = {}
    brand = first_str(openfda.get("brand_name")) or generic
    manufacturer = first_str(openfda.get("manufacturer_name"))
    effective_time = first_str(result.get("effective_time"))
    set_id = first_str(result.get("set_id"))

    year = (
        int(effective_time[:4])
        if len(effective_time) >= 4 and effective_time[:4].isdigit()
        else None
    )
    if set_id:
        url = f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={set_id}"
    else:
        url = f'https://api.fda.gov/drug/label.json?search=openfda.generic_name:"{generic}"'

    title = f"{brand} ({generic}): FDA label"
    meta = {
        "doc_id": f"label:{generic}",
        "title": title,
        "source_type": "label",
        "year": year,
        "generic_name": generic,
        "brand_name": brand,
        "manufacturer": manufacturer,
        "pmid": "",
        "doi": "",
        "url": url,
        "license": "openFDA drug label (public)",
        "effective_time": effective_time,
    }
    front_matter = yaml.safe_dump(
        meta, allow_unicode=True, sort_keys=False, default_flow_style=False
    )

    date_display = format_effective_date(effective_time)
    source_line = "**Source:** openFDA drug label API"
    if date_display:
        source_line += f" (effective {date_display})"

    parts = [f"# {title}", source_line]
    for heading, text in sections:
        parts.append(f"## {heading}\n\n{text}")
    body = "\n\n".join(parts) + "\n"
    content = "---\n" + front_matter + "---\n\n" + body
    return content, body, meta


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    STATS_PATH.parent.mkdir(parents=True, exist_ok=True)

    started = time.monotonic()
    found: list[str] = []
    not_found: list[str] = []
    skipped: list[str] = []
    errors: list[dict] = []
    sections_total = 0
    chars_total = 0

    for generic in CANDIDATES:
        print(f"[fetch] {generic} ...", flush=True)
        res = fetch_label(generic)
        status = res["status"]

        if status == "not_found":
            not_found.append(generic)
            continue
        if status == "error":
            reason = res.get("reason", "unknown error")
            print(f"[error] {generic}: {reason}", flush=True)
            errors.append({"generic": generic, "reason": reason})
            continue

        # 保存完整原始响应
        raw_path = RAW_DIR / f"{generic}.json"
        raw_path.write_bytes(res["raw_bytes"])

        data = res["data"]
        results = data.get("results")
        if (
            not isinstance(results, list)
            or not results
            or not isinstance(results[0], dict)
        ):
            print(f"[not_found] {generic}: HTTP 200 但响应中无 results", flush=True)
            not_found.append(generic)
            continue

        result = results[0]
        sections, missing_required = extract_sections(result)
        if missing_required:
            print(
                f"[skip] {generic}: 缺少必需章节 {', '.join(missing_required)}",
                flush=True,
            )
            skipped.append(generic)
            continue

        content, body, meta = build_document(generic, result, sections)
        out_path = OUT_DIR / f"{generic}.md"
        out_path.write_text(content, encoding="utf-8")

        found.append(generic)
        sections_total += len(sections)
        chars_total += len(body)
        print(
            f"[ok] {generic}: brand={meta['brand_name']!r}, year={meta['year']}, "
            f"sections={len(sections)}, chars={len(body)} -> {out_path}",
            flush=True,
        )

    stats = {
        "source": "openFDA drug label API",
        "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "requested": list(CANDIDATES),
        "found": found,
        "not_found": not_found,
        "skipped_missing_sections": skipped,
        "sections_total": sections_total,
        "chars_total": chars_total,
    }
    if errors:
        stats["errors"] = errors

    STATS_PATH.write_text(
        json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    elapsed = time.monotonic() - started
    print(
        f"[done] found={len(found)}, not_found={len(not_found)}, skipped={len(skipped)}, "
        f"errors={len(errors)}, sections_total={sections_total}, "
        f"chars_total={chars_total}, elapsed={elapsed:.2f}s",
        flush=True,
    )
    print(f"[stats] {STATS_PATH}", flush=True)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
