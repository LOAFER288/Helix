#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite 数据访问层：连接、建表、运行日志写入与表清单自检。

职责：
1. `connect()`：统一连接入口。
   - 读写连接：`timeout=5`，开启 `PRAGMA journal_mode=WAL`、`busy_timeout=5000`
     与外键约束；父目录不存在时自动创建。
   - 只读连接：使用 `file:<绝对路径>?mode=ro`（`uri=True`），不会创建不存在的
     文件，任何写操作都会直接抛 `sqlite3.OperationalError`；供 NL→SQL 工具使用。
   - 两种连接的 `row_factory` 均为 `sqlite3.Row`。
2. `init_database()`：幂等创建 8 张表（trials、pipeline、documents、chunks_fts、
   chat_logs、tool_logs、feedback、ingest_log）与 4 个索引并提交。
   若运行环境的 SQLite 未启用 FTS5，抛带说明的 `RuntimeError`。
3. 日志写入辅助：`save_log()`、`save_tool_log()`、`save_feedback()`、
   `record_ingest()`。均为短连接写入、提交后关闭，返回新行 id；异常向上抛，
   由调用方决定是否吞掉（例如日志写入失败不应阻断回答返回）。
4. `list_tables()`：返回业务表名清单（已过滤 sqlite 内部表与 FTS5 影子表）。

默认数据库路径：环境变量 `SIRNA_DB_PATH`；未设置（或为空串）时使用仓库根
目录（`database.py` 所在目录）下的 `system_logs.db`。
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Optional, Union

PathLike = Union[str, os.PathLike]

REPO_ROOT = Path(__file__).resolve().parent
DB_FILENAME = "system_logs.db"
DB_ENV_VAR = "SIRNA_DB_PATH"

# ---------------------------------------------------------------------------
# 表结构（字段、类型、约束与课程项目技术方案一致）
# ---------------------------------------------------------------------------

_CORE_TABLE_DDL = (
    """
    CREATE TABLE IF NOT EXISTS trials(
        nct_id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        status TEXT,
        why_stopped TEXT,
        phase TEXT,
        conditions TEXT,
        interventions TEXT,
        sponsor TEXT,
        enrollment INTEGER,
        start_date TEXT,
        completion_date TEXT,
        url TEXT,
        summary TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pipeline(
        drug_name TEXT PRIMARY KEY,
        target_gene TEXT,
        indications TEXT,
        delivery_system TEXT,
        company TEXT,
        highest_phase TEXT,
        status TEXT,
        approved_year INTEGER,
        nct_ids TEXT,
        source_url TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS documents(
        doc_id TEXT PRIMARY KEY,
        title TEXT,
        source_type TEXT,
        year INTEGER,
        pmid TEXT,
        doi TEXT,
        url TEXT,
        license TEXT,
        content_hash TEXT,
        ingested_at TEXT
    )
    """,
)

_FTS5_DDL = """
    CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
        doc_id UNINDEXED,
        chunk_id UNINDEXED,
        text,
        tokenize='porter unicode61'
    )
"""

_LOG_TABLE_DDL = (
    """
    CREATE TABLE IF NOT EXISTS chat_logs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT DEFAULT (datetime('now')),
        session_id TEXT,
        user_query TEXT,
        route TEXT,
        retrieved_context TEXT,
        sources TEXT,
        bot_response TEXT,
        latency_ms INTEGER
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tool_logs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        log_id INTEGER,
        nl_query TEXT,
        sql_text TEXT,
        sql_ok INTEGER,
        row_count INTEGER,
        error TEXT,
        ts TEXT DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS feedback(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        log_id INTEGER,
        rating TEXT,
        comment TEXT,
        ts TEXT DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ingest_log(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id TEXT,
        doc_id TEXT,
        content_hash TEXT,
        action TEXT,
        chunks INTEGER,
        ts TEXT DEFAULT (datetime('now'))
    )
    """,
)

_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_trials_status ON trials(status)",
    "CREATE INDEX IF NOT EXISTS idx_trials_phase ON trials(phase)",
    "CREATE INDEX IF NOT EXISTS idx_pipeline_target ON pipeline(target_gene)",
    "CREATE INDEX IF NOT EXISTS idx_chat_logs_ts ON chat_logs(ts)",
)

# ---------------------------------------------------------------------------
# 路径解析与连接
# ---------------------------------------------------------------------------


def default_db_path() -> str:
    """返回默认数据库路径：优先环境变量 SIRNA_DB_PATH，否则仓库根目录 system_logs.db。"""
    env_path = os.environ.get(DB_ENV_VAR)
    if env_path:
        return env_path
    return str(REPO_ROOT / DB_FILENAME)


def resolve_db_path(path: Optional[PathLike] = None) -> str:
    """把数据库路径解析为绝对路径；path 为 None 或空串时使用默认路径。

    `:memory:` 原样返回（仅供读写连接使用）。
    """
    raw = os.fspath(path) if path is not None else ""
    if raw == "":
        raw = default_db_path()
    if raw == ":memory:":
        return raw
    return str(Path(raw).expanduser().resolve())


def _readonly_uri(db_path: str) -> str:
    """构造只读 URI；`Path.as_uri()` 会把中文、空格等字符做百分号编码。"""
    return Path(db_path).as_uri() + "?mode=ro"


def connect(path: Optional[PathLike] = None, readonly: bool = False) -> sqlite3.Connection:
    """创建 SQLite 连接（短连接，调用方负责关闭）。

    参数：
        path: 数据库文件路径；None 或空串时使用默认路径。
        readonly: True 时使用 `file:<绝对路径>?mode=ro` 只读 URI（`uri=True`），
            不会创建不存在的文件，写操作抛 `sqlite3.OperationalError`。

    读写连接执行 `PRAGMA journal_mode=WAL`、`PRAGMA busy_timeout=5000`、
    `PRAGMA foreign_keys=ON`，`timeout=5`；只读连接不切 WAL（避免触发写库），
    只设置连接级的 busy_timeout 与外键开关。
    两种连接的 `row_factory` 均为 `sqlite3.Row`。
    """
    db_path = resolve_db_path(path)

    if readonly:
        if db_path == ":memory:":
            raise ValueError("只读连接不支持 :memory: 内存数据库")
        conn = sqlite3.connect(_readonly_uri(db_path), timeout=5, uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    if db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL").fetchone()
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


# ---------------------------------------------------------------------------
# 建表
# ---------------------------------------------------------------------------


def init_database(path: Optional[PathLike] = None) -> None:
    """幂等创建 8 张表与 4 个索引，提交后返回 None，并打印初始化成功。

    表：trials、pipeline、documents、chunks_fts（FTS5 虚表）、chat_logs、
    tool_logs、feedback、ingest_log。
    若运行环境的 SQLite 未启用 FTS5，回滚并抛带说明的 RuntimeError。
    """
    db_path = resolve_db_path(path)
    conn = connect(path)
    try:
        for ddl in _CORE_TABLE_DDL:
            conn.execute(ddl)
        try:
            conn.execute(_FTS5_DDL)
        except sqlite3.OperationalError as exc:
            conn.rollback()
            raise RuntimeError(
                "当前运行环境的 SQLite 未启用 FTS5，无法创建 chunks_fts 全文索引表。"
                "请确认 SQLite 编译时开启了 FTS5（-DSQLITE_ENABLE_FTS5）。"
                f"原始错误：{exc}"
            ) from exc
        for ddl in _LOG_TABLE_DDL:
            conn.execute(ddl)
        for ddl in _INDEX_DDL:
            conn.execute(ddl)
        conn.commit()
    finally:
        conn.close()
    print(f"数据库初始化成功：{db_path}")
    return None


def list_tables(path: Optional[PathLike] = None) -> list[str]:
    """返回数据库中的业务表名列表（按名称排序，共 8 张）。

    通过只读连接查询 `sqlite_master`，并过滤 SQLite 内部表（`sqlite_%`，例如
    `sqlite_sequence`）与 FTS5 影子表（`chunks_fts_%`）。数据库文件不存在时
    抛 `sqlite3.OperationalError`，不会创建空文件。
    """
    conn = connect(path, readonly=True)
    try:
        rows = conn.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type = 'table'
              AND name NOT LIKE 'sqlite_%'
              AND name NOT LIKE 'chunks_fts_%'
            ORDER BY name
            """
        ).fetchall()
        return [row["name"] for row in rows]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 运行日志写入辅助（短连接：连接 → 执行 → 提交 → 关闭；异常向上抛）
# ---------------------------------------------------------------------------


def save_log(
    user_query: str,
    retrieved_context: str = "",
    bot_response: str = "",
    session_id: str = "",
    route: str = "",
    sources: str = "",
    latency_ms: Optional[int] = None,
    path: Optional[PathLike] = None,
) -> int:
    """写入 chat_logs 并返回新行 id。

    前三个位置参数与实验指导手册的 `save_log(user_query, retrieved_context,
    bot_response)` 调用方式兼容；session_id、route、sources、latency_ms 为
    本项目扩展列，可按关键字传入。ts 使用表默认值 `datetime('now')`。
    """
    conn = connect(path)
    try:
        cur = conn.execute(
            """
            INSERT INTO chat_logs(
                session_id, user_query, route, retrieved_context, sources,
                bot_response, latency_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, user_query, route, retrieved_context, sources, bot_response, latency_ms),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def save_tool_log(
    log_id: int,
    nl_query: str,
    sql_text: str,
    sql_ok: Union[bool, int],
    row_count: int,
    error: str = "",
    path: Optional[PathLike] = None,
) -> int:
    """写入 tool_logs（NL→SQL 审计）并返回新行 id；sql_ok 传 bool 或 0/1。"""
    conn = connect(path)
    try:
        cur = conn.execute(
            """
            INSERT INTO tool_logs(log_id, nl_query, sql_text, sql_ok, row_count, error)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (log_id, nl_query, sql_text, sql_ok, row_count, error),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def save_feedback(
    log_id: int,
    rating: str,
    comment: str = "",
    path: Optional[PathLike] = None,
) -> int:
    """写入 feedback（赞踩与文字反馈）并返回新行 id。"""
    conn = connect(path)
    try:
        cur = conn.execute(
            "INSERT INTO feedback(log_id, rating, comment) VALUES (?, ?, ?)",
            (log_id, rating, comment),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def record_ingest(
    batch_id: str,
    doc_id: str,
    content_hash: str,
    action: str,
    chunks: int,
    path: Optional[PathLike] = None,
) -> int:
    """写入 ingest_log（入库批次记录）并返回新行 id。"""
    conn = connect(path)
    try:
        cur = conn.execute(
            """
            INSERT INTO ingest_log(batch_id, doc_id, content_hash, action, chunks)
            VALUES (?, ?, ?, ?, ?)
            """,
            (batch_id, doc_id, content_hash, action, chunks),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()
