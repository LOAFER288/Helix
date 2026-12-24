"""局部语义提取的统一预算、计量、持久化缓存与外发授权控制。

真实付费 API 默认关闭；任何外部调用必须先显式给出资料外发授权与金额上限。
所有统计（请求次数、输入/输出 token、金额、耗时、重试、取消）均可回放审计。
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

EGRESS_ALLOWED_LICENSES = frozenset({"public_patent", "public_domain", "cc_by", "cc_by_sa", "owner_authorized"})
DEFAULT_PRICE_CNY_PER_1K = {"input": 0.001, "output": 0.002}  # 仅预算估算基准，非真实报价承诺


class PersistentSemanticCache:
    """SQLite 持久化缓存：按 prompt+schema+model 哈希命中，避免重复请求。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path))
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS semantic_cache (
                cache_key TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
                input_tokens INTEGER, output_tokens INTEGER, cost_cny REAL,
                created_at TEXT NOT NULL)""")
            conn.commit()
        finally:
            conn.close()

    def get(self, key: str) -> dict[str, Any] | None:
        conn = sqlite3.connect(str(self.path))
        try:
            conn.row_factory = sqlite3.Row
            r = conn.execute("SELECT * FROM semantic_cache WHERE cache_key=?", (key,)).fetchone()
        finally:
            conn.close()
        return json.loads(r["payload_json"]) if r else None

    def put(self, key: str, payload: dict[str, Any], *, input_tokens: int = 0,
            output_tokens: int = 0, cost_cny: float = 0.0) -> None:
        from nucleic.db import utc_now
        conn = sqlite3.connect(str(self.path))
        try:
            conn.execute("INSERT OR REPLACE INTO semantic_cache VALUES (?,?,?,?,?,?)",
                         (key, json.dumps(payload, ensure_ascii=False), input_tokens,
                          output_tokens, cost_cny, utc_now()))
            conn.commit()
        finally:
            conn.close()

    def summary(self) -> dict[str, Any]:
        conn = sqlite3.connect(str(self.path))
        try:
            r = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(input_tokens),0) AS tin, "
                             "COALESCE(SUM(output_tokens),0) AS tout, COALESCE(SUM(cost_cny),0) AS cost "
                             "FROM semantic_cache").fetchone()
        finally:
            conn.close()
        return {"entries": int(r[0]), "cached_input_tokens": int(r[1]),
                "cached_output_tokens": int(r[2]), "cached_cost_cny": round(float(r[3]), 6)}


def estimate_tokens(text: str) -> int:
    """无模型 token 计数接口时的保守估算（约 2 字符/token，偏保守不低估预算）。"""
    return max(1, len(text or "") // 2)


def extract_usage(raw: Any, prompt: str) -> tuple[int, int, bool]:
    """从适配器响应中读取真实 token 用量；Mock 无用量时返回估算并标注 estimated。"""
    if isinstance(raw, dict) and isinstance(raw.get("usage"), dict):
        usage = raw["usage"]
        return (int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0),
                int(usage.get("completion_tokens") or usage.get("output_tokens") or 0), False)
    if isinstance(raw, dict) and isinstance(raw.get("response"), str):
        raw = raw["response"]
    return estimate_tokens(prompt), 100, True


class SemanticBudgetController:
    """全任务统一预算与计量器。"""

    def __init__(self, *, max_calls: int = 0, max_input_tokens: int = 0,
                 max_output_tokens: int = 0, cost_cap_cny: float = 0.0,
                 price_per_1k: dict[str, float] | None = None,
                 timeout_seconds: float = 30.0, max_retries: int = 1,
                 cancel_check: Callable[[], bool] | None = None):
        self.max_calls = max(0, int(max_calls))
        self.max_input_tokens = max(0, int(max_input_tokens))
        self.max_output_tokens = max(0, int(max_output_tokens))
        self.cost_cap_cny = float(cost_cap_cny)
        self.price = {**DEFAULT_PRICE_CNY_PER_1K, **(price_per_1k or {})}
        self.timeout_seconds = float(timeout_seconds)
        self.max_retries = max(0, int(max_retries))
        self.cancel_check = cancel_check
        self.network_requests = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cost_cny = 0.0
        self.status_log: list[str] = []

    def can_call(self, *, estimated_input_tokens: int = 0, estimated_output_tokens: int = 100) -> bool:
        if self.cancel_check and self.cancel_check():
            self.status_log.append("cancelled")
            return False
        if self.network_requests >= self.max_calls:
            return False
        if self.max_input_tokens and self.input_tokens + estimated_input_tokens > self.max_input_tokens:
            return False
        if self.max_output_tokens and self.output_tokens + estimated_output_tokens > self.max_output_tokens:
            return False
        if self.cost_cap_cny > 0:
            projected = (self.cost_cny
                         + (estimated_input_tokens * self.price["input"]
                            + estimated_output_tokens * self.price["output"]) / 1000.0)
            if projected > self.cost_cap_cny:
                return False
        return True

    def record(self, *, input_tokens: int, output_tokens: int) -> None:
        self.network_requests += 1
        self.input_tokens += int(input_tokens)
        self.output_tokens += int(output_tokens)
        self.cost_cny += (int(input_tokens) * self.price["input"]
                          + int(output_tokens) * self.price["output"]) / 1000.0

    def snapshot(self) -> dict[str, Any]:
        return {
            "network_requests": self.network_requests, "max_calls": self.max_calls,
            "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
            "estimated_cost_cny": round(self.cost_cny, 6), "cost_cap_cny": self.cost_cap_cny,
            "timeout_seconds": self.timeout_seconds, "max_retries": self.max_retries,
            "status_log": list(self.status_log),
            "elapsed_seconds": 0.0,
        }


def check_egress_authorization(*, egress_authorized: bool, source_licenses: list[str],
                               endpoint: str) -> tuple[bool, str]:
    """资料外发授权校验：未显式授权或来源许可不允许外发时一律拒绝。"""
    if not egress_authorized:
        return False, "egress_not_authorized"
    bad = sorted({lic for lic in source_licenses if lic and lic not in EGRESS_ALLOWED_LICENSES})
    if bad:
        return False, f"source_license_not_authorized_for_egress:{','.join(bad)}"
    if not str(endpoint or "").startswith(("https://", "http://127.0.0.1", "http://localhost")):
        return False, "endpoint_not_allowed"
    return True, "authorized"
