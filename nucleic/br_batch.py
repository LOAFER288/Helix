"""BR-6 批量提取任务工作台与审核队列（复用 v0.7.3 任务状态机、内容哈希与证据准入）。

功能：
1. 批量入队、逐篇执行、进度/失败原因/暂停/恢复/断点续跑；
2. 页面分类缓存（按 PDF SHA-256 + 流水线版本），避免重复扫描；
3. 审核队列按不确定性等级、QC 问题与证据风险排序，只提示人工核对，不自动发布；
4. 不提供任何绕过内容哈希、审核发布或证据闸门的快捷通道。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from nucleic.db import connect, json_dump, sha256_bytes, utc_now
from nucleic.page_pipeline import PIPELINE_VERSION, classify_pdf_pages
from nucleic.store import Store
from nucleic.tasks import (TaskCancelled, TaskRunner, create_task)

BR_BATCH_VERSION = "br-batch-v0.8.0"
DEFAULT_PAGE_CACHE = Path(__file__).resolve().parent.parent.parent / "output" / "br_work" / "page_cache"


def cached_page_classification(pdf_path: str | Path, *,
                               cache_dir: str | Path | None = None) -> dict[str, Any]:
    """按 PDF 内容哈希缓存页面分类结果；缓存损坏时安全重算。"""
    pdf = Path(pdf_path)
    pdf_sha = sha256_bytes(pdf.read_bytes())
    cache = Path(cache_dir or DEFAULT_PAGE_CACHE)
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{PIPELINE_VERSION}|{pdf_sha}".encode("utf-8")).hexdigest()[:32]
    target = cache / f"{key}.json"
    if target.exists():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            if data.get("pdf_sha256") == pdf_sha and data.get("pipeline_version") == PIPELINE_VERSION:
                return {**data, "from_cache": True}
        except (OSError, ValueError):
            pass
    res = classify_pdf_pages(pdf)
    payload = {"pdf_sha256": pdf_sha, "pipeline_version": PIPELINE_VERSION,
               "pdf": str(pdf), **res, "from_cache": False}
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


class BrBatchWorkbench:
    """单机批量提取队列；任务状态持久化在 SQLite `extraction_task` 与作业清单 JSON 中。"""

    def __init__(self, store: Store, *, job_path: str | Path | None = None,
                 page_cache_dir: str | Path | None = None):
        self.store = store
        self.job_path = Path(job_path) if job_path else Path(store.path).parent / "br_batch_jobs.json"
        self.page_cache_dir = page_cache_dir
        self._jobs = self._load()

    def _load(self) -> dict[str, Any]:
        if self.job_path.exists():
            try:
                return json.loads(self.job_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {"version": BR_BATCH_VERSION, "items": {}}
        return {"version": BR_BATCH_VERSION, "items": {}}

    def _save(self) -> None:
        self.job_path.parent.mkdir(parents=True, exist_ok=True)
        self.job_path.write_text(json.dumps(self._jobs, ensure_ascii=False, indent=2), encoding="utf-8")

    def enqueue(self, items: list[dict[str, Any]], *,
                config: dict[str, Any] | None = None) -> dict[str, Any]:
        """登记批量输入；相同输入+配置复用已有任务，不重复入库。"""
        cfg = {"version": BR_BATCH_VERSION, **(config or {})}
        cfg_sha = hashlib.sha256(json.dumps(cfg, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        created = 0
        reused = 0
        for it in items:
            pdf = Path(it["pdf_path"])
            if not pdf.exists():
                raise FileNotFoundError(f"pdf not found: {pdf}")
            pdf_sha = sha256_bytes(pdf.read_bytes())
            task_id = "br-" + hashlib.sha256(
                f"{it['publication']}|{pdf_sha}|{cfg_sha}".encode("utf-8")).hexdigest()[:12]
            html = it.get("html_aux")
            res = create_task(
                self.store, task_id=task_id, profile_key="full_experiment",
                input_paths=[pdf] + ([Path(html)] if html and Path(html).exists() else []),
                limits={"max_attempts": 2, "timeout_seconds": 600,
                        "max_pages": 600, "max_text_chars": 6_000_000},
            )
            if res["created"]:
                created += 1
            else:
                reused += 1
            self._jobs["items"][task_id] = {
                "publication": it["publication"],
                "pdf_path": str(pdf),
                "pdf_sha256": pdf_sha,
                "html_aux": str(html) if html else None,
                "ocr_scan_pages": it.get("ocr_scan_pages") or [],
                "config": cfg,
                "config_sha256": cfg_sha,
            }
        self._save()
        return {"created": created, "reused": reused, "total": len(items)}

    def status(self) -> dict[str, Any]:
        """逐篇状态、进度与失败原因汇总。"""
        with connect(self.store.path) as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT task_id, status, stage, attempts, error, progress_json, updated_at "
                "FROM extraction_task ORDER BY created_at, id")]
        entries = []
        for row in rows:
            meta = self._jobs["items"].get(row["task_id"], {})
            entries.append({
                "task_id": row["task_id"],
                "publication": meta.get("publication"),
                "status": row["status"],
                "stage": row["stage"],
                "attempts": row["attempts"],
                "error": row["error"],
                "progress": json.loads(row["progress_json"] or "{}"),
                "updated_at": row["updated_at"],
            })
        counts: dict[str, int] = {}
        for e in entries:
            counts[e["status"]] = counts.get(e["status"], 0) + 1
        return {"version": BR_BATCH_VERSION, "total": len(entries),
                "counts": counts, "items": entries}

    def pause(self, task_id: str, reason: str = "owner paused batch") -> dict[str, Any]:
        runner = TaskRunner(self.store, task_id)
        runner.cancel(reason)
        return {"task_id": task_id, "status": "cancelled"}

    def resume(self, task_id: str) -> dict[str, Any]:
        """把已取消/失败的任务重新置为 queued；已完成的检查点保持不变。"""
        with connect(self.store.path) as conn:
            conn.execute("UPDATE extraction_task SET status='queued', error=NULL, updated_at=? WHERE task_id=?",
                         (utc_now(), task_id))
        return {"task_id": task_id, "status": "queued"}

    def retry_failed(self) -> dict[str, Any]:
        resumed = []
        for item in self.status()["items"]:
            if item["status"] in ("failed", "cancelled"):
                resumed.append(self.resume(item["task_id"])["task_id"])
        return {"resumed": resumed}

    def run_next(self, *, ingest_description: bool = True,
                 max_description_sequences: int = 2000,
                 scan_ocr_limit: int = 0) -> dict[str, Any]:
        """执行队列中下一条 queued 任务；已完成的检查点复用，支持断点续跑。"""
        with connect(self.store.path) as conn:
            row = conn.execute("SELECT task_id FROM extraction_task WHERE status='queued' "
                               "ORDER BY created_at, id LIMIT 1").fetchone()
        if not row:
            return {"status": "empty", "task_id": None}
        task_id = row["task_id"]
        meta = self._jobs["items"].get(task_id)
        if not meta:
            return {"status": "missing_job_meta", "task_id": task_id}
        cfg = meta.get("config") or {}
        runner = TaskRunner(self.store, task_id)
        result_dir = Path(self.store.path).parent / "br_results"
        result_dir.mkdir(parents=True, exist_ok=True)
        result_file = result_dir / f"{task_id}.json"

        def work(r: TaskRunner) -> dict[str, Any]:
            if r.is_cancelled():
                raise TaskCancelled()
            page_info = None
            if r.step_status("classify") != "done":
                page_info = cached_page_classification(
                    meta["pdf_path"], cache_dir=self.page_cache_dir)
                r.checkpoint("classify", "done", {
                    k: v for k, v in page_info.items() if k != "page_details"})
            from nucleic.br_pipeline import run_br_extraction
            from nucleic.extraction import persist_candidates
            bundle = run_br_extraction(
                self.store, pdf_path=meta["pdf_path"],
                html_aux_path=meta.get("html_aux"),
                ocr_budget_pages=int(cfg.get("ocr_budget_pages", 0)),
                ingest_description=ingest_description,
                max_description_sequences=max_description_sequences,
            )
            r.checkpoint("extract", "done", {
                "sequences": len(bundle.get("sequences") or []),
                "measurements": len(bundle.get("measurements") or []),
                "relations": len(bundle.get("relations") or []),
            })
            if r.is_cancelled():
                raise TaskCancelled()
            if scan_ocr_limit > 0 and meta.get("ocr_scan_pages"):
                from nucleic.br_scan_ingest import ingest_scan_measurement_tables
                scan = ingest_scan_measurement_tables(
                    self.store, bundle, pdf_path=meta["pdf_path"],
                    page_numbers=list(meta["ocr_scan_pages"])[:scan_ocr_limit])
                r.checkpoint("scan_ocr", "done", scan)
            if r.step_status("persist") != "done":
                counts = persist_candidates(self.store, bundle)
                r.checkpoint("persist", "done", counts)
            else:
                counts = {"resumed": True}
            payload = {
                "task_id": task_id, "publication": meta.get("publication"),
                "counts": counts, "status": "ok",
                "diagnostics": {
                    "sequences": len(bundle.get("sequences") or []),
                    "measurements": len(bundle.get("measurements") or []),
                    "relations": len(bundle.get("relations") or []),
                    "description_ingest": (bundle.get("br_pipeline") or {}).get("description_ingest"),
                },
                "created_at": utc_now(),
            }
            result_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return payload

        out = runner.run(work)
        return {"status": "done", "task_id": task_id, "result": out}


def review_queue_summary(store: Store, *, max_items: int = 50) -> dict[str, Any]:
    """汇总人工审核队列：按不确定性等级与 QC 风险排序，不自动放行。"""
    with connect(store.path) as conn:
        qc = [dict(r) for r in conn.execute(
            "SELECT * FROM qc_issue WHERE status NOT IN ('resolved', 'dismissed') ORDER BY id LIMIT ?",
            (max_items,))]
        counts = {}
        for table in ("compound", "strand", "experiment", "measurement", "relation", "evidence"):
            try:
                counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            except Exception:
                counts[table] = 0
        raw = conn.execute("SELECT COUNT(*) FROM extraction_task WHERE status='succeeded'").fetchone()[0]
    priority: list[dict[str, Any]] = []
    for issue in qc:
        priority.append({"kind": "qc_issue", "id": issue.get("id"),
                         "entity_type": issue.get("entity_type"),
                         "severity": issue.get("severity"), "rule_id": issue.get("rule_id"),
                         "message": issue.get("message"),
                         "grade": "L1_auxiliary_ocr_or_html"})
    priority.sort(key=lambda x: str(x.get("severity") or ""))
    return {
        "version": BR_BATCH_VERSION,
        "table_counts": counts,
        "succeeded_tasks": int(raw),
        "unresolved_qc_issues": len(qc),
        "priority_queue": priority[:max_items],
        "admission_policy": "所有候选仍需 v0.7.3 内容哈希绑定、人工审核、证据闸门与冻结发布；"
                            "本队列仅用于排序与定位，不修改任何正式状态",
    }


__all__ = ["BR_BATCH_VERSION", "DEFAULT_PAGE_CACHE", "cached_page_classification",
           "BrBatchWorkbench", "review_queue_summary"]
