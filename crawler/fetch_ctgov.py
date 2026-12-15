#!/usr/bin/env python3
"""抓取 ClinicalTrials.gov API v2 中 siRNA 相关临床试验并清洗输出。

用法（在项目根目录或任意目录均可）：
    python crawler/fetch_ctgov.py

输出：
    crawler/raw/ctgov/{query}_page{n}.json   原始响应整页（便于复核）
    data/trials.json                         清洗后的试验数组
    data/cleaning_trials.json                清洗统计
仅使用 Python 标准库。
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# 路径与常量
# ---------------------------------------------------------------------------
CRAWLER_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CRAWLER_DIR.parent
RAW_DIR = CRAWLER_DIR / "raw" / "ctgov"
DATA_DIR = PROJECT_ROOT / "data"
TRIALS_PATH = DATA_DIR / "trials.json"
STATS_PATH = DATA_DIR / "cleaning_trials.json"

API_URL = "https://clinicaltrials.gov/api/v2/studies"
USER_AGENT = "sirna-rag-course/0.1"
TIMEOUT_SECONDS = 60
MAX_RETRIES = 3
BACKOFF_SECONDS = [2, 4, 8]
PAGE_SIZE = 100
REQUEST_INTERVAL_SECONDS = 0.5
MAX_PAGES_PER_QUERY = 200  # 安全阀，防止异常翻页导致死循环

FIELDS = [
    "NCTId",
    "BriefTitle",
    "OfficialTitle",
    "OverallStatus",
    "WhyStopped",
    "Phase",
    "Condition",
    "InterventionName",
    "InterventionType",
    "InterventionDescription",
    "LeadSponsorName",
    "EnrollmentCount",
    "StartDate",
    "CompletionDate",
    "PrimaryCompletionDate",
    "StudyType",
    "BriefSummary",
    "DetailedDescription",
]

# 查询名 -> 请求参数
QUERIES = [
    ("intr", {"query.intr": "siRNA"}),
    ("term", {"query.term": '"small interfering RNA"'}),
]

# 相关性关键词（不区分大小写，子串匹配）。
# 只用于“仅被 query.term 命中”的记录：query.intr=siRNA 是 ClinicalTrials.gov
# 对干预措施字段的结构化匹配，直接视为相关（很多 siRNA 药物登记时只写代号，
# 标题与简介里并不出现 siRNA 字样，例如 Inclisiran、Zilebesiran、ALN-xxxx）。
RELEVANCE_KEYWORDS = [
    "siRNA",
    "small interfering RNA",
    "small interfering ribonucleic acid",
    "short interfering RNA",
    "interfering ribonucleic acid",
    "RNA interference",
    "RNAi",
]

RELEVANCE_RULE = (
    "不做二次关键词丢弃：ClinicalTrials.gov 的 query.intr=siRNA（干预措施字段）与 "
    "query.term=\"small interfering RNA\" 已是结构化检索条件；实测按标题/简介/干预描述再过滤会误删 "
    "Inclisiran、Lumasiran、ARC-520 等只登记代号的真实 siRNA 试验。仅对“只被 term 命中且文本中"
    "找不到关键词”的记录做标记（term_only_without_keyword），供人工复核，不丢弃"
)

SOURCE_NAME = "ClinicalTrials.gov API v2"

# ---------------------------------------------------------------------------
# 日志
# ---------------------------------------------------------------------------
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover - 仅做兜底
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
)
log = logging.getLogger("fetch_ctgov")


# ---------------------------------------------------------------------------
# 网络请求
# ---------------------------------------------------------------------------
class FetchError(RuntimeError):
    """重试耗尽仍无法获取页面时抛出。"""


def request_page(params: dict[str, str]) -> bytes:
    """请求单页数据，失败时最多重试 MAX_RETRIES 次，指数退避。"""
    url = f"{API_URL}?{urllib.parse.urlencode(params)}"
    last_error: Exception | None = None

    for attempt in range(MAX_RETRIES + 1):
        if attempt > 0:
            wait = BACKOFF_SECONDS[min(attempt - 1, len(BACKOFF_SECONDS) - 1)]
            log.warning(
                "第 %d 次重试（共 %d 次），等待 %d 秒后重试：%s",
                attempt,
                MAX_RETRIES,
                wait,
                last_error,
            )
            time.sleep(wait)
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json",
                },
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
                raw = resp.read()
                # 简单校验返回体为合法 JSON，避免把错误页当数据保存
                json.loads(raw.decode("utf-8"))
                return raw
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read(300).decode("utf-8", errors="replace")
            except Exception:
                pass
            last_error = exc
            log.warning(
                "请求失败 HTTP %s %s %s",
                exc.code,
                exc.reason,
                f"body={body!r}" if body else "",
            )
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_error = exc
            log.warning("请求失败：%s: %s", type(exc).__name__, exc)

    raise FetchError(f"重试 {MAX_RETRIES} 次后仍失败：{url}；最后错误：{last_error}")


def fetch_query(
    query_name: str, query_params: dict[str, str], raw_dir: Path
) -> tuple[list[dict], dict]:
    """分页抓取单个查询的全部结果，同时保存原始页面。"""
    studies: list[dict] = []
    page = 0
    page_token: str | None = None
    total_count: int | None = None
    seen_tokens: set[str] = set()
    request_count = 0

    while True:
        page += 1
        if page > MAX_PAGES_PER_QUERY:
            raise FetchError(f"查询 {query_name} 超过最大页数 {MAX_PAGES_PER_QUERY}，中止")

        params: dict[str, str] = dict(query_params)
        params.update(
            {
                "fields": ",".join(FIELDS),
                "pageSize": str(PAGE_SIZE),
                "countTotal": "true",
            }
        )
        if page_token:
            params["pageToken"] = page_token

        started = time.monotonic()
        raw = request_page(params)
        elapsed = time.monotonic() - started
        request_count += 1

        raw_file = raw_dir / f"{query_name}_page{page}.json"
        raw_file.write_bytes(raw)
        payload = json.loads(raw.decode("utf-8"))

        page_studies = payload.get("studies") or []
        studies.extend(page_studies)
        if total_count is None and payload.get("totalCount") is not None:
            total_count = int(payload["totalCount"])
        if payload.get("totalCount") is not None:
            total_count = int(payload["totalCount"])

        log.info(
            "查询[%s] 第 %d 页：%d 条，耗时 %.2fs，已累计 %d 条，totalCount=%s，已保存 %s",
            query_name,
            page,
            len(page_studies),
            elapsed,
            len(studies),
            total_count,
            raw_file.relative_to(PROJECT_ROOT) if raw_file.is_relative_to(PROJECT_ROOT) else raw_file,
        )

        next_token = payload.get("nextPageToken")
        if not next_token:
            break
        if next_token in seen_tokens:
            log.warning("查询[%s] nextPageToken 重复出现，停止翻页以避免死循环", query_name)
            break
        if not page_studies:
            log.warning("查询[%s] 返回空页但仍有 nextPageToken，停止翻页", query_name)
            break
        seen_tokens.add(next_token)
        page_token = next_token
        time.sleep(REQUEST_INTERVAL_SECONDS)

    if total_count is not None and total_count != len(studies):
        log.warning(
            "查询[%s] 实际抓取 %d 条与 totalCount=%d 不一致，请检查是否被截断",
            query_name,
            len(studies),
            total_count,
        )

    meta = {
        "query": " ".join(f"{k}={v}" for k, v in query_params.items()),
        "total_count": total_count,
        "fetched": len(studies),
        "pages": page,
        "requests": request_count,
    }
    return studies, meta


# ---------------------------------------------------------------------------
# 清洗
# ---------------------------------------------------------------------------
def _get(mapping: object, *keys: str, default=None):
    """安全地按层级取值，任何一层缺失/类型不符时返回 default。"""
    cur = mapping
    for key in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(key)
        if cur is None:
            return default
    return cur


def _as_str(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _as_str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        s = _as_str(item)
        if s:
            out.append(s)
    return out


def _as_int_or_none(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        s = value.strip().replace(",", "")
        if not s:
            return None
        try:
            return int(float(s))
        except ValueError:
            return None
    return None


def _clean_text(value: object) -> str:
    """去 HTML 标签并把连续空白压成单个空格（用于简介/详细描述）。"""
    text = _as_str(value)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_study(study: dict) -> dict:
    """把 API 返回的单条 study 转成内部记录（尚未做相关性过滤）。"""
    if not isinstance(study, dict):
        study = {}
    protocol = study.get("protocolSection")
    if not isinstance(protocol, dict):
        protocol = {}
    study = protocol
    ident = study.get("identificationModule") or {}
    status_mod = study.get("statusModule") or {}
    design = study.get("designModule") or {}
    sponsor_mod = study.get("sponsorCollaboratorsModule") or {}
    cond_mod = study.get("conditionsModule") or {}
    arms_mod = study.get("armsInterventionsModule") or {}
    desc_mod = study.get("descriptionModule") or {}

    nct_id = _as_str(ident.get("nctId"))
    brief_title = _as_str(ident.get("briefTitle"))
    official_title = _as_str(ident.get("officialTitle"))
    status = _as_str(status_mod.get("overallStatus"))
    why_stopped = _as_str(status_mod.get("whyStopped"))
    start_date = _as_str(_get(status_mod, "startDateStruct", "date", default=""))
    completion_date = _as_str(_get(status_mod, "completionDateStruct", "date", default=""))
    primary_completion_date = _as_str(
        _get(status_mod, "primaryCompletionDateStruct", "date", default="")
    )

    phases_raw = design.get("phases")
    phases = _as_str_list(phases_raw) if isinstance(phases_raw, list) else []
    phase = "/".join(phases)
    study_type = _as_str(design.get("studyType"))
    enrollment = _as_int_or_none(_get(design, "enrollmentInfo", "count", default=None))

    sponsor = _as_str(_get(sponsor_mod, "leadSponsor", "name", default=""))
    conditions = _as_str_list(cond_mod.get("conditions"))
    summary = _clean_text(desc_mod.get("briefSummary"))
    # `_detailed` 仅用于相关性判断，写出 trials.json 前会移除
    detailed = _clean_text(desc_mod.get("detailedDescription"))

    interventions_raw = arms_mod.get("interventions")
    interventions: list[dict] = []
    if isinstance(interventions_raw, list):
        for item in interventions_raw:
            if not isinstance(item, dict):
                continue
            interventions.append(
                {
                    "name": _as_str(item.get("name")),
                    "type": _as_str(item.get("type")),
                    "description": _as_str(item.get("description")),
                }
            )

    return {
        "nct_id": nct_id,
        "title": brief_title,
        "official_title": official_title,
        "status": status,
        "why_stopped": why_stopped,
        "phase": phase,
        "conditions": conditions,
        "interventions": interventions,
        "sponsor": sponsor,
        "enrollment": enrollment,
        "start_date": start_date,
        "completion_date": completion_date,
        "primary_completion_date": primary_completion_date,
        "study_type": study_type,
        "url": f"https://clinicaltrials.gov/study/{nct_id}" if nct_id else "",
        "summary": summary,
        "_detailed": detailed,
    }


def relevance_text(record: dict) -> str:
    parts = [
        record.get("title", ""),
        record.get("official_title", ""),
        record.get("summary", ""),
        record.get("_detailed", ""),
    ]
    for item in record.get("interventions", []):
        parts.append(item.get("name", ""))
        parts.append(item.get("description", ""))
    return " \n ".join(parts)


def matched_keywords(text: str) -> list[str]:
    lowered = text.lower()
    return [kw for kw in RELEVANCE_KEYWORDS if kw.lower() in lowered]


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    started_at = time.monotonic()
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    log.info("开始抓取 ClinicalTrials.gov API v2（siRNA 相关试验）")

    # nct_id -> 记录；保持首次出现顺序
    merged: dict[str, dict] = {}
    queries_meta: dict[str, dict] = {}
    raw_records = 0
    missing_nct = 0

    for query_name, query_params in QUERIES:
        studies, meta = fetch_query(query_name, query_params, RAW_DIR)
        queries_meta[query_name] = meta
        raw_records += len(studies)
        for study in studies:
            rec = parse_study(study)
            nct_id = rec["nct_id"]
            if not nct_id:
                missing_nct += 1
                continue
            if nct_id in merged:
                if query_name not in merged[nct_id]["query_sources"]:
                    merged[nct_id]["query_sources"].append(query_name)
            else:
                rec["query_sources"] = [query_name]
                merged[nct_id] = rec
        # 下一次请求前已翻页 sleep；查询之间也间隔一下
        if query_name != QUERIES[-1][0]:
            time.sleep(REQUEST_INTERVAL_SECONDS)

    unique_nct = len(merged)

    kept: list[dict] = []
    flagged_no_keyword: list[dict] = []
    for nct_id, rec in merged.items():
        # 规则见 RELEVANCE_RULE：不丢弃；只标记未命中关键词的 term-only 记录
        from_intr = "intr" in rec.get("query_sources", [])
        hits = matched_keywords(relevance_text(rec))
        rec.pop("_detailed", None)
        if not from_intr and not hits:
            flagged_no_keyword.append({"nct_id": nct_id, "title": rec.get("title", "")})
        kept.append(rec)

    # 稳定排序，便于复核与 diff
    kept.sort(key=lambda r: r["nct_id"])
    flagged_no_keyword.sort(key=lambda item: item["nct_id"])
    kept_from_intr = sum(1 for r in kept if "intr" in r.get("query_sources", []))
    kept_only_term = len(kept) - kept_from_intr
    term_only_records = sum(1 for r in merged.values() if r.get("query_sources") == ["term"])
    dropped = 0
    dropped_ratio = 0.0

    log.info(
        "汇总：原始 %d 条，去重后 %d 条，全部保留（不做二次丢弃）；其中 intr 命中 %d 条、"
        "仅 term 命中 %d 条（其中文本未命中关键词 %d 条，已标记供人工复核）",
        raw_records,
        unique_nct,
        kept_from_intr,
        kept_only_term,
        len(flagged_no_keyword),
    )
    for sample in flagged_no_keyword[:5]:
        log.info("待复核样例：%s: %s", sample["nct_id"], sample["title"][:80])

    # 写出 cleaned trials
    with TRIALS_PATH.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(kept, f, ensure_ascii=False, indent=2)
        f.write("\n")

    duration = round(time.monotonic() - started_at, 2)
    fetched_at = (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
    stats = {
        "source": SOURCE_NAME,
        "api_endpoint": API_URL,
        "fetched_at": fetched_at,
        "queries": {
            name: {
                "query": meta["query"],
                "total_count": meta["total_count"],
                "fetched": meta["fetched"],
                "pages": meta["pages"],
                "requests": meta["requests"],
            }
            for name, meta in queries_meta.items()
        },
        "raw_records": raw_records,
        "records_without_nct_id": missing_nct,
        "unique_nct": unique_nct,
        "term_only_records": term_only_records,
        "kept_from_intr": kept_from_intr,
        "kept_term_only": kept_only_term,
        "dropped_irrelevant": dropped,
        "dropped_ratio": dropped_ratio,
        "term_only_without_keyword": len(flagged_no_keyword),
        "flagged_term_only_no_keyword": flagged_no_keyword,
        "final": len(kept),
        "relevance_rule": RELEVANCE_RULE,
        "relevance_keywords": RELEVANCE_KEYWORDS,
        "duration_seconds": duration,
        "output_files": {
            "trials": str(TRIALS_PATH.relative_to(PROJECT_ROOT)).replace("\\", "/"),
            "stats": str(STATS_PATH.relative_to(PROJECT_ROOT)).replace("\\", "/"),
            "raw_dir": str(RAW_DIR.relative_to(PROJECT_ROOT)).replace("\\", "/"),
        },
    }
    with STATS_PATH.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
        f.write("\n")

    log.info("已写出 %s（%d 条）", TRIALS_PATH, len(kept))
    log.info("已写出 %s", STATS_PATH)
    log.info("总耗时 %.2f 秒", duration)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except FetchError as exc:
        log.error("抓取失败：%s", exc)
        sys.exit(1)
    except KeyboardInterrupt:
        log.error("用户中断")
        sys.exit(130)
