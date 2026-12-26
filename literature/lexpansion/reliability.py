"""Reliability primitives: rate limiting, backoff, cache, circuit breaker, logs."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import random
import threading
import time
from urllib.parse import urlencode

import requests

from literature.europe_pmc import ImportProblem


TRANSIENT_HTTP = {408, 425, 429, 500, 502, 503, 504}


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class RateLimiter:
    """Thread-safe minimum interval per host."""

    def __init__(self, min_interval=0.15):
        self.min_interval = float(min_interval)
        self._last = {}
        self._lock = threading.Lock()

    def wait(self, host):
        with self._lock:
            now = time.monotonic()
            due = self._last.get(host, 0) + self.min_interval
            if due > now:
                time.sleep(due - now)
                now = due
            self._last[host] = now


class CircuitBreaker:
    """Consecutive transient failures open the circuit; one probe after cooldown."""

    def __init__(self, threshold=40, cooldown=60.0):
        self.threshold = threshold
        self.cooldown = cooldown
        self.failures = 0
        self.opened_at = None
        self.half_open = False
        self.hard_open = False
        self._lock = threading.Lock()

    def allow(self):
        with self._lock:
            if self.hard_open:
                return False, "hard_open"
            if self.opened_at is None:
                return True, ""
            if time.monotonic() - self.opened_at >= self.cooldown:
                self.half_open = True
                return True, "probe"
            return False, "cooldown"

    def success(self, fulltext=False):
        with self._lock:
            if self.opened_at is not None:
                if self.half_open and fulltext:
                    self.opened_at = None
                    self.half_open = False
                    self.failures = 0
            elif fulltext:
                self.failures = 0

    def failure(self):
        with self._lock:
            self.failures += 1
            if self.opened_at is not None and self.half_open:
                self.hard_open = True
                self.half_open = False
            elif self.opened_at is None and self.failures >= self.threshold:
                self.opened_at = time.monotonic()


@dataclass
class Budget:
    max_requests: int = 0
    max_fulltext_requests: int = 0
    max_bytes: int = 0
    max_minutes: float = 0.0
    requests: int = 0
    fulltext_requests: int = 0
    bytes_read: int = 0
    retries: int = 0
    cache_hits: int = 0
    started: float = field(default_factory=time.monotonic)

    def check(self, *, fulltext=False, estimate_bytes=0):
        if self.max_requests and self.requests >= self.max_requests:
            raise ImportProblem("Request budget exhausted", stop=True)
        if fulltext and self.max_fulltext_requests and self.fulltext_requests >= self.max_fulltext_requests:
            raise ImportProblem("Fulltext request budget exhausted", stop=True)
        if self.max_bytes and self.bytes_read + estimate_bytes >= self.max_bytes:
            raise ImportProblem("Byte budget exhausted", stop=True)
        if self.max_minutes and time.monotonic() - self.started >= self.max_minutes * 60:
            raise ImportProblem("Time budget exhausted", stop=True)

    def as_dict(self):
        return {"requests": self.requests, "fulltext_requests": self.fulltext_requests,
                "bytes_read": self.bytes_read, "retries": self.retries,
                "cache_hits": self.cache_hits,
                "elapsed_seconds": round(time.monotonic() - self.started, 2),
                "estimated_api_cost_cny": 0}


class ResponseCache:
    """Disk cache for public metadata responses only (never caches restricted originals)."""

    def __init__(self, root: Path):
        self.root = root / "cache"
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def key(url, params=None):
        raw = url + ("?" + urlencode(sorted((params or {}).items())) if params else "")
        return sha256(raw.encode("utf-8")).hexdigest()

    def get(self, key):
        path = self.root / key
        if path.is_file():
            return path.read_bytes()
        return None

    def put(self, key, data):
        path = self.root / key
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(path)


class JsonlLogger:
    def __init__(self, root: Path, name="pipeline.jsonl"):
        self.root = root / "logs"
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / name
        self._lock = threading.Lock()

    def log(self, event, **fields):
        record = {"ts": utcnow(), "event": event, **fields}
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


class HttpClient:
    """Shared HTTP client with cache, rate limiting, retries, circuit breaker and budget."""

    def __init__(self, root: Path, *, connect_timeout=8.0, read_timeout=60.0,
                 min_interval=0.10, circuit=None, budget=None, logger=None,
                 max_attempts=3, retry_delay=1.0, retry_max_delay=8.0, session=None):
        self.session = session or requests.Session()
        self.timeout = (connect_timeout, read_timeout)
        self.limiter = RateLimiter(min_interval)
        self.circuit = circuit or CircuitBreaker()
        self.budget = budget or Budget()
        self.logger = logger or JsonlLogger(root)
        self.cache = ResponseCache(root)
        self.max_attempts = max_attempts
        self.retry_delay = retry_delay
        self.retry_max_delay = retry_max_delay
        self.max_response = 20 * 1024 * 1024
        self.stop_reason = ""

    def get(self, url, *, params=None, fulltext=False, cacheable=False, max_bytes=None):
        key = self.cache.key(url, params) if cacheable else None
        if key:
            cached = self.cache.get(key)
            if cached is not None:
                self.budget.cache_hits += 1
                return cached
        allowed, state = self.circuit.allow()
        if not allowed:
            self.stop_reason = state
            raise ImportProblem(f"Circuit open ({state})", retryable=True, stop=True)
        limit = max_bytes or self.max_response
        last_error = None
        for attempt in range(1, self.max_attempts + 1):
            self.budget.check(fulltext=fulltext)
            self.limiter.wait(urlsplit_host(url))
            self.budget.requests += 1
            self.budget.fulltext_requests += int(fulltext)
            try:
                with self.session.get(url, params=params, stream=True, timeout=self.timeout) as resp:
                    code = resp.status_code
                    if code == 200:
                        size = resp.headers.get("Content-Length", "")
                        if size.isdigit() and int(size) >= limit:
                            raise ImportProblem("Response exceeds size limit", stop=True)
                        data = bytearray()
                        for chunk in resp.iter_content(chunk_size=64 * 1024):
                            if len(data) + len(chunk) >= limit:
                                raise ImportProblem("Response exceeds size limit", stop=True)
                            data.extend(chunk)
                        raw = bytes(data)
                        self.budget.bytes_read += len(raw)
                        self.circuit.success(fulltext)
                        if key:
                            self.cache.put(key, raw)
                        return raw
                    transient = code in TRANSIENT_HTTP
                    err = ImportProblem(f"HTTP {code}", retryable=transient, stop=code in {401, 403})
                    self.logger.log("http_error", url=url[:160], status=code, fulltext=fulltext,
                                    attempt=attempt)
                    if not transient:
                        self.circuit.failure()
                        raise err
                    last_error = err
            except requests.RequestException as exc:
                last_error = ImportProblem(f"Request error ({type(exc).__name__})", retryable=True)
                self.logger.log("request_error", url=url[:160], kind=type(exc).__name__,
                                fulltext=fulltext, attempt=attempt)
            except ImportProblem as exc:
                if exc.stop:
                    self.circuit.failure()
                    raise
                last_error = exc
            self.circuit.failure()
            allowed, state = self.circuit.allow()
            if not allowed:
                self.stop_reason = state
                raise ImportProblem(f"Circuit open ({state})", retryable=True, stop=True)
            if attempt < self.max_attempts:
                self.budget.retries += 1
                delay = min(self.retry_max_delay, self.retry_delay * (2 ** (attempt - 1)))
                time.sleep(delay * (0.8 + 0.4 * random.random()))
        raise last_error or ImportProblem("Request failed")


def urlsplit_host(url):
    from urllib.parse import urlsplit
    return urlsplit(url).netloc
