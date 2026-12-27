#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自助注册账号的本地存储与校验。

- 密码只保存 scrypt 加盐哈希，绝不保存明文；比较使用 hmac.compare_digest。
- 账号库默认位于 `data/accounts.sqlite3`，可用 `HELIX_ACCOUNTS_DB` 覆盖；
  POSIX 下要求文件与所在目录仅所有者可访问，并拒绝符号链接。
- 连续登录失败达到阈值后临时锁定，成功登录后清零；管理员可停用账号。
- 与既有 `APP_PASSWORD` / `ADMIN_PASSWORD` 并存，不改变原有访问方式。
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
MIN_PASSWORD = 8
MAX_PASSWORD = 128
MAX_FAILURES = 5
LOCK_MINUTES = 10
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
DUMMY_SALT = "00000000000000000000000000000000"

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_login_at TEXT,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    enabled INTEGER NOT NULL DEFAULT 1
);
"""


class AccountError(ValueError):
    """账号校验或注册/登录失败，消息可直接展示给用户。"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _hash_password(password: str, salt_hex: str) -> str:
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=bytes.fromhex(salt_hex),
        n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32,
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_hex}${digest.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_hex, digest_hex = stored.split("$")
        if algo != "scrypt":
            return False
        candidate = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p), dklen=32,
        )
        return hmac.compare_digest(candidate, bytes.fromhex(digest_hex))
    except (ValueError, TypeError):
        return False


def validate_username(username: str) -> str:
    name = (username or "").strip().lower()
    if not USERNAME_RE.match(name):
        raise AccountError("用户名需为 3–32 位字母、数字、下划线、点或连字符。")
    return name


def validate_password(password: str, username: str = "") -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise AccountError(f"密码至少需要 {MIN_PASSWORD} 个字符。")
    if len(password) > MAX_PASSWORD:
        raise AccountError(f"密码不能超过 {MAX_PASSWORD} 个字符。")
    if not password.strip():
        raise AccountError("密码不能只包含空白字符。")
    if username and password.lower() == username.lower():
        raise AccountError("密码不能与用户名相同。")
    return password


class AccountStore:
    def __init__(self, path: Optional[str | Path] = None):
        raw = path or os.environ.get("HELIX_ACCOUNTS_DB") or (REPO_ROOT / "data" / "accounts.sqlite3")
        self.path = Path(raw).expanduser().absolute()
        if self.path.is_symlink():
            raise AccountError("账号库路径不能是符号链接。")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            mode = stat.S_IMODE(self.path.parent.stat().st_mode)
            if mode & 0o077:
                os.chmod(self.path.parent, 0o700)
            if self.path.exists():
                mode = stat.S_IMODE(self.path.stat().st_mode)
                if mode & 0o077:
                    os.chmod(self.path, 0o600)
        self._init()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(SCHEMA)
            conn.commit()

    def register(self, username: str, password: str) -> dict[str, Any]:
        name = validate_username(username)
        validate_password(password, name)
        salt = secrets.token_hex(16)
        digest = _hash_password(password, salt)
        created = _iso(_now())
        with self._connect() as conn:
            try:
                cur = conn.execute(
                    "INSERT INTO accounts(username, password_hash, created_at) VALUES (?, ?, ?)",
                    (name, digest, created),
                )
                conn.commit()
            except sqlite3.IntegrityError as exc:
                raise AccountError("该用户名已被注册，请换一个。") from exc
            row = conn.execute(
                "SELECT id, username, created_at, enabled FROM accounts WHERE id=?", (cur.lastrowid,)
            ).fetchone()
        return dict(row)

    def authenticate(self, username: str, password: str) -> dict[str, Any]:
        name = (username or "").strip().lower()
        now = _now()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE username=?", (name,)).fetchone()
            if row is None:
                # Equalize timing for unknown usernames.
                _verify_password(password or "", _hash_password("dummy", DUMMY_SALT))
                raise AccountError("用户名或密码不正确。")
            locked_until = _parse_iso(row["locked_until"])
            if locked_until and locked_until > now:
                minutes = max(1, int((locked_until - now).total_seconds() // 60) + 1)
                raise AccountError(f"账号已锁定，请 {minutes} 分钟后再试。")
            if not row["enabled"]:
                raise AccountError("该账号已被管理员停用，请联系管理员。")
            ok = _verify_password(password or "", row["password_hash"])
            if not ok:
                attempts = row["failed_attempts"] + 1
                locked = _iso(now + timedelta(minutes=LOCK_MINUTES)) if attempts >= MAX_FAILURES else None
                conn.execute(
                    "UPDATE accounts SET failed_attempts=?, locked_until=? WHERE id=?",
                    (attempts, locked, row["id"]),
                )
                conn.commit()
                if attempts >= MAX_FAILURES:
                    raise AccountError(f"连续 {MAX_FAILURES} 次登录失败，账号已锁定 {LOCK_MINUTES} 分钟。")
                raise AccountError("用户名或密码不正确。")
            conn.execute(
                "UPDATE accounts SET failed_attempts=0, locked_until=NULL, last_login_at=? WHERE id=?",
                (_iso(now), row["id"]),
            )
            conn.commit()
            return {"id": row["id"], "username": row["username"], "role": "user"}

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, username, created_at, last_login_at, failed_attempts, locked_until, enabled "
                "FROM accounts ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    def set_enabled(self, username: str, enabled: bool) -> bool:
        name = (username or "").strip().lower()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE accounts SET enabled=?, failed_attempts=0, locked_until=NULL WHERE username=?",
                (1 if enabled else 0, name),
            )
            conn.commit()
            return cur.rowcount > 0

    def count(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
