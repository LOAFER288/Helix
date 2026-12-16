#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""查询路由：把用户问题分到三条路之一。

- `sql`：能用 SQLite 的结构化表（`pipeline` 管线表、`trials` 试验表）直接回答的
  筛选、统计、清单类问题，例如“已获批的 siRNA 药物有哪些”“哪些试验被终止了”；
- `rag`：需要从文献/说明书里找依据的解释类问题，例如“GalNAc 递送机制是什么”；
- `hybrid`：既需要查表又要文献解释的问题，例如“被终止的 siRNA 试验有哪些，
  可能的原因是什么”。

实现分两层：
1. 规则层（默认、确定性、不花钱）：用人工整理的关键词和实体词判断，返回
   `method="rule"` 或 `"default"`，并把命中的依据写进 `reason`；
2. 大模型兜底层（可选）：只有当规则层无法确定（`method="default"`）且传入了
   `llm` 时才调用，要求模型只输出 JSON `{"route": "rag|sql|hybrid", "reason": "..."}`；
   模型输出非法时回退为 `rag`，不抛错阻断问答。

注意：规则层宁可把拿不准的问题交给 RAG，也不要把纯文献问题误送去查表（查表
查不到会给出空结果，比答不上来更容易误导）。
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

ROUTES = ("rag", "sql", "hybrid")

# 明确的“要查表/要统计”的信号词
_SQL_STRONG = (
    "管线", "在研", "已获批", "获批", "批准上市", "上市药物", "哪些药", "哪些药物", "哪些项目",
    "列出", "名单", "清单", "统计", "数量", "多少个", "多少条", "多少种", "有几", "几个", "几条",
    "分布", "占比", "排名", "汇总", "一共", "总共", "总计", "数据库", "表格", "NCT",
)
# 结构化字段词：配合“哪些/列出/查询/有”等才触发 SQL，避免把“适应症是什么”误判
_SQL_FIELDS = (
    "靶点", "靶基因", "靶标", "靶向", "递送系统", "递送方式", "递送技术", "公司", "药企", "厂商",
    "临床阶段", "最高阶段", "最高临床阶段", "分期", "phase", "状态", "适应症", "获批年份",
    "批准年份", "药物", "药品",
)
_SQL_ASK = ("哪些", "列出", "查询", "查一下", "查下", "有哪些", "有什么", "多少", "统计", "分别", "清单", "列表", "是谁", "是哪")
# 试验相关的结构化信号
_TRIAL_WORDS = ("试验", "临床试验", "clinical trial", "trial")
_TRIAL_STATUS_WORDS = (
    "终止", "撤回", "暂停", "停止", "完成", "已完成", "招募", "招募中", "尚未招募", "活跃",
    "状态", "分期", "几期", "I期", "II期", "III期", "1期", "2期", "3期", "4期", "phase",
)
# 解释/证据类信号
_EXPLAIN_WORDS = (
    "原因", "为什么", "为何", "机制", "原理", "解释", "证据", "文献", "研究进展", "怎么看",
    "意味着", "启示", "如何降低", "如何避免", "怎么解决", "如何解决", "意义", "影响", "风险",
    "特点", "优势", "局限", "策略", "方法", "作用",
)
# 文献/说明书类信号：命中时优先走 RAG
_RAG_WORDS = (
    "机制", "原理", "为什么", "为何", "作用", "意义", "区别", "优缺点", "证据",
    "文献", "综述", "说明书", "定义", "是什么", "特点", "影响", "风险", "安全性", "副作用",
    "不良反应", "警告", "禁忌", "剂量", "用法", "策略", "进展", "趋势", "挑战", "局限",
)

_NCT_RE = re.compile(r"\bNCT\d{8}\b", re.IGNORECASE)
_DRUG_SUFFIX_RE = re.compile(r"[a-z0-9]+(?:siran|rsiran|mab|nib|stat|tid|mide)\b", re.IGNORECASE)


def _has_any(text: str, words: tuple[str, ...]) -> Optional[str]:
    lowered = text.lower()
    for word in words:
        if word.lower() in lowered:
            return word
    return None


def classify_by_rules(query: str) -> dict:
    """只用规则判断路由，返回 {route, reason, method}。

    method 取值：rule（规则明确命中）/ default（规则拿不准，默认 rag）。
    """
    text = (query or "").strip()
    if not text:
        return {"route": "rag", "reason": "问题为空，默认走文献问答", "method": "default"}

    lowered = text.lower()

    # 1) 直接问某药的说明书内容（适应症、警告、用法用量等）：看的是说明书正文，不是表
    if "说明书" in text or "label" in lowered or "prescribing information" in lowered:
        return {"route": "rag", "reason": "问题指向药品说明书正文，走文献/说明书检索", "method": "rule"}

    # 2) 提到 NCT 号：直接按试验号查表
    if _NCT_RE.search(text):
        return {"route": "sql", "reason": "问题包含 NCT 试验编号，直接查 trials 表", "method": "rule"}

    sql_strong = _has_any(text, _SQL_STRONG)
    sql_field = _has_any(text, _SQL_FIELDS)
    sql_ask = _has_any(text, _SQL_ASK)
    trial_word = _has_any(text, _TRIAL_WORDS)
    trial_status = _has_any(text, _TRIAL_STATUS_WORDS)
    explain = _has_any(text, _EXPLAIN_WORDS)
    rag_word = _has_any(text, _RAG_WORDS)

    # 3) 结构化查询信号
    sql_signal = False
    sql_reason = ""
    if sql_strong:
        sql_signal = True
        sql_reason = f"命中查询/统计词“{sql_strong}”"
    elif sql_field and sql_ask:
        sql_signal = True
        sql_reason = f"命中结构化字段“{sql_field}”+ 提问词“{sql_ask}”"
        # 只说“药物/药品有哪些”但没有任何结构化或领域线索时（如“有哪些药能治感冒”），
        # 不当成管线查询，交回文献问答
        if sql_field in ("药物", "药品") and not _has_any(
            text, ("sirna", "小核酸", "galnac", "lnp", "偶联", "递送", "临床", "获批", "批准", "管线", "rna")
        ):
            sql_signal = False
    elif trial_word and trial_status and (sql_ask or "终止" in text or "撤回" in text or "分期" in text):
        sql_signal = True
        sql_reason = f"命中试验表字段“{trial_word}”+“{trial_status}”"
    elif trial_word and _DRUG_SUFFIX_RE.search(text) and (sql_ask or "有" in text):
        sql_signal = True
        sql_reason = "提到具体药物名并询问其临床试验，查 trials 表"
    elif trial_word and sql_ask and not explain and len(text) <= 25:
        sql_signal = True
        sql_reason = f"短问句询问试验清单（“{sql_ask}”），查 trials 表"
    elif _DRUG_SUFFIX_RE.search(text) and sql_field:
        sql_signal = True
        sql_reason = "提到具体药物名并询问其结构化字段"

    if sql_signal:
        # 明确要“原因/机制/证据/如何降低”等解释：SQL 给事实 + 文献给解释
        if explain and explain not in ("作用", "影响", "特点"):
            return {
                "route": "hybrid",
                "reason": f"{sql_reason}，同时要求解释（“{explain}”），先查表再用文献补充",
                "method": "rule",
            }
        return {"route": "sql", "reason": sql_reason, "method": "rule"}

    # 4) 文献/机制类信号
    if rag_word or explain:
        hit = rag_word or explain
        return {"route": "rag", "reason": f"命中解释/文献类词“{hit}”，走文献检索", "method": "rule"}

    # 5) 默认：拿不准就交给 RAG（宁可答“没有依据”，也不要乱查表）
    return {"route": "rag", "reason": "未命中结构化查询关键词，默认走文献问答", "method": "default"}


ROUTER_SYSTEM_PROMPT = """你是查询路由分类器。根据用户问题判断应该用哪种方式回答：
- "sql"：问题能用结构化的药物管线表（药物名、靶基因、适应症、递送系统、公司、最高临床阶段、状态、获批年份、NCT 号）或临床试验表（NCT 号、标题、状态、终止原因、分期、适应症、干预措施、申办方、入组数、起止日期）直接筛选或统计出来；
- "rag"：问题需要从文献摘要或药品说明书中找机制、证据、安全性、用法等解释性内容；
- "hybrid"：既需要查表得到清单/数字，又需要文献解释原因或机制。
只输出一个 JSON 对象，不要输出其他文字，格式：{"route": "sql|rag|hybrid", "reason": "不超过 30 字的中文理由"}。
必须包含 json 字段。"""


def classify_with_llm(query: str, llm: Any) -> dict:
    """调用大模型做路由分类；输出非法时回退 rag。"""
    messages = [
        {"role": "system", "content": ROUTER_SYSTEM_PROMPT},
        {"role": "user", "content": query},
    ]
    result = llm.chat(messages, temperature=0.0, response_format={"type": "json_object"})
    content = (result.get("content") or "").strip()
    try:
        parsed = json.loads(content)
        route = str(parsed.get("route", "")).strip().lower()
        reason = str(parsed.get("reason", "")).strip()
    except Exception:
        route, reason = "", ""
    if route not in ROUTES:
        return {
            "route": "rag",
            "reason": "大模型路由输出无法解析，回退为文献问答",
            "method": "llm_fallback",
        }
    return {"route": route, "reason": reason or "大模型分类", "method": "llm"}


def classify_route(query: str, llm: Any = None, allow_llm: bool = True) -> dict:
    """路由入口：规则优先；规则拿不准且提供了 llm 时再用大模型兜底。"""
    decision = classify_by_rules(query)
    if decision["method"] == "rule" or not allow_llm or llm is None:
        return decision
    try:
        return classify_with_llm(query, llm)
    except Exception as exc:  # 大模型不可用不应阻断：保留规则默认结果并注明原因
        return {
            "route": decision["route"],
            "reason": f"{decision['reason']}（大模型兜底失败：{type(exc).__name__}）",
            "method": "default",
        }
