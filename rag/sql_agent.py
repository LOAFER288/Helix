#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自然语言查库（NL→SQL）：固定模板优先，复杂问题交给 DeepSeek 生成 SQL。

安全与可信边界：
1. **高频问题走固定模板**：已获批药物清单、按靶点/分期/递送系统/公司查管线、
   管线阶段与状态分布、终止/撤回的临床试验、试验分期与状态分布等，直接执行
   人工写好的参数化 SELECT，不依赖大模型，答辩演示稳定、也省钱；
2. **模板没覆盖的问题**才调用 DeepSeek 生成 SQL，并要求只输出单条 SELECT；
3. **三重防护**：sqlglot 解析校验（只允许单条 SELECT、禁止写操作关键字）→
   强制/截断 `LIMIT`（默认 100、最多 200）→ 只读连接 + 执行步数上限（防止
   笛卡尔积之类的慢查询卡死页面）；
4. 数字只来自 SQL 实际返回的行，回答文本由代码按结果拼出，不让大模型“记数字”；
5. 每次查询把 SQL、是否成功、行数、错误写入 `tool_logs`，问答摘要写入
   `chat_logs`（route='sql'），失败如实记录。
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import database  # noqa: E402

DEFAULT_LIMIT = 100
MAX_LIMIT = 200
DEFAULT_MAX_ROWS = 200
DEFAULT_TIMEOUT_OPS = 2_000_000

# ---------------------------------------------------------------------------
# 领域词表（来自 data/pipeline.csv 与试验表实际取值）
# ---------------------------------------------------------------------------

KNOWN_TARGETS = (
    "TGFB1, PTGS2", "TGFB1", "PTGS2", "TMPRSS6", "SERPINA1", "SERPINC1", "SERPINH1",
    "ANGPTL3", "HSD17B13", "PCSK9", "ALAS1", "HAO1", "LDHA", "APOC3", "AGT", "LPA",
    "CFB", "KHK", "APP", "HTT", "HBV", "TRPV1", "ADRB2", "VEGFA", "PKN3", "RRM2",
    "F11", "KLKB1", "TTR", "C5",
)

KNOWN_DRUGS = (
    "Patisiran", "Givosiran", "Lumasiran", "Inclisiran", "Vutrisiran", "Nedosiran",
    "Fitusiran", "Plozasiran", "Zilebesiran", "Olpasiran", "Lepodisiran",
    "Zerlasiran (SLN360)", "Solbinsiran (LY3561774)", "Zodasiran (ARO-ANG3)",
    "Fazirsiran (TAK-999)", "Belcesiran (DCR-A1AT)", "Cemdisiran", "ALN-CFB", "ALN-HSD",
    "ALN-KHK", "Nucresiran (ALN-TTRSC04)", "Mivelsiran (ALN-APP)", "ALN-HTT02",
    "Elebsiran (VIR-2218)", "Xalnesiran (RG6346)", "DCR-HBVS", "ARC-520", "STP705",
    "STP707", "Tivanisiran (SYL1001)", "Bamosiran (SYL040012)", "Bevasiranib (Cand5)",
    "Atu027", "CALAA-01", "BMS-986263 (ND-L02-s0201)", "SLN124", "SRSD107", "RBD4059",
    "ADX-038", "Onvuzosiran (ADX-324)",
)

COMPANY_ALIASES: tuple[tuple[str, str], ...] = (
    ("alnylam", "Alnylam"), ("arrowhead", "Arrowhead"), ("novartis", "Novartis"),
    ("novo nordisk", "Novo Nordisk"), ("dicerna", "Dicerna"), ("amgen", "Amgen"),
    ("eli lilly", "Eli Lilly"), ("lilly", "Eli Lilly"), ("silence therapeutics", "Silence"),
    ("sanofi", "Sanofi"), ("takeda", "Takeda"), ("regeneron", "Regeneron"),
    ("sirnaomics", "Sirnaomics"), ("圣诺", "Sirnaomics"), ("sylentis", "Sylentis"),
    ("opko", "OPKO"), ("bristol", "Bristol Myers Squibb"), ("bms", "Bristol Myers Squibb"),
    ("roche", "Roche"), ("sirius", "Sirius Therapeutics"), ("ribocure", "Ribo"),
    ("瑞博", "Ribo"), ("adarx", "ADARx"), ("arrowhead", "Arrowhead"),
)

DELIVERY_ALIASES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("galnac", "乙酰半乳糖胺", "半乳糖胺"), "GalNAc"),
    (("lnp", "脂质纳米", "lipid nanoparticle"), "Lipid nanoparticle"),
    (("pnp", "多肽纳米", "polypeptide"), "Polypeptide nanoparticle"),
    (("裸sirna", "裸 sirna", "眼用", "滴眼", "naked sirna eye"), "Naked siRNA eye"),
    (("玻璃体", "intravitreal"), "Naked siRNA (intravitreal)"),
    (("鞘内", "intrathecal", "中枢", "cns"), "Intrathecal"),
    (("环糊精", "cyclodextrin"), "Cyclodextrin"),
    (("维生素a", "vitamin a"), "Vitamin A"),
    (("动态多聚", "polyconjugate"), "Dynamic PolyConjugate"),
)

# 适应症中文词 → 数据库英文关键词（用于 LIKE）
INDICATION_ALIASES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("高胆固醇", "胆固醇", "高脂", "血脂", "ldl"), "cholesterol"),
    (("高血压",), "hypertension"),
    (("乙肝", "乙型肝炎", "丁肝", "肝炎"), "hepatitis"),
    (("淀粉样", "attr", "转甲状腺素"), "amyloidosis"),
    (("卟啉",), "porphyria"),
    (("草酸",), "hyperoxaluria"),
    (("肿瘤", "癌症", "实体瘤"), "tumor"),
    (("瘢痕",), "scar"),
    (("黄斑",), "macular"),
    (("血栓", "凝血", "血友病"), "thrombosis"),
    (("糖尿病",), "diabetes"),
    (("阿尔茨海默", "认知障碍"), "alzheimer"),
    (("亨廷顿",), "huntington"),
    (("贫血", "地中海"), "thalassemia"),
    (("红细胞增多",), "polycythemia"),
    (("阵发性睡眠性血红蛋白尿", "pnh"), "hemoglobinuria"),
    (("iga肾病", "肾小球"), "nephropathy"),
    (("血管性水肿",), "angioedema"),
    (("青光眼",), "glaucoma"),
    (("干眼",), "dry eye"),
    (("真性红细胞",), "polycythemia"),
)

_PHASE_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "一": "1", "二": "2", "两": "2", "三": "3", "四": "4"}

_STATUS_PATTERNS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("尚未招募", "未开始招募", "未招募"), "NOT_YET_RECRUITING"),
    (("招募中", "正在招募", "招募"), "RECRUITING"),
    (("已完成", "完成"), "COMPLETED"),
    (("已终止", "终止", "停止"), "TERMINATED"),
    (("已撤回", "撤回", "撤销"), "WITHDRAWN"),
    (("已批准上市", "批准上市"), "APPROVED_FOR_MARKETING"),
    (("状态未知", "未知"), "UNKNOWN"),
    (("活跃", "未招募但活跃"), "ACTIVE_NOT_RECRUITING"),
)


# ---------------------------------------------------------------------------
# 抽取辅助
# ---------------------------------------------------------------------------


def _contains_word(text: str, term: str) -> bool:
    pattern = r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def extract_nct(text: str) -> Optional[str]:
    match = re.search(r"\bNCT\d{8}\b", text, re.IGNORECASE)
    return match.group(0).upper() if match else None


def extract_drug(text: str) -> Optional[str]:
    """在问题里找已知药物名（全名或括号里的代号都认），最长优先。"""
    candidates: list[tuple[str, str]] = []
    for full in KNOWN_DRUGS:
        aliases = {full}
        if "(" in full and full.endswith(")"):
            base, _, rest = full.partition("(")
            aliases.add(base.strip())
            aliases.add(rest[:-1].strip())
        for alias in aliases:
            if alias and _contains_word(text, alias):
                candidates.append((alias, full))
    if not candidates:
        return None
    candidates.sort(key=lambda item: -len(item[0]))
    return candidates[0][1]


def extract_target(text: str) -> Optional[str]:
    hits = [target for target in KNOWN_TARGETS if _contains_word(text, target)]
    if not hits:
        return None
    hits.sort(key=lambda item: -len(item))
    return hits[0]


def extract_phase(text: str) -> Optional[tuple[str, Optional[str]]]:
    """抽取临床阶段，返回 (主阶段数字, 次阶段数字或 None)，如 1/2 期 → ("1", "2")。"""
    lowered = text.lower()
    match = re.search(r"phase\s*([1-4])\s*(?:/\s*([1-4]))?", lowered)
    if match:
        return match.group(1), match.group(2)
    match = re.search(r"([1-4])\s*/\s*([1-4])\s*期", lowered)
    if match:
        return match.group(1), match.group(2)
    match = re.search(r"phase\s*(iii|ii|iv|i)\b", lowered)
    if match:
        return _PHASE_ROMAN[match.group(1)], None
    match = re.search(r"(iii|ii|iv|i)\s*期", lowered)
    if match:
        return _PHASE_ROMAN[match.group(1)], None
    match = re.search(r"([1-4])\s*期", lowered)
    if match:
        return match.group(1), None
    match = re.search(r"([一二两三四])\s*期", text)
    if match:
        return _PHASE_ROMAN[match.group(1)], None
    return None


def extract_trial_status(text: str) -> Optional[str]:
    for words, status in _STATUS_PATTERNS:
        for word in words:
            if word in text:
                # “尚未招募”里也含“招募”，前面的模式优先，已按顺序先匹配
                return status
    return None


def extract_delivery(text: str) -> Optional[str]:
    lowered = text.lower()
    for words, label in DELIVERY_ALIASES:
        if any(word in lowered for word in words):
            return label
    return None


def extract_company(text: str) -> Optional[str]:
    lowered = text.lower()
    for alias, company in COMPANY_ALIASES:
        if alias in lowered:
            return company
    return None


def extract_indication_keyword(text: str) -> Optional[str]:
    lowered = text.lower()
    for words, keyword in INDICATION_ALIASES:
        if any(word in lowered for word in words):
            return keyword
    return None


def _phase_like(phase: tuple[str, Optional[str]]) -> str:
    main, secondary = phase
    if secondary:
        return f"%PHASE{main}/PHASE{secondary}%"
    return f"%PHASE{main}%"


# ---------------------------------------------------------------------------
# 固定 SQL 模板
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TemplateMatch:
    name: str
    sql: str
    params: tuple = ()
    tables: tuple[str, ...] = ()


@dataclass(frozen=True)
class SQLTemplate:
    name: str
    description: str
    matcher: Callable[[str], Optional[TemplateMatch]]


def _t_trial_by_nct(text: str) -> Optional[TemplateMatch]:
    nct = extract_nct(text)
    if not nct:
        return None
    return TemplateMatch(
        "trial_by_nct",
        "SELECT nct_id, title, status, phase, why_stopped, sponsor, enrollment, start_date, completion_date, url "
        "FROM trials WHERE nct_id = ?",
        (nct,),
        ("trials",),
    )


def _t_trials_by_drug(text: str) -> Optional[TemplateMatch]:
    if not any(word in text.lower() for word in ("试验", "trial", "临床")):
        return None
    drug = extract_drug(text)
    if not drug:
        return None
    base = drug.split("(")[0].strip()
    return TemplateMatch(
        "trials_by_drug",
        "SELECT nct_id, title, status, phase, sponsor, start_date, url FROM trials "
        "WHERE title LIKE ? OR interventions LIKE ? OR summary LIKE ? ORDER BY nct_id",
        (f"%{base}%", f"%{base}%", f"%{base}%"),
        ("trials",),
    )


def _t_pipeline_drug_detail(text: str) -> Optional[TemplateMatch]:
    drug = extract_drug(text)
    if not drug:
        return None
    return TemplateMatch(
        "pipeline_drug_detail",
        "SELECT drug_name, target_gene, indications, delivery_system, company, highest_phase, status, "
        "approved_year, nct_ids, source_url FROM pipeline WHERE drug_name = ?",
        (drug,),
        ("pipeline",),
    )


def _t_pipeline_approved(text: str) -> Optional[TemplateMatch]:
    if not any(word in text for word in ("已获批", "获批", "批准上市", "上市药物", "approved")):
        return None
    if "试验" in text and "药" not in text and "管线" not in text:
        return None
    return TemplateMatch(
        "pipeline_approved",
        "SELECT drug_name, target_gene, indications, delivery_system, company, approved_year FROM pipeline "
        "WHERE status = 'Approved' ORDER BY approved_year",
        (),
        ("pipeline",),
    )


def _t_pipeline_by_target(text: str) -> Optional[TemplateMatch]:
    if not any(word in text for word in ("管线", "药物", "药", "项目", "靶向", "靶点", "靶基因", "有")):
        return None
    target = extract_target(text)
    if not target:
        return None
    return TemplateMatch(
        "pipeline_by_target",
        "SELECT drug_name, target_gene, indications, company, highest_phase, status, approved_year FROM pipeline "
        "WHERE target_gene LIKE ? ORDER BY highest_phase, drug_name",
        (f"%{target}%",),
        ("pipeline",),
    )


def _t_pipeline_by_delivery(text: str) -> Optional[TemplateMatch]:
    delivery = extract_delivery(text)
    if not delivery:
        return None
    if not any(word in text for word in ("管线", "药物", "药", "项目", "递送", "偶联", "有")):
        return None
    return TemplateMatch(
        "pipeline_by_delivery",
        "SELECT drug_name, target_gene, delivery_system, highest_phase, status FROM pipeline "
        "WHERE delivery_system LIKE ? ORDER BY drug_name",
        (f"%{delivery}%",),
        ("pipeline",),
    )


def _t_pipeline_by_company(text: str) -> Optional[TemplateMatch]:
    company = extract_company(text)
    if not company:
        return None
    if not any(word in text for word in ("管线", "药物", "药", "项目", "公司", "有")):
        return None
    return TemplateMatch(
        "pipeline_by_company",
        "SELECT drug_name, target_gene, indications, highest_phase, status FROM pipeline "
        "WHERE company LIKE ? ORDER BY drug_name",
        (f"%{company}%",),
        ("pipeline",),
    )


def _t_pipeline_terminated(text: str) -> Optional[TemplateMatch]:
    if "试验" in text or "trial" in text.lower():
        return None
    if not any(word in text for word in ("终止", "撤回", "停止", "叫停")):
        return None
    return TemplateMatch(
        "pipeline_terminated",
        "SELECT drug_name, target_gene, company, highest_phase, status FROM pipeline "
        "WHERE status = 'Terminated' ORDER BY drug_name",
        (),
        ("pipeline",),
    )


def _t_pipeline_phase_distribution(text: str) -> Optional[TemplateMatch]:
    if "管线" not in text and "药物" not in text and "项目" not in text:
        return None
    if not any(word in text for word in ("分布", "各阶段", "各期", "每个阶段", "多少", "数量", "统计", "占比")):
        return None
    if not any(word in text for word in ("阶段", "分期", "期别", "phase")):
        return None
    if extract_phase(text) is not None:
        return None  # 问的是某一期，不是分布
    return TemplateMatch(
        "pipeline_phase_distribution",
        "SELECT highest_phase AS 最高阶段, COUNT(*) AS 数量 FROM pipeline GROUP BY highest_phase ORDER BY 数量 DESC",
        (),
        ("pipeline",),
    )


def _t_pipeline_count_filtered(text: str) -> Optional[TemplateMatch]:
    if not any(word in text for word in ("管线", "药物", "项目")):
        return None
    if not any(word in text for word in ("多少", "几个", "几条", "总数", "一共", "总共", "数量", "有几")):
        return None
    conds: list[str] = []
    params: list = []
    phase = extract_phase(text)
    if phase:
        main, secondary = phase
        conds.append("highest_phase = ?")
        params.append(f"Phase {main}/{secondary}" if secondary else f"Phase {main}")
    target = extract_target(text)
    if target:
        conds.append("target_gene LIKE ?")
        params.append(f"%{target}%")
    delivery = extract_delivery(text)
    if delivery:
        conds.append("delivery_system LIKE ?")
        params.append(f"%{delivery}%")
    company = extract_company(text)
    if company:
        conds.append("company LIKE ?")
        params.append(f"%{company}%")
    if "已获批" in text or "批准上市" in text:
        conds.append("status = 'Approved'")
    elif "终止" in text or "撤回" in text:
        conds.append("status = 'Terminated'")
    if not conds:
        return None
    sql = "SELECT COUNT(*) AS 管线数量 FROM pipeline WHERE " + " AND ".join(conds)
    return TemplateMatch("pipeline_count_filtered", sql, tuple(params), ("pipeline",))


def _t_pipeline_status_distribution(text: str) -> Optional[TemplateMatch]:
    if "管线" not in text and "药物" not in text and "项目" not in text:
        return None
    if "状态" not in text:
        return None
    if not any(word in text for word in ("分布", "统计", "多少", "数量", "占比", "各")):
        return None
    return TemplateMatch(
        "pipeline_status_distribution",
        "SELECT status AS 状态, COUNT(*) AS 数量 FROM pipeline GROUP BY status ORDER BY 数量 DESC",
        (),
        ("pipeline",),
    )


def _t_pipeline_by_phase(text: str) -> Optional[TemplateMatch]:
    phase = extract_phase(text)
    if not phase:
        return None
    if not any(word in text for word in ("管线", "药物", "药", "项目", "有")):
        return None
    if "试验" in text and "药" not in text and "管线" not in text:
        return None
    main, secondary = phase
    if secondary:
        value = f"Phase {main}/{secondary}"
        sql = (
            "SELECT drug_name, target_gene, indications, company, highest_phase, status FROM pipeline "
            "WHERE highest_phase = ? ORDER BY drug_name"
        )
        params: tuple = (value,)
    else:
        sql = (
            "SELECT drug_name, target_gene, indications, company, highest_phase, status FROM pipeline "
            "WHERE highest_phase = ? ORDER BY drug_name"
        )
        params = (f"Phase {main}",)
    return TemplateMatch("pipeline_by_phase", sql, params, ("pipeline",))


def _t_pipeline_by_indication(text: str) -> Optional[TemplateMatch]:
    keyword = extract_indication_keyword(text)
    if not keyword:
        return None
    if not any(word in text for word in ("管线", "药物", "药", "项目", "适应症", "治疗", "有")):
        return None
    return TemplateMatch(
        "pipeline_by_indication",
        "SELECT drug_name, target_gene, indications, highest_phase, status FROM pipeline "
        "WHERE indications LIKE ? ORDER BY drug_name",
        (f"%{keyword}%",),
        ("pipeline",),
    )


def _t_pipeline_count(text: str) -> Optional[TemplateMatch]:
    if not any(word in text for word in ("管线", "药物", "项目")):
        return None
    if not any(word in text for word in ("多少", "几个", "几条", "总数", "一共", "总共", "数量")):
        return None
    if extract_phase(text) or extract_target(text) or extract_delivery(text) or extract_company(text):
        return None
    # “按公司分组统计数量”“各公司分别有多少”不是求总数，交给大模型生成 GROUP BY
    if any(word in text for word in ("按", "分组", "分别", "每个", "各公司", "各靶点", "各阶段", "各期")):
        return None
    return TemplateMatch(
        "pipeline_count",
        "SELECT COUNT(*) AS 管线总数 FROM pipeline",
        (),
        ("pipeline",),
    )


def _t_pipeline_list(text: str) -> Optional[TemplateMatch]:
    if not any(word in text for word in ("管线", "在研", "药物", "项目")):
        return None
    if not any(word in text for word in ("哪些", "列出", "清单", "名单", "列表", "有什么")):
        return None
    return TemplateMatch(
        "pipeline_list",
        "SELECT drug_name, target_gene, highest_phase, status, approved_year FROM pipeline "
        "ORDER BY CASE highest_phase WHEN 'Approved' THEN 0 WHEN 'Phase 3' THEN 1 WHEN 'Phase 2' THEN 2 "
        "WHEN 'Phase 1/2' THEN 3 WHEN 'Phase 1' THEN 4 ELSE 5 END, drug_name",
        (),
        ("pipeline",),
    )


def _t_trials_terminated(text: str) -> Optional[TemplateMatch]:
    lowered = text.lower()
    if not any(word in lowered for word in ("试验", "trial", "临床")):
        return None
    if not any(word in text for word in ("终止", "撤回", "停止", "叫停")):
        return None
    return TemplateMatch(
        "trials_terminated",
        "SELECT nct_id, title, status, phase, why_stopped, sponsor, url FROM trials "
        "WHERE status IN ('TERMINATED', 'WITHDRAWN') ORDER BY status, nct_id",
        (),
        ("trials",),
    )


def _t_trials_by_status(text: str) -> Optional[TemplateMatch]:
    lowered = text.lower()
    if not any(word in lowered for word in ("试验", "trial", "临床")):
        return None
    status = extract_trial_status(text)
    if not status:
        return None
    if status == "TERMINATED" and "撤回" not in text:
        return None  # 交给 trials_terminated 一起列出终止+撤回
    return TemplateMatch(
        "trials_by_status",
        "SELECT nct_id, title, status, phase, why_stopped, sponsor, start_date, url FROM trials "
        "WHERE status = ? ORDER BY nct_id",
        (status,),
        ("trials",),
    )


def _t_trials_by_phase(text: str) -> Optional[TemplateMatch]:
    lowered = text.lower()
    if not any(word in lowered for word in ("试验", "trial", "临床")):
        return None
    phase = extract_phase(text)
    if not phase:
        return None
    if any(word in text for word in ("分布", "各期", "各阶段", "每个阶段", "多少", "统计")):
        return None  # 分布模板处理
    return TemplateMatch(
        "trials_by_phase",
        "SELECT nct_id, title, status, phase, sponsor, start_date, url FROM trials "
        "WHERE phase LIKE ? ORDER BY nct_id",
        (_phase_like(phase),),
        ("trials",),
    )


def _t_trials_status_distribution(text: str) -> Optional[TemplateMatch]:
    lowered = text.lower()
    if not any(word in lowered for word in ("试验", "trial", "临床")):
        return None
    if "状态" not in text:
        return None
    if not any(word in text for word in ("分布", "统计", "多少", "数量", "占比", "各")):
        return None
    return TemplateMatch(
        "trials_status_distribution",
        "SELECT status AS 状态, COUNT(*) AS 数量 FROM trials GROUP BY status ORDER BY 数量 DESC",
        (),
        ("trials",),
    )


def _t_trials_phase_distribution(text: str) -> Optional[TemplateMatch]:
    lowered = text.lower()
    if not any(word in lowered for word in ("试验", "trial", "临床")):
        return None
    if not any(word in text for word in ("分期", "各期", "阶段")):
        return None
    if not any(word in text for word in ("分布", "统计", "多少", "数量", "占比", "各")):
        return None
    return TemplateMatch(
        "trials_phase_distribution",
        "SELECT phase AS 分期, COUNT(*) AS 数量 FROM trials GROUP BY phase ORDER BY 数量 DESC",
        (),
        ("trials",),
    )


def _t_trials_count_filtered(text: str) -> Optional[TemplateMatch]:
    lowered = text.lower()
    if not any(word in lowered for word in ("试验", "trial", "临床")):
        return None
    if not any(word in text for word in ("多少", "几个", "几条", "总数", "一共", "总共", "数量", "有几", "多少项")):
        return None
    conds: list[str] = []
    params: list = []
    status = extract_trial_status(text)
    phase = extract_phase(text)
    drug = extract_drug(text)
    if status:
        if status == "TERMINATED" and "撤回" in text:
            conds.append("status IN ('TERMINATED', 'WITHDRAWN')")
        else:
            conds.append("status = ?")
            params.append(status)
    if phase:
        conds.append("phase LIKE ?")
        params.append(_phase_like(phase))
    if drug:
        base = drug.split("(")[0].strip()
        conds.append("(title LIKE ? OR interventions LIKE ? OR summary LIKE ?)")
        params.extend([f"%{base}%", f"%{base}%", f"%{base}%"])
    if not conds:
        return None
    sql = "SELECT COUNT(*) AS 试验数量 FROM trials WHERE " + " AND ".join(conds)
    return TemplateMatch("trials_count_filtered", sql, tuple(params), ("trials",))


def _t_trials_count(text: str) -> Optional[TemplateMatch]:
    lowered = text.lower()
    if not any(word in lowered for word in ("试验", "trial", "临床")):
        return None
    if not any(word in text for word in ("多少", "几个", "几条", "总数", "一共", "总共", "数量")):
        return None
    if extract_phase(text) or extract_trial_status(text) or extract_drug(text):
        return None
    return TemplateMatch(
        "trials_count",
        "SELECT COUNT(*) AS 试验总数 FROM trials",
        (),
        ("trials",),
    )


def _t_trials_list(text: str) -> Optional[TemplateMatch]:
    lowered = text.lower()
    if not any(word in lowered for word in ("试验", "trial", "临床")):
        return None
    if not any(word in text for word in ("哪些", "列出", "清单", "名单", "列表", "有什么")):
        return None
    return TemplateMatch(
        "trials_list",
        "SELECT nct_id, title, status, phase, sponsor, start_date, url FROM trials ORDER BY nct_id",
        (),
        ("trials",),
    )


TEMPLATES: tuple[SQLTemplate, ...] = (
    SQLTemplate("trial_by_nct", "按 NCT 号查单个试验", _t_trial_by_nct),
    SQLTemplate("trials_by_drug", "查某个药物的临床试验", _t_trials_by_drug),
    SQLTemplate("pipeline_drug_detail", "查单个药物的管线详情", _t_pipeline_drug_detail),
    SQLTemplate("pipeline_approved", "列出已获 FDA 批准药物", _t_pipeline_approved),
    SQLTemplate("pipeline_by_target", "按靶基因查管线", _t_pipeline_by_target),
    SQLTemplate("pipeline_by_delivery", "按递送系统查管线", _t_pipeline_by_delivery),
    SQLTemplate("pipeline_by_company", "按公司查管线", _t_pipeline_by_company),
    SQLTemplate("pipeline_terminated", "管线中已终止的项目", _t_pipeline_terminated),
    SQLTemplate("pipeline_status_distribution", "管线状态分布", _t_pipeline_status_distribution),
    SQLTemplate("pipeline_phase_distribution", "管线各阶段数量分布", _t_pipeline_phase_distribution),
    SQLTemplate("pipeline_count_filtered", "带筛选条件的管线计数", _t_pipeline_count_filtered),
    SQLTemplate("pipeline_by_phase", "按最高临床阶段查管线", _t_pipeline_by_phase),
    SQLTemplate("pipeline_by_indication", "按适应症查管线", _t_pipeline_by_indication),
    SQLTemplate("pipeline_count", "管线总数", _t_pipeline_count),
    SQLTemplate("pipeline_list", "列出全部管线", _t_pipeline_list),
    SQLTemplate("trials_count_filtered", "带筛选条件的试验计数", _t_trials_count_filtered),
    SQLTemplate("trials_terminated", "已终止/撤回的临床试验", _t_trials_terminated),
    SQLTemplate("trials_status_distribution", "试验状态分布", _t_trials_status_distribution),
    SQLTemplate("trials_phase_distribution", "试验分期分布", _t_trials_phase_distribution),
    SQLTemplate("trials_by_status", "按状态查试验", _t_trials_by_status),
    SQLTemplate("trials_by_phase", "按分期查试验", _t_trials_by_phase),
    SQLTemplate("trials_list", "列出临床试验清单", _t_trials_list),
    SQLTemplate("trials_count", "试验总数", _t_trials_count),
)


def match_template(query: str) -> Optional[TemplateMatch]:
    """按固定顺序匹配模板，返回第一个命中的；没有命中返回 None。"""
    text = (query or "").strip()
    if not text:
        return None
    for template in TEMPLATES:
        result = template.matcher(text)
        if result is not None:
            return result
    return None


# ---------------------------------------------------------------------------
# SQL 校验与只读执行
# ---------------------------------------------------------------------------

_FORBIDDEN_SQL_RE = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|pragma|vacuum|reindex|trigger|grant|revoke)\b",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"```(?:sql|sqlite)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def validate_sql(sql: str, default_limit: int = DEFAULT_LIMIT, max_limit: int = MAX_LIMIT) -> tuple[str, str]:
    """校验并规范化一条 SQL，返回 (可执行 SQL, 错误信息)；错误信息为空串表示通过。

    规则：
    1. 去掉 Markdown 代码围栏与首尾空白、分号；
    2. 禁用关键字直接拒绝；
    3. 用 sqlglot 按 SQLite 方言解析，必须是**恰好一条** `SELECT`（含 WITH ... SELECT）；
    4. 没有 LIMIT 时自动补 `LIMIT default_limit`；LIMIT 超过 max_limit 或不是整数常量时
       改为 `LIMIT max_limit`。
    """
    clean = (sql or "").strip()
    fence = _FENCE_RE.search(clean)
    if fence:
        clean = fence.group(1).strip()
    clean = clean.strip().rstrip(";").strip()
    if not clean:
        return "", "SQL 为空"

    forbidden = _FORBIDDEN_SQL_RE.search(clean)
    if forbidden:
        return "", f"只允许只读 SELECT 查询，检测到禁用关键字：{forbidden.group(1).upper()}"

    try:
        import sqlglot
        from sqlglot import exp
    except Exception as exc:  # pragma: no cover
        return "", f"缺少 sqlglot 依赖，无法校验 SQL：{exc}"

    try:
        statements = [item for item in sqlglot.parse(clean, read="sqlite") if item is not None]
    except Exception as exc:
        return "", f"SQL 语法解析失败：{exc}"
    if len(statements) != 1:
        return "", f"只允许单条 SQL 语句（实际解析出 {len(statements)} 条）"
    expression = statements[0]
    if not isinstance(expression, exp.Select):
        return "", "只允许 SELECT 查询语句"

    limit_node = expression.args.get("limit")
    if limit_node is None:
        expression = expression.limit(default_limit)
    else:
        limit_expr = limit_node.expression
        value = None
        if isinstance(limit_expr, exp.Literal) and limit_expr.is_int:
            try:
                value = int(limit_expr.this)
            except (TypeError, ValueError):
                value = None
        if value is None or value > max_limit or value < 1:
            expression = expression.limit(max_limit)

    return expression.sql(dialect="sqlite"), ""


def execute_sql(
    sql: str,
    params: Sequence[Any] = (),
    db_path: Optional[str] = None,
    max_rows: int = DEFAULT_MAX_ROWS,
    timeout_ops: int = DEFAULT_TIMEOUT_OPS,
) -> dict:
    """在只读连接上执行 SQL，返回结构化结果（不抛异常）。

    返回键：ok、columns（列名列表）、rows（字典列表）、row_count（返回行数）、
    truncated（是否还有更多行未取）、error、elapsed_ms。
    用 `set_progress_handler` 限制虚拟机指令步数，超过即中断，避免慢查询拖死页面。
    """
    started = time.time()
    result: dict = {
        "ok": False,
        "columns": [],
        "rows": [],
        "row_count": 0,
        "truncated": False,
        "error": "",
        "elapsed_ms": 0,
    }
    try:
        conn = database.connect(db_path, readonly=True)
    except Exception as exc:
        result["error"] = f"打开数据库失败：{exc}"
        result["elapsed_ms"] = int((time.time() - started) * 1000)
        return result

    counter = {"ops": 0}

    def _progress() -> int:
        counter["ops"] += 1
        return 1 if counter["ops"] > timeout_ops // 10000 else 0

    try:
        conn.set_progress_handler(_progress, 10000)
        cursor = conn.execute(sql, tuple(params))
        columns = [item[0] for item in (cursor.description or [])]
        fetched = cursor.fetchmany(max_rows + 1)
        truncated = len(fetched) > max_rows
        rows = [
            {column: (row[index] if not isinstance(row[index], bytes) else row[index].decode("utf-8", "replace"))
             for index, column in enumerate(columns)}
            for row in fetched[:max_rows]
        ]
        result.update(
            {
                "ok": True,
                "columns": columns,
                "rows": rows,
                "row_count": len(rows),
                "truncated": truncated,
            }
        )
    except sqlite3.OperationalError as exc:
        message = str(exc)
        if "interrupted" in message.lower():
            message = "查询执行超时（超过步数上限），已中断；请缩小查询范围"
        result["error"] = message
    except sqlite3.Error as exc:
        result["error"] = str(exc)
    finally:
        try:
            conn.set_progress_handler(None, 0)
            conn.close()
        except Exception:
            pass
    result["elapsed_ms"] = int((time.time() - started) * 1000)
    return result


# ---------------------------------------------------------------------------
# 让大模型生成 SQL（模板未覆盖时）
# ---------------------------------------------------------------------------

SQL_SYSTEM_PROMPT = """你是 SQLite 查询生成器。根据用户问题，只写一条只读 SELECT 查询，输出 JSON 对象：
{"sql": "SELECT ...", "explanation": "一句话说明这条 SQL 查什么"}
必须包含 json 字段，不要输出 Markdown 代码块或多余文字。

可用表结构：
trials(nct_id TEXT PRIMARY KEY, title TEXT, status TEXT, why_stopped TEXT, phase TEXT, conditions TEXT,
       interventions TEXT, sponsor TEXT, enrollment INTEGER, start_date TEXT, completion_date TEXT, url TEXT, summary TEXT)
  - status 取值：COMPLETED、RECRUITING、ACTIVE_NOT_RECRUITING、NOT_YET_RECRUITING、TERMINATED、UNKNOWN、WITHDRAWN、ENROLLING_BY_INVITATION、APPROVED_FOR_MARKETING
  - phase 取值：PHASE1、PHASE2、PHASE3、PHASE4、PHASE1/PHASE2、PHASE2/PHASE3、EARLY_PHASE1、NA 或空串
  - conditions、interventions 是用 " | " 拼接的文本；why_stopped 是英文原文
pipeline(drug_name TEXT PRIMARY KEY, target_gene TEXT, indications TEXT, delivery_system TEXT, company TEXT,
         highest_phase TEXT, status TEXT, approved_year INTEGER, nct_ids TEXT, source_url TEXT)
  - highest_phase 取值：Approved、Phase 3、Phase 2、Phase 1/2、Phase 1
  - status 取值：Approved、Active、Completed、Terminated
  - nct_ids 是用 " | " 拼接的 NCT 号文本
规则：
1. 只能查询 trials 与 pipeline 两张表，只能写单条 SELECT（可用 WITH），禁止任何写操作；
2. 文本匹配用 LIKE '%关键词%'（数据主要是英文，中文概念要换成英文关键词，如 高胆固醇→cholesterol、乙肝→hepatitis B、终止→TERMINATED）；
3. 加 ORDER BY 保证结果稳定，LIMIT 不超过 100；
4. 不要编造不存在的列名。

示例：
问：靶向 PCSK9 的药物有哪些？ → SELECT drug_name, company, highest_phase, status, approved_year FROM pipeline WHERE target_gene LIKE '%PCSK9%' ORDER BY drug_name LIMIT 50;
问：Alnylam 有哪些管线？ → SELECT drug_name, target_gene, indications, highest_phase, status FROM pipeline WHERE company LIKE '%Alnylam%' ORDER BY drug_name LIMIT 50;
问：各阶段的管线数量分布 → SELECT highest_phase, COUNT(*) AS cnt FROM pipeline GROUP BY highest_phase ORDER BY cnt DESC;
问：已完成的三期临床试验有多少项？ → SELECT COUNT(*) AS cnt FROM trials WHERE status = 'COMPLETED' AND phase LIKE '%PHASE3%';
问：哪些临床试验被终止了？ → SELECT nct_id, title, phase, why_stopped FROM trials WHERE status IN ('TERMINATED','WITHDRAWN') ORDER BY nct_id LIMIT 50;"""


def generate_sql(query: str, llm: Any, previous_error: str = "") -> tuple[str, str]:
    """让大模型生成 SQL，返回 (sql, explanation)；解析失败时 sql 为空串。"""
    user_content = query if not previous_error else (
        f"问题：{query}\n上一次生成的 SQL 有问题：{previous_error}\n请修正后重新输出 JSON。"
    )
    messages = [
        {"role": "system", "content": SQL_SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]
    result = llm.chat(messages, temperature=0.0, response_format={"type": "json_object"})
    content = (result.get("content") or "").strip()
    try:
        parsed = json.loads(content)
        sql = str(parsed.get("sql") or "").strip()
        explanation = str(parsed.get("explanation") or "").strip()
    except Exception:
        sql, explanation = content, ""
    return sql, explanation


# ---------------------------------------------------------------------------
# 结果转成中文摘要（Markdown 表格 / 列表）
# ---------------------------------------------------------------------------

_COLUMN_LABELS = {
    "drug_name": "药物", "target_gene": "靶基因", "indications": "适应症", "delivery_system": "递送系统",
    "company": "公司", "highest_phase": "最高阶段", "status": "状态", "approved_year": "获批年份",
    "nct_ids": "代表试验", "source_url": "来源链接", "nct_id": "NCT 号", "title": "标题",
    "phase": "分期", "why_stopped": "终止/撤回原因", "sponsor": "申办方", "enrollment": "入组数",
    "start_date": "开始日期", "completion_date": "完成日期", "url": "链接",
}


def _cell(value: Any, max_len: int = 70) -> str:
    if value is None:
        return "—"
    text = str(value).replace("\r", " ").replace("\n", " ").replace("|", "/").strip()
    if not text:
        return "—"
    return text if len(text) <= max_len else text[: max_len - 1] + "…"


def rows_to_markdown(rows: Sequence[dict], columns: Sequence[str], max_rows: int = 20, max_cell: int = 70) -> str:
    """把查询结果渲染成 Markdown 表格（最多 max_rows 行，过长单元格截断）。"""
    if not rows:
        return "（没有查到符合条件的记录）"
    header = "| " + " | ".join(_COLUMN_LABELS.get(col, col) for col in columns) + " |"
    divider = "| " + " | ".join(["---"] * len(columns)) + " |"
    lines = [header, divider]
    for row in rows[:max_rows]:
        lines.append("| " + " | ".join(_cell(row.get(col), max_cell) for col in columns) + " |")
    return "\n".join(lines)


def summarize_rows(
    template_name: str,
    columns: Sequence[str],
    rows: Sequence[dict],
    row_count: int,
    truncated: bool = False,
    max_table_rows: int = 20,
) -> str:
    """按模板类型把结果拼成中文摘要（数字全部来自实际返回行）。"""
    if not rows:
        return "数据库中没有查到符合条件的记录。"
    if template_name.endswith("_count"):
        first = rows[0]
        value = next(iter(first.values()), 0)
        return f"数据库中共有 **{value}** 条记录。"
    if template_name.endswith("_distribution"):
        lines = ["各分组数量如下（按数量降序）："]
        for row in rows[:30]:
            keys = list(row.values())
            if len(keys) >= 2:
                label = keys[0] if str(keys[0]).strip() else "（空）"
                lines.append(f"- {label}：{keys[1]}")
        lines.append(f"\n共 {row_count} 个分组。")
        return "\n".join(lines)
    if template_name == "pipeline_drug_detail" and len(rows) == 1:
        row = rows[0]
        lines = [f"**{row.get('drug_name', '')}** 的管线信息："]
        for col in columns:
            if col == "drug_name":
                continue
            value = row.get(col)
            if value is None or str(value).strip() == "":
                value = "—"
            lines.append(f"- {_COLUMN_LABELS.get(col, col)}：{value}")
        return "\n".join(lines)

    intro = f"共查到 **{row_count}** 条记录" + ("（结果较多，仅显示前 20 行）" if row_count > max_table_rows or truncated else "") + "："
    return intro + "\n\n" + rows_to_markdown(rows, columns, max_rows=max_table_rows)


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------


def answer_sql_question(
    query: str,
    db_path: Optional[str] = None,
    llm: Any = None,
    session_id: str = "",
    log: bool = True,
    max_rows: int = DEFAULT_MAX_ROWS,
) -> dict:
    """回答一个结构化查询问题，返回结构化结果（不直接打印）。

    返回键：query、route（恒为 "sql"）、ok、answer、sql、params、template、columns、
    rows、row_count、truncated、error、used_llm、model、explanation、latency_ms、
    log_id、tool_log_id、log_error。
    - 固定模板命中时不需要大模型（used_llm=False）；
    - 模板未命中时用 llm（为空则创建 DeepSeekClient，缺密钥抛 LLMError）；
      生成结果校验或执行失败会带着错误重试一次。
    """
    started = time.time()
    clean_query = (query or "").strip()
    if not clean_query:
        raise ValueError("问题不能为空")

    template = match_template(clean_query)
    used_llm = False
    model = ""
    explanation = ""
    sql = ""
    params: tuple = ()
    template_name = ""
    exec_result: dict = {"ok": False, "columns": [], "rows": [], "row_count": 0, "truncated": False, "error": "", "elapsed_ms": 0}

    if template is not None:
        template_name = template.name
        sql, params = template.sql, template.params
        # 模板 SQL 也过一遍校验（应恒通过），避免手写模板疏漏
        checked_sql, error = validate_sql(sql)
        if error:
            exec_result["error"] = f"模板 SQL 校验失败：{error}"
        else:
            sql = checked_sql
            exec_result = execute_sql(sql, params, db_path=db_path, max_rows=max_rows)
    else:
        if llm is None:
            from rag.llm import DeepSeekClient

            llm = DeepSeekClient()
        previous_error = ""
        for attempt in range(2):
            generated_sql, generated_explanation = generate_sql(clean_query, llm, previous_error=previous_error)
            used_llm = True
            checked_sql, error = validate_sql(generated_sql)
            if error:
                previous_error = error
                exec_result["error"] = error
                continue
            sql, params = checked_sql, ()
            explanation = generated_explanation
            exec_result = execute_sql(sql, params, db_path=db_path, max_rows=max_rows)
            if exec_result["ok"]:
                break
            previous_error = exec_result["error"]
        model = getattr(llm, "model", "") or ""

    ok = bool(exec_result.get("ok"))
    error = "" if ok else (exec_result.get("error") or "查询失败")
    columns = exec_result.get("columns") or []
    rows = exec_result.get("rows") or []
    row_count = int(exec_result.get("row_count") or 0)
    truncated = bool(exec_result.get("truncated"))

    if ok:
        if template_name:
            answer = summarize_rows(template_name, columns, rows, row_count, truncated)
        else:
            answer = summarize_rows("custom", columns, rows, row_count, truncated)
        answer += f"\n\n> 以上结果由 SQLite 查询得到（SQL：`{sql}`）。"
    else:
        answer = f"查询没有成功：{error}"

    latency_ms = int((time.time() - started) * 1000)

    log_id: Optional[int] = None
    tool_log_id: Optional[int] = None
    log_error = ""
    if log:
        try:
            context_payload = {
                "sql": sql,
                "params": list(params),
                "template": template_name or "llm_generated",
                "columns": columns,
                "rows": rows[:20],
                "row_count": row_count,
            }
            log_id = database.save_log(
                clean_query,
                retrieved_context=json.dumps(context_payload, ensure_ascii=False),
                bot_response=answer,
                session_id=session_id,
                route="sql",
                sources=json.dumps([{"type": "sql_table", "template": template_name or "llm_generated", "sql": sql}], ensure_ascii=False),
                latency_ms=latency_ms,
                path=db_path,
            )
            tool_log_id = database.save_tool_log(
                log_id,
                clean_query,
                sql,
                ok,
                row_count,
                error,
                path=db_path,
            )
        except Exception as exc:  # 日志失败不影响查询结果，但如实记录
            log_error = f"{type(exc).__name__}: {exc}"

    return {
        "query": clean_query,
        "route": "sql",
        "ok": ok,
        "answer": answer,
        "sql": sql,
        "params": list(params),
        "template": template_name or "llm_generated",
        "columns": columns,
        "rows": rows,
        "row_count": row_count,
        "truncated": truncated,
        "error": error,
        "used_llm": used_llm,
        "model": model,
        "explanation": explanation,
        "latency_ms": latency_ms,
        "log_id": log_id,
        "tool_log_id": tool_log_id,
        "log_error": log_error,
    }


def _main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="自然语言查库（固定模板优先，复杂问题由 DeepSeek 生成 SQL）")
    parser.add_argument("query", help="要查询的问题")
    parser.add_argument("--db", default=None, help="SQLite 路径；默认 SIRNA_DB_PATH 或 system_logs.db")
    parser.add_argument("--no-log", action="store_true", help="不写 chat_logs / tool_logs")
    args = parser.parse_args(argv)
    try:
        result = answer_sql_question(args.query, db_path=args.db, log=not args.no_log)
    except Exception as exc:
        print(f"查询失败（{type(exc).__name__}: {exc}）", file=sys.stderr)
        return 1
    print(f"模板：{result['template']}；SQL：{result['sql']}")
    print(result["answer"])
    if not result["ok"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
