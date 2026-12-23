"""Offline extractive answers for the explicitly selected private collection."""
import re

from literature.registry import OWNER
from literature.europe_pmc import ImportProblem
from rag import sql_agent
from rag.router import classify_route


def excerpts(hits, query):
    """Only quote reverified ranges. Even complete context is not semantic approval."""
    details = bool(re.search(r"方法|条件|实验|表格|显著|细节|methods?|conditions?|table|significan", query, re.I))
    claims = []
    for i, hit in enumerate(hits, 1):
        if hit["gaps"]:
            status = "context_missing"
        elif details and hit["layer"] == "L1":
            status = "insufficient_evidence"
        else:
            status = "located"
        claims.append({"ref": f"S{i}", "status": status, "semantic_status": "unreviewed",
                       "generation": hit["generation"], "chunk_id": hit["chunk_id"],
                       "parse_id": hit["parse_id"], "ranges": hit["ranges"]})
    return claims


def answer(query, library, principal, db_path, top_k, use_vector, artifact, layer, route):
    if principal != OWNER:
        raise ImportProblem("Owner access required", status="denied")
    decision = classify_route(query, allow_llm=False)
    route = route or ("hybrid" if decision["route"] == "hybrid" else "rag")
    if route not in ("rag", "hybrid"):
        raise ValueError("Invalid literature route")
    sql = {}
    if route == "hybrid" and sql_agent.match_template(query) is not None:
        sql = sql_agent.answer_sql_question(query, db_path=db_path, log=False, templates_only=True)
    result = library.search(query, principal, k=top_k, use_vector=use_vector, artifact=artifact, layer=layer)
    hits = result.pop("hits")
    claims = excerpts(hits, query)
    sources, lines = [], []
    for hit, claim in zip(hits, claims):
        label = "摘要" if hit["layer"] == "L1" else "正文"
        section = " › ".join(hit["section"]) or label
        ref = claim["ref"]
        sources.append(dict(hit, ref=ref, cited=True, excerpt=hit["text"], evidence_status=claim["status"]))
        lines.append(f"[{ref}] {hit['identifiers'].get('pmcid', '')} · {label} · {section}")
        if claim["status"] == "context_missing":
            lines.append("上下文缺失，不能据此解释数值。缺项为 " + "、".join(hit["gaps"]))
        elif claim["status"] == "insufficient_evidence":
            lines.append("仅有摘要，正文细节证据不足。")
        else:
            lines.append(hit["text"])
    usable = any(c["status"] == "located" for c in claims)
    status = ("located" if usable else "context_missing" if any(h["gaps"] for h in hits)
              else "insufficient_evidence")
    if not hits:
        lines.append("证据不足。未找到可用的原文，请尝试论文中的关键词。")
    if route == "hybrid":
        lines.append("[SQL] " + (sql["answer"] if sql.get("ok") else "没有可用的离线模板结果。"))
    for hit in hits:
        library.check(hit["artifact_id"], "local_read", principal)
    return dict(query=query, route=route, routing=decision, retrieval=result, claims=claims,
                answer="本地原文摘录 · 科研含义待核对\n\n" + "\n\n".join(lines),
                ok=bool(usable or sql.get("ok")), sql_ok=bool(sql.get("ok")), rag_ok=usable,
                sql=sql.get("sql", ""), rows=sql.get("rows", []), columns=sql.get("columns", []),
                sql_answer=sql.get("answer", ""), sources=sources, evidence_status=status,
                generation_id=result.get("generation"), citations=list(range(1, len(hits)+1)),
                used_llm=False, model="", stream_error="", error="", log_id=None)
