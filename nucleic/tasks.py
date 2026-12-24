"""B14：轻量任务执行机制（单机 SQLite 持久状态，无分布式队列）。

支持任务 ID、输入哈希、配置版本、步骤检查点、失败恢复、重复执行保护、
中断、有限重试、资源限制与运行日志。为后续 Agent Harness 保留工具接口。
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Callable

from nucleic.db import connect, insert_row, json_dump, sha256_bytes, utc_now
from nucleic.extraction import extract_patent, persist_candidates
from nucleic.profiles import make_profile, validate_profile
from nucleic.store import Store


class TaskCancelled(Exception):
    pass


class TaskLimitExceeded(Exception):
    pass


def compute_input_hash(paths: list[str | Path]) -> str:
    h = hashlib.sha256()
    for p in paths:
        data = Path(p).read_bytes()
        h.update(sha256_bytes(data).encode("ascii"))
        h.update(Path(p).name.encode("utf-8"))
    return h.hexdigest()


class TaskRunner:
    """按顺序执行步骤，每步完成写检查点；重跑复用已完成步骤。"""

    def __init__(self, store: Store, task_id: str):
        self.store = store
        self.task_id = task_id
        self._log_buffer: list[str] = []
        with connect(store.path) as conn:
            row = conn.execute("SELECT * FROM extraction_task WHERE task_id=?", (task_id,)).fetchone()
            if not row:
                raise KeyError(f"task not found: {task_id}")
            self.row = dict(row)

    def log(self, step: str, message: str, level: str = "INFO") -> None:
        self._log_buffer.append(f"[{level}] {step}: {message}")
        with connect(self.store.path) as conn:
            insert_row(conn, "task_log", {
                "task_id": self.row["id"], "step": step, "level": level,
                "message": message, "created_at": utc_now(),
            })

    def is_cancelled(self) -> bool:
        with connect(self.store.path) as conn:
            row = conn.execute("SELECT status FROM extraction_task WHERE task_id=?", (self.task_id,)).fetchone()
            return bool(row and row["status"] == "cancelled")

    def cancel(self, reason: str = "owner requested cancel") -> None:
        with connect(self.store.path) as conn:
            conn.execute("UPDATE extraction_task SET status='cancelled', error=?, updated_at=? WHERE task_id=?",
                         (reason, utc_now(), self.task_id))

    def step_status(self, name: str) -> str | None:
        with connect(self.store.path) as conn:
            row = conn.execute("SELECT status FROM task_step WHERE task_id=? AND step_name=?",
                               (self.row["id"], name)).fetchone()
            return row["status"] if row else None

    def checkpoint(self, name: str, status: str, data: dict[str, Any] | None = None) -> None:
        with connect(self.store.path) as conn:
            row = conn.execute("SELECT id FROM task_step WHERE task_id=? AND step_name=?",
                               (self.row["id"], name)).fetchone()
            now = utc_now()
            if row:
                conn.execute("UPDATE task_step SET status=?, checkpoint_json=?, finished_at=? WHERE id=?",
                             (status, json_dump(data or {}), now, row["id"]))
            else:
                insert_row(conn, "task_step", {
                    "task_id": self.row["id"], "step_name": name, "status": status,
                    "checkpoint_json": json_dump(data or {}), "started_at": now, "finished_at": now,
                })
            conn.execute("UPDATE extraction_task SET progress_json=?, checkpoint_json=?, updated_at=? WHERE task_id=?",
                         (json_dump({"last_step": name, "status": status}),
                          json_dump({name: data or {}}), now, self.task_id))

    def run(self, work: Callable[["TaskRunner"], dict[str, Any]]) -> dict[str, Any]:
        """有界重试执行；检查点复用已完成的步骤输出。"""
        limits = json.loads(self.row["limits_json"] or "{}")
        max_attempts = int(limits.get("max_attempts", self.row["max_attempts"]))
        timeout = float(limits.get("timeout_seconds", 600))
        started = time.monotonic()
        last_error: str | None = None
        for attempt in range(1, max_attempts + 1):
            if self.is_cancelled():
                raise TaskCancelled("task cancelled before attempt")
            with connect(self.store.path) as conn:
                conn.execute("UPDATE extraction_task SET status='running', attempts=?, updated_at=? WHERE task_id=?",
                             (attempt, utc_now(), self.task_id))
            try:
                output = work(self)
                if time.monotonic() - started > timeout:
                    raise TaskLimitExceeded(f"timeout {timeout}s exceeded")
                with connect(self.store.path) as conn:
                    conn.execute("UPDATE extraction_task SET status='succeeded', error=NULL, updated_at=? WHERE task_id=?",
                                 (utc_now(), self.task_id))
                self.log("finish", "task succeeded")
                return output
            except TaskCancelled:
                raise
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                self.log("attempt", last_error, level="ERROR")
                if attempt >= max_attempts:
                    with connect(self.store.path) as conn:
                        conn.execute("UPDATE extraction_task SET status='failed', error=?, updated_at=? WHERE task_id=?",
                                     (last_error, utc_now(), self.task_id))
                    raise
        raise RuntimeError(last_error or "task failed")


def create_task(
    store: Store,
    *,
    task_id: str,
    profile_key: str,
    profile_overrides: dict[str, Any] | None = None,
    input_paths: list[str | Path],
    limits: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """建立任务；相同输入哈希+配置哈希返回已有任务（重复执行保护）。"""
    profile = make_profile(profile_key, overrides=profile_overrides)
    validate_profile(profile)
    ihash = compute_input_hash(input_paths)
    idem = hashlib.sha256(f"{profile['config_sha256']}|{ihash}".encode("utf-8")).hexdigest()
    with connect(store.path) as conn:
        existing = conn.execute("SELECT * FROM extraction_task WHERE idempotency_key=?", (idem,)).fetchone()
        if existing:
            return {"created": False, "task": dict(existing), "profile": profile}
        now = utc_now()
        insert_row(conn, "extraction_task", {
            "task_id": task_id, "profile_key": profile_key,
            "profile_version": profile["version"], "input_hash": ihash,
            "idempotency_key": idem, "status": "queued", "stage": "created",
            "attempts": 0, "max_attempts": int((limits or {}).get("max_attempts", 2)),
            "limits_json": json_dump(limits or {"max_attempts": 2, "timeout_seconds": 600,
                                                "max_pages": 500, "max_text_chars": 4_000_000}),
            "created_at": now, "updated_at": now,
        })
        row = conn.execute("SELECT * FROM extraction_task WHERE task_id=?", (task_id,)).fetchone()
        return {"created": True, "task": dict(row), "profile": profile}


def run_patent_extraction_task(store: Store, task_id: str, *, pdf_path: str | Path,
                               publisher_html_path: str | Path | None = None,
                               sequence_listing_path: str | Path | None = None,
                               st26_path: str | Path | None = None,
                               ocr_adapter: Callable | None = None) -> dict[str, Any]:
    """标准专利提取任务：inspect → extract → persist → qc_summary，带检查点。"""
    runner = TaskRunner(store, task_id)
    profile = make_profile(runner.row["profile_key"])
    limits = json.loads(runner.row["limits_json"] or "{}")

    def work(r: TaskRunner) -> dict[str, Any]:
        if r.step_status("inspect") != "done":
            if r.is_cancelled():
                raise TaskCancelled()
            r.log("inspect", f"starting {pdf_path}")
            from nucleic.documents import inspect_pdf
            info = inspect_pdf(pdf_path)
            if info["page_count"] > int(limits.get("max_pages", 500)):
                raise TaskLimitExceeded("page limit exceeded")
            if info["document_type"] == "scanned" and not ocr_adapter:
                r.log("inspect", "scanned PDF without local OCR: marking low confidence", level="WARN")
            r.checkpoint("inspect", "done", {"document_type": info["document_type"],
                                             "page_count": info["page_count"]})
        if r.step_status("extract") != "done":
            if r.is_cancelled():
                raise TaskCancelled()
            bundle = extract_patent(
                store, pdf_path=pdf_path, profile=profile,
                publisher_html_path=publisher_html_path,
                sequence_listing_path=sequence_listing_path,
                st26_path=st26_path, ocr_adapter=ocr_adapter,
            )
            r.checkpoint("extract", "done", {
                "sequences": len(bundle["sequences"]),
                "measurements": len(bundle["measurements"]),
                "relations": len(bundle["relations"]),
            })
        else:
            with connect(store.path) as conn:
                cp = conn.execute("SELECT checkpoint_json FROM task_step WHERE task_id=? AND step_name='extract'",
                                  (r.row["id"],)).fetchone()
                meta = json.loads(cp["checkpoint_json"])
            bundle = {"sequences": [], "measurements": [], "relations": [],
                      "publication_id": None, "evidence_keys": [], "document_inspection": meta}
        if r.step_status("persist") != "done":
            counts = persist_candidates(store, bundle)
            r.checkpoint("persist", "done", counts)
            return {"task_id": task_id, "counts": counts,
                    "sequence_candidates": len(bundle["sequences"]),
                    "measurement_candidates": len(bundle["measurements"])}
        return {"task_id": task_id, "resumed": True}

    return runner.run(work)
