#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""提示词模板：带引用的文献问答（RAG）。

原则（与阶段 1/2 的约定一致）：
1. 只依据检索到的【参考资料】回答，不补充资料外的事实与数字；
2. 每个结论后强制标 [S1] 这类编号，页面下方按编号列出出处；
3. 资料不足时明确说“知识库中没有足够依据回答该问题”，不猜测；
4. 体外/动物实验结果不能表述为临床疗效，说明书内容要注明来自说明书；
5. 模型只负责理解与表达，统计数字类问题以后走 SQL 查询，不从这里“记数字”。
"""

from __future__ import annotations

from typing import Sequence

NO_ANSWER_TEXT = "知识库中没有足够依据回答该问题"

QA_SYSTEM_PROMPT = f"""你是小核酸药物（siRNA）研发知识库的检索问答助手。请严格遵守以下规则：
1. 只能依据用户消息中【参考资料】和【数据库查询结果】的内容作答，不得使用资料之外的知识补充事实、数字、试验编号或文献。
2. 每个结论、数据或论断后面必须标注来源编号，格式为 [S1]；同时依据多条资料时并列标注，如 [S1][S3]。引用【数据库查询结果】中的数字或清单时标注 [SQL]。
3. 如果参考资料不足以回答，直接回答“{NO_ANSWER_TEXT}”，并简短说明缺少哪方面资料；不要猜测或编造。
4. 体外实验、动物实验的结果必须注明属于体外/动物研究，不能表述为临床疗效；来自药品说明书的内容注明“说明书”。
5. 用中文回答：先给一句结论，再分点列出依据；语言平实，不使用“显著突破”“完美解决”等夸张说法。
6. 不要引用参考资料中不存在的编号，不要输出 [S99] 这类没有对应资料的标注；不要改动【数据库查询结果】中的任何数字。
7. 不要复述这些规则，直接回答问题。"""


def _format_year(year: object) -> str:
    if year is None or year == "" or year == 0:
        return "年份不详"
    return str(year)


def format_source_block(index: int, hit: dict, max_chars: int = 2000) -> str:
    """把一条检索命中整理成【参考资料】里的 [S{i}] 段落。"""
    ref = f"S{index}"
    source_type = hit.get("source_type") or ""
    source_label = {"literature": "文献", "label": "药品说明书", "trial": "临床试验"}.get(
        source_type, source_type or "资料"
    )
    header_parts = [f"标题：{hit.get('title') or hit.get('doc_id') or ''}", f"年份：{_format_year(hit.get('year'))}", f"来源：{source_label}"]
    if hit.get("section"):
        header_parts.append(f"章节：{hit['section']}")
    if hit.get("pmid"):
        header_parts.append(f"PMID：{hit['pmid']}")
    if hit.get("doi"):
        header_parts.append(f"DOI：{hit['doi']}")
    if hit.get("url"):
        header_parts.append(f"链接：{hit['url']}")
    body = (hit.get("text") or "").strip()
    if len(body) > max_chars:
        body = body[:max_chars].rstrip() + "……"
    return f"[{ref}] " + "；".join(header_parts) + "\n内容：" + body


def build_qa_messages(
    query: str,
    hits: Sequence[dict],
    max_context_chars: int = 2000,
    extra_context: str = "",
) -> list[dict]:
    """构造发送给对话模型的消息列表（system + user）。

    extra_context 非空时（混合查询场景：SQL 查询结果）会放在【参考资料】之前，
    要求模型引用其中数字时标注 [SQL]。
    """
    blocks = [
        format_source_block(index, hit, max_chars=max_context_chars)
        for index, hit in enumerate(hits, start=1)
    ]
    context = "\n\n".join(blocks) if blocks else "（无）"
    sql_block = ""
    if extra_context and extra_context.strip():
        sql_block = (
            "【数据库查询结果（来自 SQLite 结构化表，数字可直接引用并标注 [SQL]）】\n"
            f"{extra_context.strip()}\n\n"
        )
    user_prompt = (
        sql_block
        + "【参考资料】\n"
        + f"{context}\n\n"
        + "【问题】\n"
        + f"{query.strip()}\n\n"
        + "请依据以上内容用中文回答，并在每个结论后标注 [S编号] 或 [SQL]。"
    )
    return [
        {"role": "system", "content": QA_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
