#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一问答入口：路由 → 文献问答 / 结构化查询 / 混合回答。

三条路的输出统一成同一套字段，页面和命令行只调 `answer_query()`：
- route：实际走的路线（"rag" / "sql" / "hybrid"）；
- answer：给用户看的最终回答（含引用编号或 SQL 结果表）；
- sources：文献来源列表（rag / hybrid 有）；
- sql / columns / rows / row_count：结构化查询结果（sql / hybrid 有）；
- ok / error：是否成功与失败原因；
- log_id / tool_log_id：写入 chat_logs / tool_logs 的编号；
- routing：路由判定依据（route、reason、method）。

hybrid 路线：先跑结构化查询得到清单/数字，再把 SQL 摘要作为【数据库查询结果】
交给文献问答，让模型基于文献解释原因或机制，最后把两部分拼在一起；任何一部分
失败都如实说明，不把失败的部分伪装成正常输出。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import database  # noqa: E402
from rag import qa, sql_agent  # noqa: E402
from rag.conversation import needs_subject, resolve_followup  # noqa: E402
from rag.router import classify_route  # noqa: E402


def _base_result(query: str, route: str, routing: dict, started: float) -> dict:
    return {
        "query": query,
        "route": route,
        "routing": routing,
        "ok": False,
        "answer": "",
        "error": "",
        "stream_error": "",
        "sources": [],
        "sql": "",
        "params": [],
        "template": "",
        "columns": [],
        "rows": [],
        "row_count": 0,
        "truncated": False,
        "used_llm": False,
        "model": "",
        "retrieval": {},
        "latency_ms": int((time.time() - started) * 1000),
        "log_id": None,
        "tool_log_id": None,
        "log_error": "",
    }


def _normalize_rag(result: dict, base: dict) -> dict:
    base.update(
        {
            "ok": not result.get("stream_error"),
            "error": result.get("stream_error", ""),
            "stream_error": result.get("stream_error", ""),
            "answer": result.get("answer", ""),
            "sources": result.get("sources", []),
            "used_llm": bool(result.get("used_llm")),
            "model": result.get("model", ""),
            "retrieval": result.get("retrieval", {}),
            "latency_ms": result.get("latency_ms", base["latency_ms"]),
            "log_id": result.get("log_id"),
            "log_error": result.get("log_error", ""),
            "citations": result.get("citations", []),
            "invalid_citations": result.get("invalid_citations", []),
            "uncited_refs": result.get("uncited_refs", []),
        }
    )
    return base


def _normalize_sql(result: dict, base: dict) -> dict:
    base.update(
        {
            "ok": bool(result.get("ok")),
            "answer": result.get("answer", ""),
            "error": result.get("error", ""),
            "sql": result.get("sql", ""),
            "params": result.get("params", []),
            "template": result.get("template", ""),
            "columns": result.get("columns", []),
            "rows": result.get("rows", []),
            "row_count": int(result.get("row_count") or 0),
            "total_count": result.get("total_count"),
            "truncated": bool(result.get("truncated")),
            "used_llm": bool(result.get("used_llm")),
            "model": result.get("model", ""),
            "latency_ms": result.get("latency_ms", base["latency_ms"]),
            "log_id": result.get("log_id"),
            "tool_log_id": result.get("tool_log_id"),
            "log_error": result.get("log_error", ""),
        }
    )
    return base


def _run_hybrid(
    query: str,
    db_path: Optional[str],
    session_id: str,
    llm: Any,
    embedder: Any,
    chroma_dir: Optional[str],
    top_k: int,
    use_vector: bool,
    log: bool,
    min_similarity: Optional[float],
    base: dict,
    on_delta: Callable[[str], None] | None = None,
) -> dict:
    started = time.time()
    sql_result: Optional[dict] = None
    sql_error = ""
    try:
        sql_result = sql_agent.answer_sql_question(query, db_path=db_path, llm=llm, session_id=session_id, log=False)
    except Exception as exc:  # 例如缺 DEEPSEEK_API_KEY 且模板未覆盖
        sql_error = f"{type(exc).__name__}: {exc}"

    if sql_result is not None and sql_result.get("ok"):
        extra_context = sql_result["answer"]
    else:
        detail = sql_error or (sql_result or {}).get("error", "")
        extra_context = f"（结构化查询未成功：{detail}）"

    rag_result: Optional[dict] = None
    rag_error = ""
    try:
        rag_result = qa.answer_question(
            query,
            db_path=db_path,
            session_id=session_id,
            top_k=top_k,
            use_vector=use_vector,
            embedder=embedder,
            chroma_dir=chroma_dir,
            llm=llm,
            log=False,
            min_similarity=min_similarity,
            extra_context=extra_context,
            route="hybrid",
            on_delta=on_delta,
        )
    except Exception as exc:
        rag_error = f"{type(exc).__name__}: {exc}"

    sql_ok = bool(sql_result and sql_result.get("ok"))
    rag_ok = bool(rag_result and rag_result.get("used_llm"))

    parts: list[str] = []
    if rag_ok:
        parts.append(rag_result["answer"])
        if sql_ok:
            parts.append("---\n**结构化查询结果（SQLite）**\n\n" + sql_result["answer"])
        else:
            detail = sql_error or (sql_result or {}).get("error", "")
            parts.append(f"（结构化查询未成功：{detail}）")
    elif rag_result is not None and not rag_result.get("used_llm") and sql_ok:
        # 文献库没有命中：SQL 结果仍然可用，如实说明没有文献依据
        parts.append(sql_result["answer"])
        parts.append("（文献库中没有检索到可用于解释这个问题的资料。）")
    elif sql_ok:
        parts.append(sql_result["answer"])
        parts.append(f"（文献解释未能生成：{rag_error or '未配置大模型或调用失败'}）")
    else:
        detail = sql_error or (sql_result or {}).get("error", "") or rag_error or "未知原因"
        answer = f"这个问题需要先查结构化数据再用文献解释，但两部分都没有成功：{detail}"
        base.update({"ok": False, "error": detail, "answer": answer, "latency_ms": int((time.time() - started) * 1000)})
        return base

    answer = "\n\n".join(parts)
    sources = rag_result.get("sources", []) if rag_result else []
    used_llm = rag_ok or bool(sql_result and sql_result.get("used_llm"))
    latency_ms = int((time.time() - started) * 1000)

    log_id: Optional[int] = None
    tool_log_id: Optional[int] = None
    log_error = ""
    if log:
        try:
            context_payload = {
                "sql": (sql_result or {}).get("sql", ""),
                "sql_ok": sql_ok,
                "sql_row_count": (sql_result or {}).get("row_count", 0),
                "rag_hits": [
                    {"chunk_id": hit.get("chunk_id"), "doc_id": hit.get("doc_id"), "title": hit.get("title")}
                    for hit in (rag_result or {}).get("hits", [])
                ],
            }
            source_payload = {
                "sql": [{"type": "sql_table", "template": (sql_result or {}).get("template", "")}] if sql_result else [],
                "rag": sources,
            }
            log_id = database.save_log(
                base["query"],
                retrieved_context=json.dumps(context_payload, ensure_ascii=False),
                bot_response=answer,
                session_id=session_id,
                route="hybrid",
                sources=json.dumps(source_payload, ensure_ascii=False),
                latency_ms=latency_ms,
                path=db_path,
            )
            if sql_result is not None:
                tool_log_id = database.save_tool_log(
                    log_id,
                    base["query"],
                    sql_result.get("sql", ""),
                    sql_ok,
                    int(sql_result.get("row_count") or 0),
                    "" if sql_ok else (sql_result.get("error") or sql_error),
                    path=db_path,
                )
        except Exception as exc:
            log_error = f"{type(exc).__name__}: {exc}"

    stream_error = (rag_result or {}).get("stream_error", "")
    base.update(
        {
            "ok": bool(sql_ok or (rag_ok and not stream_error)),
            "answer": answer,
            "error": stream_error or ("" if sql_ok or rag_ok else rag_error or sql_error),
            "stream_error": stream_error,
            "sources": sources,
            "sql": (sql_result or {}).get("sql", ""),
            "params": (sql_result or {}).get("params", []),
            "template": (sql_result or {}).get("template", ""),
            "columns": (sql_result or {}).get("columns", []),
            "rows": (sql_result or {}).get("rows", []),
            "row_count": int((sql_result or {}).get("row_count") or 0),
            "total_count": (sql_result or {}).get("total_count"),
            "truncated": bool((sql_result or {}).get("truncated")),
            "used_llm": used_llm,
            "model": (rag_result or {}).get("model", "") or (sql_result or {}).get("model", ""),
            "retrieval": (rag_result or {}).get("retrieval", {}),
            "citations": (rag_result or {}).get("citations", []),
            "invalid_citations": (rag_result or {}).get("invalid_citations", []),
            "uncited_refs": (rag_result or {}).get("uncited_refs", []),
            "latency_ms": latency_ms,
            "log_id": log_id,
            "tool_log_id": tool_log_id,
            "log_error": log_error,
            "sql_ok": sql_ok,
            "rag_ok": rag_ok and not stream_error,
        }
    )
    return base


def answer_query(
    query: str,
    db_path: Optional[str] = None,
    session_id: str = "",
    llm: Any = None,
    embedder: Any = None,
    chroma_dir: Optional[str] = None,
    top_k: int = 5,
    use_vector: bool = True,
    log: bool = True,
    min_similarity: Optional[float] = None,
    allow_llm_router: bool = True,
    history: Sequence[dict] | None = None,
    on_delta: Callable[[str], None] | None = None,
    *,
    library=None,
    principal=None,
    artifact=None,
    layer=None,
    literature_route=None,
) -> dict:
    """统一问答入口，返回统一结构的字典（不抛业务异常，失败写在 ok/error 里）。

    路由判定：规则优先；规则拿不准且传入了 llm 时，允许调用大模型兜底分类。
    llm / embedder 为 None 时由下层按 `.env` 创建（缺密钥时对应路线会失败并如实说明）。
    history 由调用方提供本会话之前的 user/assistant 消息，不从全局日志加载。
    on_delta 仅推送回答正文增量，完成后以结果中的 answer 为准（含 SQL 表或中断提示）。
    """
    started = time.time()
    clean_query = (query or "").strip()
    if not clean_query:
        raise ValueError("问题不能为空")

    # Branch before routing, follow-up resolution, logging and client creation.
    if library is not None:
        from rag.research import answer
        return answer(clean_query, library, principal, db_path, top_k, use_vector,
                      artifact, layer, literature_route)
    if any(x is not None for x in (principal, artifact, layer, literature_route)):
        raise ValueError("Private collection missing")
    resolved = resolve_followup(clean_query, history)
    if history and resolved == clean_query and needs_subject(clean_query):
        reason = "无法从最近对话确定唯一对象"
        base = _base_result(clean_query, "rag", {"route": "rag", "method": "clarify", "reason": reason}, started)
        base.update(ok=True, resolved_query=resolved, answer="请补充你指的是哪种药物、哪项试验或哪个主题，以便查找对应资料。")
        if log:
            try:
                base["log_id"] = database.save_log(
                    clean_query, retrieved_context="[]", bot_response=base["answer"],
                    session_id=session_id, route="rag", sources="[]", latency_ms=base["latency_ms"], path=db_path,
                )
            except Exception as exc:
                base["log_error"] = f"{type(exc).__name__}: {exc}"
        return base
    decision = classify_route(resolved, llm=llm if allow_llm_router else None)
    route = decision["route"]
    base = _base_result(clean_query, route, decision, started)
    base["resolved_query"] = resolved

    if route == "sql":
        try:
            result = sql_agent.answer_sql_question(
                resolved, db_path=db_path, llm=llm, session_id=session_id, log=log,
                original_query=clean_query,
            )
        except Exception as exc:
            base.update(
                {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "answer": f"结构化查询失败：{exc}",
                    "latency_ms": int((time.time() - started) * 1000),
                }
            )
            return base
        return _normalize_sql(result, base)

    if route == "rag":
        try:
            result = qa.answer_question(
                resolved,
                original_query=clean_query,
                on_delta=on_delta,
                db_path=db_path,
                session_id=session_id,
                top_k=top_k,
                use_vector=use_vector,
                embedder=embedder,
                chroma_dir=chroma_dir,
                llm=llm,
                log=log,
                min_similarity=min_similarity,
            )
        except Exception as exc:
            base.update(
                {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "answer": f"文献问答失败：{exc}",
                    "latency_ms": int((time.time() - started) * 1000),
                }
            )
            return base
        return _normalize_rag(result, base)

    return _run_hybrid(
        resolved,
        db_path=db_path,
        session_id=session_id,
        llm=llm,
        embedder=embedder,
        chroma_dir=chroma_dir,
        top_k=top_k,
        use_vector=use_vector,
        log=log,
        min_similarity=min_similarity,
        base=base,
        on_delta=on_delta,
    )
