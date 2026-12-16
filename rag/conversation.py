"""仅用本次会话的短期上下文补全明确的中文追问，不把旧回答当作文献证据。"""

from __future__ import annotations

import re
from typing import Sequence

from rag.sql_agent import KNOWN_DRUGS, extract_target

_PRONOUN = re.compile(r"^(?:那|那么|请问|还有)?[ ，,]*(?:这种药物?|该药物?|这个药物?|该试验|该项目|它(?!们)|其(?!中|他|余))")
_ELLIPSIS = re.compile(r"^(?:那|那么|还有)?[ ，,]*(?:副作用|不良反应|适应[症证]|靶点|作用机制|获批年份|递送方式|安全性|风险|证据)呢[？?。]?$")
_GROUP = re.compile(r"^(?:那|那么)?[ ，,]*(?:其中|它们|这些(?:药物?|管线|项目|试验)?)")
_TOPIC = re.compile(r"(?<![a-z0-9])(?:GalNAc|LNP|siRNA|RNAi|ASO)(?![a-z0-9])|脂质纳米颗粒|小核酸", re.I)
_DRUG_NAMES = {}
for _full in KNOWN_DRUGS:
    _name, _, _alias = _full.partition(" (")
    _DRUG_NAMES[_name.lower()] = _name
    if _alias:
        _DRUG_NAMES[_alias.rstrip(")").lower()] = _name
_DRUG = re.compile(r"(?<![a-z0-9])(?:" + "|".join(map(re.escape, _DRUG_NAMES)) + r")(?![a-z0-9])", re.I)


def _subject(question: str, answer: str) -> str:
    """只提取已知实体。多个候选时不擅自把“它”解释成列表第一项。"""
    ids = set(re.findall(r"NCT\d{8}", question.upper()))
    if ids:
        return ids.pop() if len(ids) == 1 else ""
    for text in (question, answer):
        drugs = {_DRUG_NAMES[m.group().lower()] for m in _DRUG.finditer(text)}
        if drugs:
            return drugs.pop() if len(drugs) == 1 else ""
    topics = list(dict.fromkeys(_TOPIC.findall(question)))
    return extract_target(question) or " ".join(topics)


def needs_subject(query: str) -> bool:
    """上下文不够时，避免将无主语的问题交给检索模型猜测。"""
    return bool((_PRONOUN.match(query) or _ELLIPSIS.fullmatch(query)) and not _DRUG.search(query))


def resolve_followup(query: str, history: Sequence[dict] | None) -> str:
    """最多回看三轮。独立问题立即切换主题，连续代词允许向前寻找最近的明确主语。"""
    if not history:
        return query
    plural = _GROUP.match(query)
    singular = _PRONOUN.match(query)
    if not (plural or singular or _ELLIPSIS.fullmatch(query)):
        return query
    answer = ""
    for msg in reversed(history[-6:]):
        role = msg.get("role")
        content = str(msg.get("content") or "").strip()
        if role == "assistant":
            answer = content if len(content) <= 800 else ""
            continue
        if role != "user" or not content:
            continue
        if len(content) > 200:
            break
        if plural:
            # 继承集合条件，例如“已完成的临床试验有哪些？”→“其中三期的有多少？”
            if not re.search(r"试验|管线|药物|项目", content):
                break
            filters = re.sub(r"列出|请问|有哪些|哪些|有多少[项个种条]?|有几[项个种条]?|[？?。]", "", content)
            return f"{filters.strip()}中，{query[plural.end():].strip()}"
        if _PRONOUN.match(content) or _ELLIPSIS.fullmatch(content):
            continue
        subject = _subject(content, answer)
        if subject:
            tail = query[singular.end():] if singular else re.sub(r"^(?:那么|那|还有)[ ，,]*", "", query)
            return f"{subject} {tail.strip()}"
        break
    return query
