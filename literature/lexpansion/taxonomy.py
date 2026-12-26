"""siRNA taxonomy, configurable query themes and layered relevance screening."""
from __future__ import annotations

import re

SCREENER_VERSION = "lex-screen-v1"

DIRECTIONS = {
    "D1": "siRNA效率预测与设计",
    "D2": "化学修饰与构效关系",
    "D3": "脱靶与安全性",
    "D4": "RNAi基础机制",
    "D5": "递送与GalNAc",
    "D6": "数据集与Benchmark",
    "D7": "相关AI方法",
}

# (direction, theme name, Europe PMC query fragment)
THEMES = [
    ("D1", "efficacy_prediction", 'TITLE:siRNA AND (TITLE:prediction OR TITLE:efficacy OR TITLE:potency)'),
    ("D1", "sequence_design", 'TITLE:siRNA AND (TITLE:design OR TITLE:algorithm OR TITLE:rule)'),
    ("D1", "thermodynamics", '(TITLE:siRNA OR TITLE:"small interfering RNA") AND (TITLE:thermodynamic OR TITLE:stability)'),
    ("D1", "transfer_active", '(TITLE:siRNA OR TITLE:"small interfering RNA") AND (TITLE:"transfer learning" OR TITLE:"active learning")'),
    ("D2", "chemical_modification", '(TITLE:siRNA OR TITLE:"small interfering RNA") AND (TITLE:modification OR TITLE:"2-O-methyl" OR TITLE:phosphorothioate)'),
    ("D2", "sar", '(TITLE:siRNA OR TITLE:"small interfering RNA") AND (TITLE:"structure-activity" OR TITLE:SAR)'),
    ("D3", "offtarget", '(TITLE:siRNA OR TITLE:"small interfering RNA") AND (TITLE:"off-target" OR TITLE:seed)'),
    ("D3", "safety", '(TITLE:siRNA OR TITLE:"small interfering RNA") AND (TITLE:safety OR TITLE:toxicity OR TITLE:immunogenicity)'),
    ("D4", "rnai_mechanism", '(TITLE:"RNA interference" OR TITLE:"RNA-induced silencing" OR TITLE:Argonaute)'),
    ("D4", "risc", '(TITLE:RISC OR TITLE:Argonaute) AND (TITLE:siRNA OR TITLE:miRNA OR TITLE:silencing)'),
    ("D5", "galnac", '(TITLE:siRNA OR TITLE:"small interfering RNA") AND (TITLE:GalNAc OR TITLE:ASGPR)'),
    ("D5", "delivery", '(TITLE:siRNA OR TITLE:"small interfering RNA") AND (TITLE:delivery OR TITLE:"lipid nanoparticle" OR TITLE:conjugate)'),
    ("D6", "dataset", '(TITLE:siRNA OR TITLE:"small interfering RNA") AND (TITLE:dataset OR TITLE:database OR TITLE:benchmark)'),
    ("D6", "huesken", '"Huesken" AND (siRNA OR "small interfering RNA")'),
    ("D6", "cmsirnadb", '"CMsiRNAdb" OR "siRNAOD" OR "siRBench"'),
    ("D7", "rna_lm", '(TITLE:RNA AND (TITLE:"language model" OR TITLE:"foundation model"))'),
    ("D7", "ai_methods", '(TITLE:siRNA OR TITLE:"RNA interference") AND (TITLE:"deep learning" OR TITLE:"machine learning" OR TITLE:transformer)'),
]

CORE_TERMS = re.compile(
    r"siRNA|small interfering RNA|short interfering RNA|RNA interference|RNA-induced silencing|"
    r"Argonaute|RISC|GalNAc|RNAi|shRNA|dsRNA|ASO|antisense oligonucleotide", re.I)
OUTSIDE_TERMS = re.compile(
    r"bacteriophage|mosquito|insect|plant virus|fungal|protozoan|malaria|helminth|"
    r"agricultural|transgenic crop", re.I)

DIRECTION_PATTERNS = {
    "D1": re.compile(r"efficacy|potency|prediction|sequence design|thermodynamic|activity model|regression", re.I),
    "D2": re.compile(r"chemical modif|2'-O-methyl|2'-O-Me|phosphorothioate|locked nucleic acid|LNA| unconstrained|sar|structure-activity|stabilit", re.I),
    "D3": re.compile(r"off-target|off target|seed-mediated|toxicity|safety|immunostimulat|hepatotox|renal", re.I),
    "D4": re.compile(r"RNA interference|Argonaute|RISC|passenger strand|guide strand|mRNA cleavage|silencing complex", re.I),
    "D5": re.compile(r"GalNAc|ASGPR|lipid nanoparticle|LNP|delivery|endosomal escape|conjugat", re.I),
    "D6": re.compile(r"dataset|benchmark|database|housing|CMsiRNAdb|Huesken|siRBench|siRNAOD", re.I),
    "D7": re.compile(r"language model|foundation model|transformer|deep learning|machine learning|active learning|transfer learning", re.I),
}


def abbreviation_expansion(query):
    """Return query plus explicit term expansion while retaining the raw query."""
    expansions = {
        "sirna": "small interfering RNA",
        "rnai": "RNA interference",
        "risc": "RNA-induced silencing complex",
        "ago2": "Argonaute 2",
        "galnac": "N-acetylgalactosamine",
        "lnp": "lipid nanoparticle",
        "sar": "structure-activity relationship",
    }
    extra = [v for k, v in expansions.items() if re.search(rf"\b{k}\b", query, re.I)]
    return list(dict.fromkeys([query, *extra]))


def screen(record, theme_direction="", min_score=0.35):
    """Layered deterministic screening: metadata rules + weighted term relevance."""
    title = record.get("title") or ""
    abstract = record.get("abstract") or ""
    text = f"{title}\n{abstract}"
    reasons = []
    if not CORE_TERMS.search(text):
        return {"score": 0.0, "directions": [], "reason": "core_term_absent", "review": False}
    if OUTSIDE_TERMS.search(title):
        return {"score": 0.0, "directions": [], "reason": "outside_scope_title", "review": False}
    if record.get("is_retracted"):
        return {"score": 0.0, "directions": [], "reason": "retracted", "review": False}
    hits = {d: len(pat.findall(text)) for d, pat in DIRECTION_PATTERNS.items()}
    directions = [d for d, n in sorted(hits.items(), key=lambda kv: (-kv[1], kv[0])) if n > 0]
    if theme_direction and theme_direction not in directions:
        directions.insert(0, theme_direction)
    score = 0.0
    if CORE_TERMS.search(title):
        score += 0.35
    else:
        score += 0.18
    if any(DIRECTION_PATTERNS[d].search(title) for d in directions):
        score += 0.25
    score += min(0.25, 0.06 * sum(1 for d in directions if hits[d] > 0))
    if re.search(r"dataset|benchmark|clinical|approved|review|meta-analysis", title, re.I):
        score += 0.10
    if abstract.strip():
        score += 0.05
    score = min(1.0, round(score, 4))
    accepted = score >= min_score
    reason = ("core_and_direction_terms" if accepted else "low_relevance_score")
    return {"score": score, "directions": directions[:3], "reason": reason,
            "review": 0.30 <= score <= 0.52, "screener": SCREENER_VERSION}
